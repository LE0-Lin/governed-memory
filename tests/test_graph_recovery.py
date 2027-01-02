"""Interleave two outbox drains at the graph commit boundary."""

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from uuid import uuid4

import pytest

from governed_memory.errors import Conflict
from governed_memory.graph_adapter import GraphProjection, ProjectionPoller, project_pending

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


@pytest.fixture
def inserts(context, projection, monkeypatch):
    ledger, _, tokens = context
    if ledger.engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL claims")
    graph, group = projection
    # Isolate at claim time so the worker can use the built-in bulk adapter.
    monkeypatch.setattr(graph, "upsert", GraphProjection.upsert.__get__(graph))
    claim = ledger.claim_projections

    def isolated_claim(*args):
        token, rows = claim(*args)
        return token, [(replace(item, project=group), gen) for item, gen in rows]

    monkeypatch.setattr(ledger, "claim_projections", isolated_claim)
    for predicate in ("owner", "backup", "region"):
        approve(
            context,
            ledger.propose(
                tokens["agent"],
                "demo",
                subject="service",
                predicate=predicate,
                value=predicate + "-value",
                valid_from="2030-01-01T00:00:00Z",
            ),
        )
    return ledger, graph, group, tokens["admin"]


async def test_bulk_rollback_then_lost_receipt(inserts, monkeypatch):
    ledger, graph, group, _ = inserts
    ops = graph.graph.driver.entity_edge_ops
    save = ops.save_bulk

    async def rollback(*args, **kwargs):
        await save(*args, **kwargs)
        raise ConnectionError("before graph commit")

    with monkeypatch.context() as patch:
        patch.setattr(ops, "save_bulk", rollback)
        assert await project_pending(ledger, graph) == {"projected": 0, "failed": 3}
    assert await counts(graph, group) == (0, 0)

    def crash(*args):
        raise ConnectionError("after graph commit")

    with monkeypatch.context() as patch:
        patch.setattr(ledger, "finish_projections", crash)
        with pytest.raises(ConnectionError, match="after graph commit"):
            await project_pending(ledger, graph)
    assert await counts(graph, group) == (7, 3)
    with ledger.engine.begin() as conn:
        conn.exec_driver_sql("UPDATE projection_jobs SET lease_until=now()-interval '1 second'")
    assert await project_pending(ledger, graph) == {"projected": 3, "failed": 0}
    assert await counts(graph, group) == (7, 3)
    assert not ledger.pending()


async def test_withdraw_during_bulk_preparation(inserts, monkeypatch):
    ledger, graph, group, admin = inserts
    prepare = graph._entities
    paused, resume = asyncio.Event(), asyncio.Event()
    captured = []

    async def pause(item):
        captured.append(item)
        if len(captured) == 1:
            paused.set()
            await resume.wait()
        return await prepare(item)

    monkeypatch.setattr(graph, "_entities", pause)
    worker = asyncio.create_task(project_pending(ledger, graph))
    try:
        await asyncio.wait_for(paused.wait(), 10)
        ledger.withdraw_source(admin, "demo", captured[0].source_id)
        assert await project_pending(ledger, graph) == {"projected": 1, "failed": 0}
    finally:
        resume.set()
        await worker
    assert not ledger.pending()
    rows, _, _ = await graph.graph.driver.execute_query(
        "MATCH (s)-[e:RELATES_TO {group_id:$g}]->(t) "
        "RETURN e.uuid AS id,e.source_id AS src,e.support_source_ids AS refs,"
        "e.valid_at AS valid,e.fact AS fact,e.embedding_profile AS profile,"
        "s.uuid=e.source_uuid AND t.uuid=e.target_uuid AS linked",
        g=group,
    )
    expected = {item.id: item for item in captured[1:]}
    assert len(rows) == len(expected) == 2
    for row in rows:
        item = expected[row["id"]]
        assert row["linked"] and row["src"] == item.source_id and row["refs"] == [item.source_id]
        assert row["valid"].to_native() == item.valid_from and row["fact"] == item.text
        assert row["profile"] == graph.embedding_profile


async def test_bulk_isolates_embedding_failure(inserts, monkeypatch):
    ledger, graph, group, _ = inserts
    prepare = graph._entities

    async def fail_one(item):
        if item.value == "backup-value":
            raise ValueError("bad input")
        return await prepare(item)

    monkeypatch.setattr(graph, "_entities", fail_one)
    assert await project_pending(ledger, graph) == {"projected": 2, "failed": 1}
    assert [item.value for item, _ in ledger.pending()] == ["backup-value"]
    assert await counts(graph, group) == (5, 2)


async def test_failed_chunk_does_not_rollback_other_chunks(inserts, monkeypatch):
    ledger, graph, group, _ = inserts
    ops = graph.graph.driver.entity_edge_ops
    save = ops.save_bulk
    sizes = []

    async def fail_first(driver, edges, **kwargs):
        sizes.append(len(edges))
        await save(driver, edges, **kwargs)
        if len(sizes) == 1:
            raise ConnectionError("rollback first chunk")

    monkeypatch.setattr(graph, "_batch_size", 2)
    monkeypatch.setattr(ops, "save_bulk", fail_first)
    assert await project_pending(ledger, graph) == {"projected": 1, "failed": 2}
    assert sizes == [2, 1]
    assert await counts(graph, group) == (3, 1)
    assert await project_pending(ledger, graph) == {"projected": 2, "failed": 0}
    assert await counts(graph, group) == (7, 3)
    assert not ledger.pending()


async def test_mixed_claim_deletes_before_bad_insert(inserts, monkeypatch):
    ledger, graph, group, admin = inserts
    assert (await project_pending(ledger, graph))["projected"] == 3
    ledger.requeue(admin, "demo")
    removed = ledger.pending()[0][0]
    ledger.withdraw_source(admin, "demo", removed.source_id)
    ops = graph.graph.driver.entity_edge_ops
    calls = []

    async def unavailable(*args, **kwargs):
        calls.append(await counts(graph, group))
        raise ConnectionError("connection lost only on insert")

    worker = ProjectionPoller(ledger, graph, "demo")
    with monkeypatch.context() as patch:
        patch.setattr(ops, "save_bulk", unavailable)
        assert await worker.poll() == {"projected": 1, "failed": 2}
    assert calls == [(7, 2)]
    assert worker.delay == 0
    assert len(ledger.pending()) == 2
    assert await worker.poll() == {"projected": 2, "failed": 0}
    assert await counts(graph, group) == (7, 2)


async def test_graph_rejects_one_property(inserts, monkeypatch):
    ledger, graph, group, _ = inserts
    prepare = graph._entities

    async def malformed(item):
        nodes, edge = await prepare(item)
        if item.value == "backup-value":
            # Neo4j accepts maps as query parameters but not as stored properties.
            edge.attributes["invalid"] = {"nested": "value"}
        return nodes, edge

    worker = ProjectionPoller(ledger, graph, "demo")
    with monkeypatch.context() as patch:
        patch.setattr(graph, "_entities", malformed)
        result = await worker.poll()
    with ledger.engine.connect() as conn:
        failures = (
            conn.exec_driver_sql("SELECT error FROM projection_jobs WHERE NOT completed")
            .scalars()
            .all()
        )
    assert result == {"projected": 2, "failed": 1}, failures
    assert worker.delay == 0
    assert [item.value for item, _ in ledger.pending()] == ["backup-value"]
    assert await counts(graph, group) == (5, 2)
    assert await worker.poll() == {"projected": 1, "failed": 0}
    assert await counts(graph, group) == (7, 3)
