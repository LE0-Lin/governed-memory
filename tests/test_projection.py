import pytest
from sqlalchemy.orm import Session

from governed_memory.ledger import Conflict
from governed_memory.models import ProjectionJob

from .conftest import approve, propose


def test_old_worker_completion_does_not_lose_new_projection_generation(context):
    ledger, _, _ = context
    approve(context, propose(context))
    item, generation = ledger.pending()[0]
    approve(context, propose(context, "PostgreSQL"))
    ledger.mark_projection(item.id, generation, None)
    with Session(ledger.engine) as s:
        job = s.get(ProjectionJob, item.id)
        assert job.generation > generation
        assert not job.completed


def test_preview_contains_overlapping_approved_change_set(context):
    ledger, _, tokens = context
    first = approve(context, propose(context))
    second = propose(context, "PostgreSQL")
    preview = ledger.preview(tokens["admin"], "demo", second["id"])
    assert preview["overlapping_versions"][0]["candidate_id"] == first["id"]
    assert preview["overlapping_versions"][0]["value"] == "SQLite"


def test_approval_cannot_apply_a_change_set_after_another_fact_approval(context):
    ledger, _, tokens = context
    first = propose(context)
    stale = propose(context, "PostgreSQL")
    preview = ledger.preview(tokens["admin"], "demo", stale["id"])
    approve(context, first)
    with pytest.raises(Conflict, match="fact head"):
        ledger.decide(
            tokens["admin"],
            "demo",
            stale["id"],
            "approve",
            0,
            reason="old preview",
            expected_head=preview["head_revision"],
        )


def test_new_generation_does_not_inherit_retry_priority(context):
    ledger, _, tokens = context
    approve(context, propose(context))
    [(item, generation)] = ledger.pending()
    ledger.mark_projection(item.id, generation, "embedding unavailable")
    ledger.withdraw_source(tokens["admin"], "demo", item.source_id)
    ledger.mark_projection(item.id, generation, "late failure")
    [(deletion, current)] = ledger.pending(limit=1, project="demo")
    assert deletion.withdrawn and current > generation
    with Session(ledger.engine) as session:
        job = session.get(ProjectionJob, item.id)
        assert job.error is None
        assert job.attempts == 2


@pytest.mark.parametrize(
    ("stale", "late"), [(True, None), (True, "lost response"), (False, "duplicate failure")]
)
def test_completed_deletion_stays_complete_after_late_receipts(context, stale, late):
    ledger, _, tokens = context
    root = approve(context, propose(context))
    [(old, generation)] = ledger.pending()
    ledger.withdraw_source(tokens["admin"], "demo", root["source_id"])
    [(deletion, current)] = ledger.pending()
    assert deletion.withdrawn and current > generation
    ledger.mark_projection(old.id, current, None)
    ledger.mark_projection(old.id, generation if stale else current, late)
    assert not ledger.pending()


@pytest.mark.integration
def test_expired_claim_receipts_cannot_complete_reclaimed_jobs(context):
    from sqlalchemy import text

    ledger, _, tokens = context
    if ledger.engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL claims")
    root = approve(context, propose(context))
    assert not ledger.claim_projections(1, "elsewhere")[1]
    stale, [(item, generation)] = ledger.claim_projections(1, "demo")
    assert ledger.pending() and not ledger.claim_projections(1, None)[1]
    with ledger.engine.begin() as conn:
        conn.execute(text("UPDATE projection_jobs SET lease_until=now()-interval '1 second'"))
    current, reclaimed = ledger.claim_projections(1, None)
    assert reclaimed == [(item, generation)] and current != stale
    receipt = [dict(id=item.id, generation=generation, error=None)]
    ledger.finish_projections(stale, receipt)
    assert ledger.pending() and not ledger.claim_projections(1, None)[1]

    # A deletion bypasses the old lease immediately, even before timeout.
    ledger.withdraw_source(tokens["admin"], "demo", root["source_id"])
    deletion, [(removed, next_gen)] = ledger.claim_projections(1, "demo")
    assert removed.withdrawn and next_gen == generation + 1
    ledger.finish_projections(current, receipt)
    assert ledger.pending() and not ledger.claim_projections(1, None)[1]
    ledger.finish_projections(deletion, [dict(id=item.id, generation=next_gen, error="offline")])
    retry, [(retried, gen)] = ledger.claim_projections(1, "demo")
    assert retried == removed and gen == next_gen
    ledger.finish_projections(retry, [dict(id=item.id, generation=gen, error=None)])
    assert not ledger.pending()


