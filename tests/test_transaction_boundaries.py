"""Force precise commit orders using independent connections, without timing sleeps."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from governed_memory.errors import Conflict, Denied
from governed_memory.identity import revoke_access
from governed_memory.models import (
    Candidate,
    FactVersion,
    GovernanceEvent,
    Grant,
    LineageEvent,
    ProjectionJob,
)

from .conftest import approve, propose


def test_correction_cannot_remove_its_own_evidence(context):
    ledger, _, tokens = context
    approve(context, propose(context))
    root = ledger.visible(tokens["admin"], "demo")[0]
    approve(
        context,
        ledger.propose(
            tokens["agent"],
            "demo",
            subject="build",
            predicate="driver",
            value="sqlite3",
            valid_from=root.valid_from,
            parent_ids=[root.id],
        ),
    )
    before = ledger.visible(tokens["reader"], "demo")
    build = next(item for item in before if item.subject == "build")
    replacement = propose(context, "PostgreSQL", parent_ids=[build.id])

    def counts():
        with Session(ledger.engine) as session:
            return [
                session.scalar(select(func.count()).select_from(model))
                for model in (FactVersion, GovernanceEvent, LineageEvent, ProjectionJob)
            ]

    pending = ledger.pending()
    original = counts()
    with pytest.raises(Conflict, match="own evidence"):
        approve(context, replacement)
    assert counts() == original
    assert ledger.pending() == pending
    assert set(ledger.visible(tokens["reader"], "demo")) == set(before)
    preview = ledger.preview(tokens["admin"], "demo", replacement["id"])
    assert (preview["state"], preview["head_revision"]) == ("proposed", 1)


@pytest.mark.integration
@pytest.mark.parametrize("writer", ["approver", "agent"])
def test_queued_writer_loses_its_grant_before_getting_project_lock(context, writer):
    ledger, clock, tokens = context
    if ledger.engine.dialect.name != "postgresql":
        pytest.skip("requires PostgreSQL advisory locks")
    candidate = propose(context)
    clock.advance()
    waiting = Event()

    def on_lock(conn, cursor, statement, *args):
        if "pg_advisory_xact_lock" in statement:
            waiting.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(ledger.engine) as holder, holder.begin():
            ledger._lock_project(holder, "demo")
            event.listen(ledger.engine, "before_cursor_execute", on_lock)
            try:
                if writer == "agent":
                    future = pool.submit(propose, context, "queued proposal")
                else:
                    future = pool.submit(
                        ledger.decide,
                        tokens["approver"],
                        "demo",
                        candidate["id"],
                        "approve",
                        0,
                        reason="queued review",
                        expected_head=0,
                    )
                assert waiting.wait(timeout=10)
                revoke_access(ledger.engine, tokens["admin"], "demo", writer)
            finally:
                event.remove(ledger.engine, "before_cursor_execute", on_lock)
        with pytest.raises(Denied):
            future.result(timeout=10)
    with Session(ledger.engine) as session:
        assert session.scalar(select(func.count()).select_from(Candidate)) == 1
        assert session.get(Candidate, candidate["id"]).state == "proposed"
    assert ledger.pending() == []


@pytest.mark.integration
def test_writer_holds_local_grant_through_policy_check(context, monkeypatch):
    ledger, clock, tokens = context
    if ledger.engine.dialect.name != "postgresql":
        pytest.skip("requires PostgreSQL row locks")
    candidate = propose(context)
    clock.advance()
    check = ledger.policy.check

    def during_decision(decision):
        check(decision)
        with Session(ledger.engine) as other, pytest.raises(OperationalError) as blocked:
            other.get(Grant, ("approver", "demo"), with_for_update={"nowait": True})
        assert blocked.value.orig.sqlstate == "55P03"  # lock_not_available

    monkeypatch.setattr(ledger.policy, "check", during_decision)
    result = ledger.decide(
        tokens["approver"], "demo", candidate["id"], "approve", 0, reason="review", expected_head=0
    )
    assert result["state"] == "active"
    revoke_access(ledger.engine, tokens["admin"], "demo", "approver")
    with pytest.raises(Denied):
        ledger.visible(tokens["approver"], "demo")


@pytest.mark.integration
def test_one_visibility_read_never_combines_incompatible_commits(context):
    ledger, _, tokens = context
    if ledger.engine.dialect.name != "postgresql":
        pytest.skip("requires independent PostgreSQL transactions")
    first = approve(context, propose(context))
    other = approve(
        context,
        ledger.propose(
            tokens["agent"],
            "demo",
            subject="python",
            predicate="runtime",
            value="3.12",
            valid_from="2030-01-01T00:00:00Z",
        ),
    )
    parent = next(e for e in ledger.visible(tokens["reader"], "demo") if e.subject == "python")
    approve(
        context,
        ledger.propose(
            tokens["agent"],
            "demo",
            subject="build",
            predicate="runtime",
            value="cp312",
            valid_from=parent.valid_from,
            parent_ids=[parent.id],
        ),
    )
    ids = [e.id for e in ledger.visible(tokens["reader"], "demo") if e.id != parent.id]

    def read():
        return {e.subject for e in ledger.visible(tokens["reader"], "demo", memory_ids=ids)}

    # The only committed views are {storage, build}, {build}, then {}.
    assert read() == {"storage", "build"}
    fired = False

    def after_versions(conn, cursor, statement, *args):
        nonlocal fired
        if not fired and "FROM fact_versions" in statement:
            fired = True
            ledger.withdraw_source(tokens["admin"], "demo", first["source_id"])
            ledger.withdraw_source(tokens["admin"], "demo", other["source_id"])

    event.listen(ledger.engine, "after_cursor_execute", after_versions)
    try:
        during = read()
    finally:
        event.remove(ledger.engine, "after_cursor_execute", after_versions)
    assert fired and read() == set()
    assert during == {"storage", "build"}


@pytest.mark.integration
def test_preview_uses_the_same_snapshot_for_candidate_and_head(context):
    ledger, clock, tokens = context
    if ledger.engine.dialect.name != "postgresql":
        pytest.skip("requires independent PostgreSQL transactions")
    staged = propose(context)
    clock.advance()
    approved = False

    def after_events(conn, cursor, statement, *args):
        nonlocal approved
        if not approved and "FROM governance_events" in statement:
            approved = True
            ledger.decide(
                tokens["admin"],
                "demo",
                staged["id"],
                "approve",
                0,
                reason="another review",
                expected_head=0,
            )

    event.listen(ledger.engine, "after_cursor_execute", after_events)
    try:
        during = ledger.preview(tokens["approver"], "demo", staged["id"])
    finally:
        event.remove(ledger.engine, "after_cursor_execute", after_events)
    assert approved
    assert (during["state"], during["head_revision"], during["overlapping_versions"]) == (
        "proposed",
        0,
        [],
    )
    after = ledger.preview(tokens["approver"], "demo", staged["id"])
    assert (after["state"], after["head_revision"]) == ("active", 1)


@pytest.mark.integration
def test_worker_ack_during_withdrawal_cannot_swallow_graph_deletion(context):
    ledger, _, tokens = context
    if ledger.engine.dialect.name != "postgresql":
        pytest.skip("requires independent PostgreSQL transactions")
    root = approve(context, propose(context))
    ((item, generation),) = ledger.pending()
    acked = False

    def finish_old_delivery(conn, cursor, statement, *args):
        nonlocal acked
        if not acked and statement.startswith("UPDATE projection_jobs"):
            acked = True
            ledger.mark_projection(item.id, generation, None)

    event.listen(ledger.engine, "before_cursor_execute", finish_old_delivery)
    try:
        ledger.withdraw_source(tokens["admin"], "demo", root["source_id"])
    finally:
        event.remove(ledger.engine, "before_cursor_execute", finish_old_delivery)
    assert acked and not ledger.visible(tokens["reader"], "demo")
    assert [(e.id, e.withdrawn, g) for e, g in ledger.pending()] == [
        (item.id, True, generation + 1)
    ]
    ledger.mark_projection(item.id, generation + 1, None)
    assert not ledger.pending()
