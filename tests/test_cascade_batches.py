"""Compare history, audit records and both outboxes after a correction."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from governed_memory.models import (
    Candidate,
    FactHead,
    FactVersion,
    GovernanceEvent,
    LineageDelivery,
    LineageEvent,
    ProjectionJob,
)

from .conftest import approve, propose
from .test_dependencies import derive


def test_shared_descendant_and_repeated_fact_heads(context):
    ledger, _, tokens = context
    root = approve(context, propose(context))
    earlier = approve(context, derive(context, root, "left", locator="first"))
    left = approve(context, derive(context, root, "left", locator="later"))
    right = approve(context, derive(context, root, "right"))
    inputs = [
        e.id
        for e in ledger.visible(tokens["admin"], "demo")
        if e.candidate_id in {left["id"], right["id"]}
    ]
    assert len(inputs) == 2
    shared = approve(
        context,
        ledger.propose(
            tokens["agent"],
            "demo",
            subject="release",
            predicate="status",
            value="ready",
            valid_from="2030-01-01T00:00:00Z",
            parent_ids=inputs,
        ),
    )
    staged = derive(context, shared, "pending")
    ids = {c["id"] for c in (earlier, left, right, shared, staged)}
    for item, generation in ledger.pending():
        ledger.mark_projection(item.id, generation, None)
    with Session(ledger.engine) as s:
        assert s.get(FactHead, left["fact_id"]).revision == 2
        before = {
            v.id: s.get(ProjectionJob, v.id).generation
            for v in s.scalars(select(FactVersion).where(FactVersion.candidate_id.in_(ids)))
        }
        assert len(before) == 4
    approve(context, propose(context, "PostgreSQL"))
    with Session(ledger.engine) as s:
        assert s.get(FactHead, left["fact_id"]).revision == 4
        for key, generation in before.items():
            job = s.get(ProjectionJob, key)
            assert not job.completed and job.generation == generation + 1
        events = s.scalars(
            select(GovernanceEvent).where(
                GovernanceEvent.candidate_id.in_(ids),
                GovernanceEvent.action.in_(("rejected", "revoked")),
            )
        ).all()
        assert len(events) == len(ids) and {e.candidate_id for e in events} == ids
        for event in events:
            child = s.get(Candidate, event.candidate_id)
            assert child.state == event.action and child.revision == event.revision
            assert event.action == ("rejected" if child.id == staged["id"] else "revoked")
            assert not s.get(LineageDelivery, event.id).completed
            payload = s.get(LineageEvent, event.id).payload
            assert payload["run"]["runId"] == event.id
            if child.id == shared["id"]:
                assert {i["name"] for i in payload["inputs"]} == {
                    "source/" + child.source_id,
                    *("snapshot/" + key for key in inputs),
                }
            if child.id == staged["id"]:
                assert [o["name"] for o in payload["outputs"]] == ["candidate/" + child.id]


def test_late_cascade_failure_rolls_back_every_descendant(context, monkeypatch):
    ledger, _, tokens = context
    root = approve(context, propose(context))
    children = [approve(context, derive(context, root, subject)) for subject in ("left", "right")]
    correction = propose(context, "PostgreSQL")
    for item, generation in ledger.pending():
        ledger.mark_projection(item.id, generation, None)

    def state():
        with Session(ledger.engine) as s:
            return [
                set(s.execute(select(*columns)).all())
                for columns in (
                    (Candidate.id, Candidate.state, Candidate.revision),
                    (FactHead.fact_id, FactHead.revision),
                    (FactVersion.id, FactVersion.system_until),
                    (GovernanceEvent.id,),
                    (LineageEvent.id,),
                    (LineageDelivery.id, LineageDelivery.completed),
                    (ProjectionJob.id, ProjectionJob.completed, ProjectionJob.generation),
                )
            ]

    before = state()
    queue = ledger._queue_candidates

    def interrupt(session, ids, **kwargs):
        queue(session, ids, **kwargs)
        if children[0]["id"] in ids:
            raise RuntimeError("abort after projection update")

    with monkeypatch.context() as patch:
        patch.setattr(ledger, "_queue_candidates", interrupt)
        with pytest.raises(RuntimeError, match="abort after"):
            approve(context, correction)
    assert state() == before
    assert approve(context, correction)["state"] == "active"


def test_rebuild_keeps_attempt_counts_and_restores_missing_jobs(context):
    ledger, _, tokens = context
    root = approve(context, propose(context))
    approve(context, derive(context, root))
    (existing, generation), (missing, _) = ledger.pending()
    ledger.mark_projection(existing.id, generation, "offline")
    with Session(ledger.engine) as session, session.begin():
        session.delete(session.get(ProjectionJob, missing.id))
    ledger.requeue(tokens["admin"], "demo")
    with Session(ledger.engine) as session:
        old = session.get(ProjectionJob, existing.id)
        new = session.get(ProjectionJob, missing.id)
        assert (old.generation, old.attempts, old.error, old.completed) == (
            generation + 1,
            1,
            None,
            False,
        )
        assert (new.generation, new.attempts, new.completed) == (0, 0, False)


@pytest.mark.integration
def test_postgres_cascade_crosses_array_parameter_boundary(engine, monkeypatch):
    if engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL array parameters")
    from eval import approval_cost as study

    # Use the single warm-up graph without running the performance experiment.
    monkeypatch.setattr(study, "SIZE", 0)
    monkeypatch.setitem(study.SHAPES, "large", 1025)
    tokens, keys, data = study.seed(engine, "large", 1)
    ledger = study.Ledger(engine, lambda: study.NOW)
    ledger.decide(tokens[0], study.PROJECT, keys[0], "approve", 0, reason="large", expected_head=1)
    study.verify(engine, data)


def test_correction_reopens_and_repairs_missing_jobs(context):
    ledger, _, _ = context
    root = approve(context, propose(context))
    build = approve(context, derive(context, root))
    existing = next(item for item, _ in ledger.pending() if item.candidate_id == build["id"])
    ledger.mark_projection(existing.id, 0, "network")
    other = approve(context, derive(context, root, "other"))
    missing = next(item for item, _ in ledger.pending() if item.candidate_id == other["id"])
    with Session(ledger.engine) as session, session.begin():
        session.delete(session.get(ProjectionJob, missing.id))

    approve(context, propose(context, "PostgreSQL"))
    with Session(ledger.engine) as session:
        retried = session.get(ProjectionJob, existing.id)
        restored = session.get(ProjectionJob, missing.id)
        assert (retried.generation, retried.attempts, retried.error) == (1, 1, None)
        assert (restored.generation, restored.attempts, restored.error) == (0, 0, None)
    withdrawn = {item.id for item, _ in ledger.pending(project="demo") if item.withdrawn}
    assert {existing.id, missing.id} <= withdrawn
