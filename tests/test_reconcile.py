import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from governed_memory.cli import graph_operation, parser
from governed_memory.graph_adapter import GraphProjection, project_pending
from governed_memory.identity import bootstrap, issue_credential
from governed_memory.ledger import Ledger
from governed_memory.reconcile import reconcile
from governed_memory.settings import Settings

from .conftest import Clock, approve, propose


def missing(key):
    return dict(id=key, marked=False, generation=None, edge=None)


async def test_requires_admin_and_ignores_inflight_claims(context):
    ledger, _, tokens = context
    approve(context, propose(context))
    driver = SimpleNamespace(execute_query=AsyncMock())
    with pytest.raises(PermissionError):
        await reconcile(ledger, tokens["reader"], "demo", driver, "profile", repair=True)
    claim, batch = ledger.claim_projections(1, "demo")
    report = await reconcile(ledger, tokens["admin"], "demo", driver, "profile", repair=True)
    assert report["pending"] == 1 and report["queued"] == 0
    driver.execute_query.assert_not_called()
    [(item, gen)] = batch
    if claim:
        ledger.finish_projections(claim, [dict(id=item.id, generation=gen, error=None)])
        assert not ledger.pending()


async def test_concurrent_withdrawal_supersedes_repair(context):
    ledger, _, tokens = context
    decision = approve(context, propose(context))
    [(item, generation)] = ledger.pending()
    ledger.mark_projection(item.id, generation, None)

    async def stale_read(*args, **kwargs):
        ledger.withdraw_source(tokens["admin"], "demo", decision["source_id"])
        [(withdrawn, new)] = ledger.pending()
        assert withdrawn.withdrawn and new > generation
        ledger.mark_projection(item.id, new, None)
        return [missing(item.id)], None, None

    driver = SimpleNamespace(execute_query=stale_read)
    report = await reconcile(ledger, tokens["admin"], "demo", driver, "profile", repair=True)
    assert report["skipped"] == report["drift"] == 1
    assert report["queued"] == 0 and not ledger.pending()


@pytest.mark.parametrize("reason", ["foreign", "duplicate", "future"])
async def test_unowned_or_ambiguous_graph_state_is_not_requeued(context, reason):
    ledger, _, tokens = context
    approve(context, propose(context))
    [(item, gen)] = ledger.pending()
    ledger.mark_projection(item.id, gen, None)
    row = dict(id=item.id, marked=True, owner="demo", generation=gen, edge=None)
    if reason == "foreign":
        row["owner"] = "other"
    if reason == "future":
        row["generation"] += 1
    rows = [row, row] if reason == "duplicate" else [row]
    driver = SimpleNamespace(execute_query=AsyncMock(return_value=(rows, None, None)))
    report = await reconcile(ledger, tokens["admin"], "demo", driver, "profile", repair=True)
    assert report["conflict"] == 1 and not ledger.pending()


@pytest.mark.integration
async def test_audit_historical_edge_and_marker(engine, monkeypatch):
    uri = os.getenv("GM_TEST_NEO4J_URI")
    if not uri:
        pytest.skip("requires Neo4j")
    from governed_memory import reconcile as module

    monkeypatch.setattr(module, "PAGE", 1)
    group = str(uuid4())
    clock = Clock()
    ledger = Ledger(engine, clock)
    admin = bootstrap(engine, "operator", group)
    agent = issue_credential(engine, admin, "worker", group, "agent")
    graph = GraphProjection(uri, "neo4j", os.environ["GM_TEST_NEO4J_PASSWORD"])
    driver = graph.graph.driver.client

    async def audit(repair=False):
        return await reconcile(ledger, admin, group, driver, graph.embedding_profile, repair=repair)

    try:
        await graph.initialize()
        for value in ("SQLite", "PostgreSQL"):
            candidate = ledger.propose(
                agent,
                group,
                subject="db",
                predicate="engine",
                value=value,
                valid_from="2030-01-01T00:00:00Z",
            )
            clock.advance()
            head = ledger.preview(admin, group, candidate["id"])["head_revision"]
            ledger.decide(
                admin, group, candidate["id"], "approve", 0, reason="migration", expected_head=head
            )
        batch = ledger.pending()
        old = next(item for item, _ in batch if item.system_until)
        assert (await project_pending(ledger, graph))["projected"] == 2
        assert (await audit())["ok"] == 2
        await driver.execute_query(
            "MATCH ()-[e:RELATES_TO {uuid:$id}]->() REMOVE e.expired_at", id=old.id
        )
        report = await audit()
        assert report["properties"] == 1 and not ledger.pending()
        settings = Settings("", admin, uri, "neo4j", os.environ["GM_TEST_NEO4J_PASSWORD"])
        args = parser().parse_args(["reconcile", "--project", group])
        assert await graph_operation(settings, ledger, args) == 1
        assert not ledger.pending()
        assert (await audit(True))["queued"] == 1
        assert (await audit(True))["pending"] == 1
        assert (await project_pending(ledger, graph))["projected"] == 1
        assert (await audit())["ok"] == 2
        await driver.execute_query("MATCH (m:GMProjection {uuid:$id}) DELETE m", id=old.id)
        assert (await audit(True))["marker"] == 1
        await project_pending(ledger, graph)
        assert (await audit(True))["ok"] == 2
        assert await graph_operation(settings, ledger, args) == 0
        ledger.withdraw_source(admin, group, old.source_id)
        await project_pending(ledger, graph)
        await driver.execute_query("MATCH (m:GMProjection {uuid:$id}) DELETE m", id=old.id)
        args.repair = True
        assert await graph_operation(settings, ledger, args) == 0
        [(deleted, _)] = ledger.pending()
        assert deleted.id == old.id and deleted.withdrawn
        await project_pending(ledger, graph)
        assert (await audit())["ok"] == 2
    finally:
        await driver.execute_query(
            "MATCH (n:Entity|GMProjection {group_id:$g}) DETACH DELETE n", g=group
        )
        await graph.close()
