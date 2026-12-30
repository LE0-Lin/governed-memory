"""Interleave two outbox drains at the graph commit boundary."""

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from uuid import uuid4

import pytest

from governed_memory.errors import Conflict
from governed_memory.graph_adapter import GraphProjection, project_pending

from .conftest import approve, propose

pytestmark = pytest.mark.integration


@pytest.fixture
async def projection():
    uri = os.getenv("GM_TEST_NEO4J_URI")
    if not uri:
        pytest.skip("requires Neo4j")
    group = "recovery-" + uuid4().hex

    class IsolatedGraph(GraphProjection):
        async def upsert(self, item, **kwargs):
            await super().upsert(replace(item, project=group), **kwargs)

    graph = IsolatedGraph(uri, "neo4j", os.environ["GM_TEST_NEO4J_PASSWORD"])

    try:
        await graph.initialize()
        yield graph, group
    finally:
        await graph.graph.driver.execute_query(
            "MATCH (n:Entity|GMProjection {group_id:$group}) DETACH DELETE n", group=group
        )
        await graph.close()


async def counts(graph, group):
    rows, _, _ = await graph.graph.driver.execute_query(
        "MATCH (n:Entity|GMProjection {group_id:$group}) "
        "OPTIONAL MATCH (n)-[e:RELATES_TO]->() "
        "RETURN count(DISTINCT n) AS nodes, count(e) AS edges",
        group=group,
    )
    return rows[0]["nodes"], rows[0]["edges"]


async def test_late_write_without_ack_after_completed_withdrawal(context, projection):
    ledger, _, tokens = context
    decision = approve(context, propose(context))
    graph, group = projection
    # A has fetched its batch. B projects the same version and then its deletion.
    [(stale, generation)] = ledger.pending()
    assert generation == 0
    assert await project_pending(ledger, graph) == {"projected": 1, "failed": 0}
    assert await counts(graph, group) == (3, 1)
    ledger.withdraw_source(tokens["admin"], "demo", decision["source_id"])
    assert await project_pending(ledger, graph) == {"projected": 1, "failed": 0}
    assert await counts(graph, group) == (3, 0)
    # A commits in Neo4j and dies before mark_projection. Restart the drain.
    await graph.upsert(stale, generation=generation)
    assert await project_pending(ledger, graph) == {"projected": 0, "failed": 0}
    # A different worker can still acknowledge the old batch after restart.
    ledger.mark_projection(stale.id, generation, None)
    assert await project_pending(ledger, graph) == {"projected": 0, "failed": 0}
    assert ledger.visible(tokens["agent"], "demo") == []
    assert await counts(graph, group) == (3, 0)


async def test_rollback_then_duplicate_delivery(context, projection, monkeypatch):
    ledger, _, _ = context
    approve(context, propose(context))
    graph, group = projection
    ops = graph.graph.driver.entity_edge_ops
    save = ops.save

    async def interrupt(*args, **kwargs):
        await save(*args, **kwargs)
        raise ConnectionError("stop before commit")

    with monkeypatch.context() as patch:
        patch.setattr(ops, "save", interrupt)
        assert await project_pending(ledger, graph) == {"projected": 0, "failed": 1}
    assert await counts(graph, group) == (0, 0)

    # Both retries commit but lose their acknowledgements.
    [(item, generation)] = ledger.pending()
    await asyncio.gather(*(graph.upsert(item, generation=generation) for _ in range(2)))
    assert await counts(graph, group) == (3, 1)
    assert await project_pending(ledger, graph) == {"projected": 1, "failed": 0}
    assert not ledger.pending()
    assert await counts(graph, group) == (3, 1)


