"""Storage-level checks for bounded temporal reads on both supported dialects."""

from datetime import timedelta

import pytest
from sqlalchemy import event, insert, select

from governed_memory.db import initialize
from governed_memory.models import Candidate, FactVersion

from .conftest import approve, propose


def test_large_id_filter_keeps_access_and_both_time_axes(context):
    ledger, clock, tokens = context
    candidate = approve(context, propose(context))
    old = ledger.visible(tokens["reader"], "demo")[0]
    known = clock()
    approve(context, propose(context, "PostgreSQL"))
    ids = [f"missing-{i}" for i in range(65536)] + [old.id, old.id]
    assert ledger.visible(tokens["reader"], "demo", memory_ids=ids) == []
    assert ledger.visible(tokens["reader"], "demo", memory_ids=ids, known_at=known) == [old]
    ledger.withdraw_source(tokens["admin"], "demo", candidate["source_id"])
    assert ledger.visible(tokens["reader"], "demo", memory_ids=ids, known_at=known) == []


def test_visibility_across_fetch_batches_never_loads_document_bodies(context):
    ledger, _, tokens = context
    approve(context, propose(context, body="session notes " * 2000))
    # Copy the approved read fixture to put the last fragment in a second fetch.
    count = 1024
    with ledger.engine.begin() as conn:
        candidate = conn.execute(select(Candidate)).mappings().one()
        version = conn.execute(select(FactVersion)).mappings().one()
        conn.execute(
            insert(Candidate),
            [
                dict(
                    candidate, id=f"c{i}", fact_id=f"f{i}", subject=f"app{i}", fragment=f"line:{i}"
                )
                for i in range(count)
            ],
        )
        conn.execute(
            insert(FactVersion),
            [
                dict(
                    version,
                    id=f"v{i}",
                    fact_id=f"f{i}",
                    candidate_id=f"c{i}",
                    text=f"app{i} | database: SQLite",
                )
                for i in range(count)
            ],
        )

    statements = []

    def capture(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(ledger.engine, "before_cursor_execute", capture)
    try:
        rows = ledger.visible(tokens["reader"], "demo")
    finally:
        event.remove(ledger.engine, "before_cursor_execute", capture)
    assert len(rows) == count + 1
    assert {r.fragment for r in rows} == {"proposal"} | {f"line:{i}" for i in range(count)}
    assert all("sources.body" not in sql for sql in statements)
    assert len(statements) <= 10


@pytest.mark.integration
def test_upgrade_restores_temporal_index_on_existing_history(context):
    ledger, _, tokens = context
    if ledger.engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL expression index")
    approve(context, propose(context))
    rows = ledger.visible(tokens["reader"], "demo")
    with ledger.engine.begin() as conn:
        conn.exec_driver_sql("DROP INDEX ix_fact_versions_time")
    initialize(ledger.engine)
    with ledger.engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT to_regclass('ix_fact_versions_time')").scalar()
    assert ledger.visible(tokens["reader"], "demo") == rows


def test_nested_corrections_match_last_known_covering_decision(context):
    """Independent point oracle. No splitting, coalescing or snapshot state."""
    ledger, clock, tokens = context
    origin = clock()
    history = []
    for start, stop in [(0, None), (2, 9), (4, 6), (1, 5), (6, None), (3, 8), (0, 1)]:
        value = f"v{len(history)}"
        candidate = ledger.propose(
            tokens["agent"],
            "demo",
            subject="storage",
            predicate="database",
            value=value,
            valid_from=origin + timedelta(days=start),
            valid_until=origin + timedelta(days=stop) if stop is not None else None,
        )
        approve(context, candidate)
        history.append((clock(), start, stop, value))

    for known in [origin, *(entry[0] for entry in history)]:
        for day in range(-1, 11):
            expected = next(
                (
                    value
                    for recorded, start, stop, value in reversed(history)
                    if recorded <= known and start <= day and (stop is None or day < stop)
                ),
                None,
            )
            rows = ledger.visible(
                tokens["reader"], "demo", valid_at=origin + timedelta(days=day), known_at=known
            )
            assert [item.value for item in rows] == ([] if expected is None else [expected])
            assert all(item.system_until is None for item in rows)
