"""Check overlap and exclusion from independent PostgreSQL sessions."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from governed_memory.errors import Conflict
from governed_memory.models import Candidate, GovernanceEvent, Source

from .conftest import approve, propose

pytestmark = pytest.mark.integration


@pytest.fixture
def writers(context):
    if context[0].engine.dialect.name != "postgresql":
        pytest.skip("requires PostgreSQL transaction locks")
    return context


def test_staging_allows_other_sources_but_excludes_mutations(writers, monkeypatch):
    ledger, _, tokens = writers
    existing = approve(writers, propose(writers))
    staged, release = Event(), Event()
    record = ledger._event

    def pause(session, candidate, *args):
        record(session, candidate, *args)
        if candidate.value == "held":
            staged.set()
            assert release.wait(timeout=15)

    def bounded(conn):
        conn.exec_driver_sql("SET LOCAL lock_timeout = '500ms'")

    monkeypatch.setattr(ledger, "_event", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        held = pool.submit(propose, writers, "held", body="shared source")
        try:
            assert staged.wait(timeout=10)
            event.listen(ledger.engine, "begin", bounded)
            try:
                other = propose(writers, "unrelated")
                batch = [
                    dict(
                        subject="service",
                        predicate="db",
                        value=v,
                        valid_from="2030-01-01T00:00:00Z",
                    )
                    for v in ("a", "b")
                ]
                for operation in (
                    lambda: propose(writers, "another fragment", body="shared source"),
                    lambda: ledger.propose_many(tokens["agent"], "demo", batch),
                    lambda: ledger.withdraw_source(tokens["admin"], "demo", existing["source_id"]),
                    lambda: ledger.decide(
                        tokens["admin"], "demo", other["id"], "reject", 0, reason="test"
                    ),
                ):
                    with pytest.raises(OperationalError) as blocked:
                        operation()
                    assert blocked.value.orig.sqlstate == "55P03"
            finally:
                event.remove(ledger.engine, "begin", bounded)
        finally:
            release.set()
        assert held.result()["state"] == "proposed"
    assert len(ledger.visible(tokens["reader"], "demo")) == 1
    assert len(ledger.propose_many(tokens["agent"], "demo", batch)) == 2


def test_concurrent_fragments_share_one_source_and_deduplicate(writers):
    ledger, _, tokens = writers
    start = Barrier(4)

    def stage(fragment):
        start.wait(timeout=10)
        return propose(writers, fragment, body="one document", fragment=fragment)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(stage, ["a", "b", "a", "b"]))
    assert len({c["id"] for c in results}) == 2
    assert len({c["source_id"] for c in results}) == 1
    with Session(ledger.engine) as session:
        for model, count in ((Source, 1), (Candidate, 2), (GovernanceEvent, 2)):
            assert session.scalar(select(func.count()).select_from(model)) == count
    ledger.withdraw_source(tokens["admin"], "demo", results[0]["source_id"])
    with pytest.raises(Conflict):
        propose(writers, "a", body="one document", fragment="a")


def test_distinct_candidates_compete_for_one_head(writers):
    ledger, clock, tokens = writers
    candidates = [propose(writers, value) for value in ("a", "b")]
    clock.advance()
    start = Barrier(2)

    def decide(c):
        start.wait(timeout=10)
        try:
            return ledger.decide(
                tokens["admin"], "demo", c["id"], "approve", 0, reason="same head", expected_head=0
            )["id"]
        except Conflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [key for key in pool.map(decide, candidates) if key]
    assert len(winners) == 1
    assert [item.candidate_id for item, _ in ledger.pending()] == winners
    assert [item.candidate_id for item in ledger.visible(tokens["reader"], "demo")] == winners


def test_aborted_stage_leaves_source_available_to_retry(writers, monkeypatch):
    ledger, _, _ = writers
    record = ledger._event

    def interrupt(*args):
        record(*args)
        raise RuntimeError("abort before commit")

    with monkeypatch.context() as patch:
        patch.setattr(ledger, "_event", interrupt)
        with pytest.raises(RuntimeError, match="abort before commit"):
            propose(writers, "first", body="shared")
    with Session(ledger.engine) as session:
        for model in (Source, Candidate, GovernanceEvent):
            assert session.scalar(select(func.count()).select_from(model)) == 0
    assert propose(writers, "first", body="shared")["state"] == "proposed"
