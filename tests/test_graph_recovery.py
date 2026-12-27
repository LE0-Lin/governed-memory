"""Interleave two outbox drains at the graph commit boundary."""

import os
from dataclasses import replace
from uuid import uuid4

import pytest

from governed_memory.graph_adapter import GraphProjection, project_pending

from .conftest import approve, propose


@pytest.mark.integration
async def test_late_write_without_ack_after_completed_withdrawal(context):
    uri = os.getenv("GM_TEST_NEO4J_URI")
    if not uri:
        pytest.skip("requires Neo4j")
    ledger, _, tokens = context
    decision = approve(context, propose(context))
    group = "recovery-" + uuid4().hex

    class IsolatedGraph(GraphProjection):
        async def upsert(self, item, **kwargs):
            await super().upsert(replace(item, project=group), **kwargs)

    graph = IsolatedGraph(uri, "neo4j", os.environ["GM_TEST_NEO4J_PASSWORD"])

    async def edge_count():
        rows, _, _ = await graph.graph.driver.execute_query(
            "MATCH ()-[e:RELATES_TO {group_id:$group}]->() RETURN count(e) AS n", group=group
        )
        return rows[0]["n"]

    try:
        await graph.initialize()
        # A has fetched its batch. B projects the same version and then its deletion.
        [(stale, generation)] = ledger.pending()
        assert generation == 0
        assert await project_pending(ledger, graph) == {"projected": 1, "failed": 0}
        assert await edge_count() == 1
        ledger.withdraw_source(tokens["admin"], "demo", decision["source_id"])
        assert await project_pending(ledger, graph) == {"projected": 1, "failed": 0}
        assert await edge_count() == 0
        # A commits in Neo4j and dies before mark_projection. Restart the drain.
        await graph.upsert(stale)
        assert await project_pending(ledger, graph) == {"projected": 0, "failed": 0}
        assert ledger.visible(tokens["agent"], "demo") == []
        assert await edge_count() == 0
    finally:
        await graph.graph.driver.execute_query(
            "MATCH (n:Entity {group_id:$group}) DETACH DELETE n", group=group
        )
        await graph.close()