async def test_competing_corrections_project_only_the_winner(context, projection):
    ledger, clock, tokens = context
    if ledger.engine.dialect.name != "postgresql":
        pytest.skip("requires independent PostgreSQL writers")
    graph, group = projection
    approve(context, propose(context))
    [(old, generation)] = ledger.pending()
    proposals = [propose(context, value) for value in ("DuckDB", "PostgreSQL")]
    clock.advance()
    start = Barrier(2)

    def correct(candidate):
        start.wait(timeout=10)
        try:
            return ledger.decide(
                tokens["approver"],
                "demo",
                candidate["id"],
                "approve",
                0,
                reason="concurrent correction",
                expected_head=1,
            )["id"]
        except Conflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [key for key in pool.map(correct, proposals) if key]
    assert len(winners) == 1
    assert [e.candidate_id for e in ledger.visible(tokens["reader"], "demo")] == winners
    assert await project_pending(ledger, graph) == {"projected": 2, "failed": 0}
    await graph.upsert(old, generation=generation)
    rows, _, _ = await graph.graph.driver.execute_query(
        "MATCH ()-[e:RELATES_TO {group_id:$group}]->() "
        "RETURN e.candidate_id AS candidate, e.expired_at IS NULL AS current",
        group=group,
    )
    assert sorted((r["current"], r["candidate"]) for r in rows) == [
        (False, old.candidate_id),
        (True, winners[0]),
    ]


async def test_failed_embedding_does_not_starve_unrelated_deletion(
    context, projection, monkeypatch
):
    ledger, _, tokens = context
    graph, group = projection
    for subject in ("frontend", "backend"):
        candidate = ledger.propose(
            tokens["agent"],
            "demo",
            subject=subject,
            predicate="owner",
            value="platform",
            valid_from="2030-01-01T00:00:00Z",
        )
        approve(context, candidate)
    assert await project_pending(ledger, graph) == {"projected": 2, "failed": 0}
    ledger.requeue(tokens["admin"], "demo")
    [(first, _), (second, _)] = ledger.pending()
    ledger.withdraw_source(tokens["admin"], "demo", second.source_id)

    async def unavailable(text):
        raise ConnectionError("embedding service down")

    with monkeypatch.context() as patch:
        patch.setattr(graph.embedder, "create", unavailable)
        for _ in range(3):
            await project_pending(ledger, graph, limit=1, project="demo")
        assert (await counts(graph, group))[1] == 1
        assert [e.id for e, _ in ledger.pending()] == [first.id]
    if ledger.engine.dialect.name == "postgresql":
        # Simulate the retry deadline passing after two embedding failures.
        with ledger.engine.begin() as conn:
            conn.exec_driver_sql("UPDATE projection_jobs SET ready_at=now() WHERE NOT completed")
    assert await project_pending(ledger, graph, limit=1, project="demo") == {
        "projected": 1,
        "failed": 0,
    }
    assert not ledger.pending()


async def test_batch_delete_replay_after_graph_commit(context, projection):
    from sqlalchemy import text

    ledger, _, tokens = context
    if ledger.engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL claims")
    graph, group = projection
    decision = approve(context, propose(context))
    second = ledger.propose(
        tokens["agent"],
        "demo",
        subject="other",
        predicate="owner",
        value="infra",
        valid_from="2030-01-01T00:00:00Z",
    )
    approve(context, second)
    initial = ledger.pending()
    assert await project_pending(ledger, graph) == {"projected": 2, "failed": 0}
    assert (await counts(graph, group))[1] == 2
    for source in (decision["source_id"], second["source_id"]):
        ledger.withdraw_source(tokens["admin"], "demo", source)
    _, batch = ledger.claim_projections(2, "demo")
    assert len(batch) == 2 and all(item.withdrawn for item, _ in batch)
    deletions = [(replace(item, project=group), gen) for item, gen in batch]
    await graph._delete_batch(deletions)
    assert (await counts(graph, group))[1] == 0
    # Simulate losing the SQL receipt after a graph commit.
    with ledger.engine.begin() as conn:
        conn.execute(text("UPDATE projection_jobs SET lease_until=now()-interval '1 second'"))
    claim, retry = ledger.claim_projections(2, "demo")
    assert retry == batch
    await graph._delete_batch(deletions)
    ledger.finish_projections(
        claim, [dict(id=item.id, generation=gen, error=None) for item, gen in retry]
    )
    assert not ledger.pending()
    # A newer graph generation must survive an old batch replay.
    await graph.upsert(initial[0][0], generation=2)
    await graph._delete_batch(deletions)
    assert (await counts(graph, group))[1] == 1