@pytest.mark.integration
def test_claim_skips_locked_prefix_and_rebuild_invalidates_token(context):
    from sqlalchemy import text

    ledger, _, tokens = context
    if ledger.engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL claims")
    approve(context, propose(context))
    approve(context, propose(context, "PostgreSQL"))
    [(first, _), (second, _)] = ledger.pending()
    with ledger.engine.begin() as conn:
        conn.execute(
            text("SELECT id FROM projection_jobs WHERE id=:id FOR UPDATE"), {"id": first.id}
        )
        _, [(claimed, _)] = ledger.claim_projections(1, None)
        assert claimed.id == second.id
    _, [(claimed, _)] = ledger.claim_projections(1, None)
    assert claimed.id == first.id
    ledger.requeue(tokens["admin"], "demo")
    assert len(ledger.claim_projections(2, None)[1]) == 2


@pytest.mark.integration
def test_upgrade_preserves_outstanding_projection(context):
    from governed_memory.db import initialize, require_current_schema

    ledger, _, _ = context
    if ledger.engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL claims")
    approve(context, propose(context))
    before = ledger.pending()
    with ledger.engine.begin() as conn:
        conn.exec_driver_sql(
            "ALTER TABLE projection_jobs DROP COLUMN claim_id, "
            "DROP COLUMN lease_until, DROP COLUMN ready_at"
        )
    with pytest.raises(RuntimeError, match="upgrade"):
        require_current_schema(ledger.engine)
    initialize(ledger.engine)
    initialize(ledger.engine)
    require_current_schema(ledger.engine)
    assert ledger.claim_projections(1, "demo")[1] == before


@pytest.mark.integration
def test_failed_withdrawal_precedes_later_arrivals(context):
    ledger, _, tokens = context
    if ledger.engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL scheduling")
    root = approve(context, propose(context))
    ledger.withdraw_source(tokens["admin"], "demo", root["source_id"])
    claim, [(item, generation)] = ledger.claim_projections(1, "demo")
    assert item.withdrawn
    ledger.finish_projections(claim, [dict(id=item.id, generation=generation, error="offline")])
    fresh = ledger.propose(
        tokens["agent"],
        "demo",
        subject="new-service",
        predicate="owner",
        value="team",
        valid_from="2030-01-01T00:00:00Z",
    )
    approve(context, fresh)
    _, [(next_item, _)] = ledger.claim_projections(1, "demo")
    assert next_item.id == item.id


@pytest.mark.integration
def test_repeated_failure_waits_but_new_generation_is_ready(context):
    from sqlalchemy import text

    ledger, _, tokens = context
    if ledger.engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL scheduling")
    root = approve(context, propose(context))
    for _ in range(2):
        claim, [(item, generation)] = ledger.claim_projections(1, "demo")
        with ledger.engine.connect() as conn:
            earliest = conn.scalar(text("SELECT statement_timestamp()+interval '1 second'"))
        ledger.finish_projections(claim, [dict(id=item.id, generation=generation, error="offline")])
    with ledger.engine.begin() as conn:
        assert conn.scalar(text("SELECT ready_at FROM projection_jobs")) >= earliest
        conn.execute(text("UPDATE projection_jobs SET ready_at=now()+interval '1 hour'"))
    assert ledger.pending() and not ledger.claim_projections(1, "demo")[1]
    ledger.withdraw_source(tokens["admin"], "demo", root["source_id"])
    claim, [(removed, newer)] = ledger.claim_projections(1, "demo")
    assert removed.withdrawn and newer > generation
    ledger.finish_projections(claim, [dict(id=removed.id, generation=newer, error="offline")])
    assert ledger.claim_projections(1, "demo")[1]


@pytest.mark.integration
def test_upgrade_from_leased_queue_preserves_claim(context):
    from governed_memory.db import initialize, require_current_schema

    ledger, _, _ = context
    if ledger.engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL scheduling")
    approve(context, propose(context))
    claim, [(item, generation)] = ledger.claim_projections(1, "demo")
    with ledger.engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE projection_jobs DROP COLUMN ready_at")
    with pytest.raises(RuntimeError, match="upgrade"):
        require_current_schema(ledger.engine)
    initialize(ledger.engine)
    assert ledger.pending() and not ledger.claim_projections(1, "demo")[1]
    ledger.finish_projections(claim, [dict(id=item.id, generation=generation, error=None)])
    assert not ledger.pending()
