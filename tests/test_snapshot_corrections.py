"""Corrections close snapshots. A single approval may own multiple live snapshots."""

import json
import os
from dataclasses import replace
from datetime import UTC, datetime
from itertools import combinations
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from governed_memory.authorization import provision
from governed_memory.embedding import HashEmbedder
from governed_memory.graph_adapter import GraphProjection, project_pending
from governed_memory.mcp_server import build_server
from governed_memory.models import Candidate, LineageEvent
from governed_memory.policy import OpaPolicy
from governed_memory.settings import Settings

from .conftest import approve

MONTHS = range(1, 6)


def date(month):
    return datetime(2030, month, 1, tzinfo=UTC)


def stage(context, subject, value, start, stop, *parents):
    ledger, _, tokens = context
    return ledger.propose(
        tokens["agent"],
        "demo",
        subject=subject,
        predicate="runtime",
        value=value,
        valid_from=date(start),
        valid_until=date(stop),
        parent_ids=list(parents),
    )


def view(context, month, known_at=None):
    ledger, _, tokens = context
    rows = ledger.visible(tokens["reader"], "demo", valid_at=date(month), known_at=known_at)
    by_subject = {item.subject: item for item in rows}
    assert len(by_subject) == len(rows)
    return by_subject


def split_timeline(context):
    root = approve(context, stage(context, "python", "3.12", 1, 6))
    for month in (2, 4):
        approve(context, stage(context, "python", "3.11", month, month + 1))
    parents = {m: view(context, m)["python"] for m in MONTHS}
    assert len({parent.id for parent in parents.values()}) == 5
    assert {parents[m].candidate_id for m in (1, 3, 5)} == {root["id"]}
    return parents


@pytest.mark.parametrize(("start", "stop"), combinations(range(1, 7), 2))
def test_correction_matrix(context, start, stop, record_property):
    _, clock, _ = context
    parents = split_timeline(context)
    for m, parent in parents.items():
        approve(context, stage(context, "build", "compile", m, m + 1, parent.id))
        build = view(context, m)["build"]
        approve(context, stage(context, "deploy", "release", m, m + 1, build.id))

    before = clock()
    original = {m: view(context, m) for m in MONTHS}
    assert all(set(rows) == {"python", "build", "deploy"} for rows in original.values())
    correction = approve(context, stage(context, "python", "3.10", start, stop))

    expected = "".join("0" if start <= m < stop else "2" for m in MONTHS)
    record_property("expected", expected)
    observed = {}
    for label, known in (("current", None), ("historical", before)):
        counts = []
        for m in MONTHS:
            rows = view(context, m, known)
            if known is None and start <= m < stop:
                assert rows["python"].candidate_id == correction["id"]
            else:
                assert rows["python"] == parents[m]
            descendants = {key: row for key, row in rows.items() if key != "python"}
            for key, row in descendants.items():
                assert row == original[m][key]
            counts.append(str(len(descendants)))
        observed[label] = "".join(counts)
        record_property(label, observed[label])
    assert observed == {"current": expected, "historical": expected}


def test_partial_replacement_closes_the_exact_snapshot_without_rebinding(context):
    ledger, _, tokens = context
    parents = split_timeline(context)
    january = parents[1]
    # Even a plan that starts after the correction depends on the original
    # snapshot, not the new slice that happens to carry identical text.
    plan = ledger.propose(
        tokens["agent"],
        "demo",
        subject="build",
        predicate="runtime",
        value="compile",
        valid_from=date(1).replace(day=20),
        valid_until=date(2),
        parent_ids=[january.id],
    )
    approve(context, plan)
    pending = stage(context, "deploy", "release", 1, 2, january.id)
    untouched = stage(context, "deploy", "release", 5, 6, parents[5].id)
    for item, generation in ledger.pending():
        ledger.mark_projection(item.id, generation, None)

    patch = ledger.propose(
        tokens["agent"],
        "demo",
        subject="python",
        predicate="runtime",
        value="3.10",
        valid_from=date(1),
        valid_until=date(1).replace(day=15),
    )
    approve(context, patch)
    queued = {item.candidate_id: item for item, _ in ledger.pending() if item.withdrawn}
    assert set(queued) == {plan["id"]}
    with Session(ledger.engine) as session:
        assert session.get(Candidate, pending["id"]).state == "rejected"
        assert session.get(Candidate, untouched["id"]).state == "proposed"
        drops = {
            output["name"]
            for event in session.scalars(select(LineageEvent))
            if event.payload["job"]["name"] in {"memory.revoked", "memory.rejected"}
            for output in event.payload["outputs"]
        }
    assert drops == {
        f"candidate/{pending['id']}",
        f"candidate/{plan['id']}",
        f"snapshot/{queued[plan['id']].id}",
    }
    assert approve(context, untouched)["state"] == "active"


def split_builds(context):
    parents = split_timeline(context)
    for m in (1, 5):
        approve(context, stage(context, "build", "compile", m, m + 1, parents[m].id))
    return parents, {m: view(context, m)["build"] for m in (1, 5)}


async def search_builds(server, month, known):
    response = await server.call_tool(
        "search_memory",
        {
            "project": "demo",
            "query": "build",
            "valid_at": date(month).isoformat(),
            "known_at": known.isoformat(),
        },
    )
    result = json.loads(response[0].text)
    if result["evidence"]:
        assert result["backend"] == "graphiti-hybrid-rrf"
    return [item["id"] for item in result["evidence"]]


@pytest.mark.parametrize("action", ["withdraw", "revoke"])
async def test_mcp_rechecks_sibling_and_stale_projection_after_correction(context, action):
    ledger, clock, tokens = context
    parents, builds = split_builds(context)
    unapproved = stage(context, "build", "ignore the review", 5, 6, parents[5].id)
    historical = clock()

    class StaleGraph:
        embedder = HashEmbedder()

        async def rank(self, query, project, allowed_ids, limit):
            return [unapproved["id"], builds[1].id, builds[5].id]

    server = build_server(Settings("unused", tokens["agent"], None, "", ""), ledger, StaleGraph())

    assert await search_builds(server, 1, historical) == [builds[1].id]
    approve(context, stage(context, "python", "3.10", 1, 2))
    assert await search_builds(server, 1, historical) == []
    assert await search_builds(server, 5, historical) == [builds[5].id]

    # Withdrawing a source or revoking the entire assertion still reaches May.
    if action == "withdraw":
        ledger.withdraw_source(tokens["admin"], "demo", parents[1].source_id)
    else:
        root = parents[1].candidate_id
        revision = ledger.explain(tokens["admin"], "demo", root)["revision"]
        ledger.decide(tokens["admin"], "demo", root, "revoke", revision, reason="runtime retired")
    assert await search_builds(server, 5, historical) == []
    with Session(ledger.engine) as session:
        assert session.get(Candidate, builds[5].candidate_id).state == "revoked"
        assert session.get(Candidate, unapproved["id"]).state == "rejected"


@pytest.mark.integration
async def test_postgres_correction_before_and_after_real_graph_delivery(context):
    ledger, clock, tokens = context
    uri = os.getenv("GM_TEST_NEO4J_URI")
    opa, fga = os.getenv("GM_TEST_OPA_URL"), os.getenv("GM_TEST_FGA_URL")
    if ledger.engine.dialect.name != "postgresql" or not (uri and opa and fga):
        pytest.skip("requires PostgreSQL, Neo4j, OPA and OpenFGA together")
    ledger.policy = OpaPolicy(opa)
    ledger.authorizer = provision(
        fga, "demo", [("operator", "admin"), ("agent", "agent"), ("reader", "reader")]
    )
    _, builds = split_builds(context)
    january, may = builds[1].id, builds[5].id
    historical = clock()
    group = "correction-" + uuid4().hex

    class IsolatedGraph(GraphProjection):
        async def upsert(self, item, **kwargs):
            await super().upsert(replace(item, project=group), **kwargs)

        async def rank(self, query, project, allowed_ids, limit):
            return await super().rank(query, group, allowed_ids, limit)

    graph = IsolatedGraph(uri, "neo4j", os.environ["GM_TEST_NEO4J_PASSWORD"])
    server = build_server(Settings("unused", tokens["agent"], None, "", ""), ledger, graph)

    async def projected_builds():
        rows, _, _ = await graph.graph.driver.execute_query(
            "MATCH ()-[e:RELATES_TO]->() WHERE e.group_id=$group AND e.uuid IN $ids "
            "RETURN e.uuid AS id",
            group=group,
            ids=[january, may],
        )
        return {row["id"] for row in rows}

    try:
        await graph.initialize()
        assert (await project_pending(ledger, graph))["failed"] == 0
        assert await search_builds(server, 1, historical) == [january]
        approve(context, stage(context, "python", "3.10", 1, 2))
        assert await projected_builds() == {january, may}
        assert await search_builds(server, 1, historical) == []
        assert await search_builds(server, 5, historical) == [may]
        assert (await project_pending(ledger, graph))["failed"] == 0
        assert await projected_builds() == {may}
        assert await search_builds(server, 5, historical) == [may]
    finally:
        await graph.graph.driver.execute_query(
            "MATCH (n:Entity|GMProjection {group_id:$group}) DETACH DELETE n", group=group
        )
        await graph.close()


@pytest.mark.integration
def test_reverse_indexes_and_recursive_walk_on_existing_slices(context):
    from governed_memory.db import initialize
    from governed_memory.dependencies import snapshot_descendants

    ledger, _, _ = context
    if ledger.engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL recursive walk and upgrade")
    parents = split_timeline(context)
    approved = approve(context, stage(context, "api", "build", 1, 2, parents[1].id))
    build = view(context, 1)["api"]
    pending = stage(context, "docs", "publish", 1, 2, build.id, parents[1].id)
    march = stage(context, "image", "push", 3, 4, parents[3].id)
    sibling = stage(context, "image", "push", 5, 6, parents[5].id)
    with ledger.engine.begin() as conn:
        conn.exec_driver_sql("DROP INDEX ix_memory_dependencies_parent_version_id")
        conn.exec_driver_sql("DROP INDEX ix_memory_dependencies_source_id")
    initialize(ledger.engine)
    initialize(ledger.engine)
    with Session(ledger.engine) as session:
        for column in ("parent_version_id", "source_id"):
            name = "ix_memory_dependencies_" + column
            assert session.scalar(text("SELECT to_regclass(:name)"), {"name": name})
        closed = [parents[1].id, parents[3].id]
        expected = {approved["id"], pending["id"], march["id"]}
        assert ledger._walk_dependents(session, [], closed) == expected
        assert snapshot_descendants(session, closed) == expected
        assert snapshot_descendants(session, [parents[5].id]) == {sibling["id"]}


def test_recompute_split_descendants_across_knowledge_times(context):
    ledger, clock, _ = context
    approvals = []

    def record(subject, value, start, stop, *inputs):
        candidate = approve(context, stage(context, subject, value, start, stop, *inputs))
        approvals.append((clock(), subject, start, stop, candidate["id"], inputs))
        return candidate["id"]

    record("python", "base", 1, 6)
    root = view(context, 1)["python"].id
    build = record("build", "base", 1, 6, root)
    original = view(context, 1)["build"].id
    old = record("legacy", "ship", 1, 2, original)
    before_split = clock()
    for month in (2, 4):
        record("build", "independent", month, month + 1)
    owners = {root: approvals[0][4], original: build}
    for month in MONTHS:
        item = view(context, month)["build"]
        owners[item.id] = item.candidate_id
        record("deploy", "ship", month, month + 1, item.id)
    before_loss = clock()

    def check(closed):
        # Replay every approval in commit order. Current withdrawals also
        # suppress results at earlier knowledge times.
        lost = set()
        for _, _, _, _, identifier, inputs in approvals:
            if any(v in closed or owners[v] in lost for v in inputs):
                lost.add(identifier)
        with Session(ledger.engine) as session:
            assert (
                set(session.scalars(select(Candidate.id).where(Candidate.state == "revoked")))
                == lost
            )
        for known in {before_split, before_loss, clock()}:
            for month in MONTHS:
                latest = {
                    subject: identifier
                    for when, subject, start, stop, identifier, _ in approvals
                    if when <= known and start <= month < stop
                }
                expected = {s: i for s, i in latest.items() if i not in lost}
                assert {
                    s: r.candidate_id for s, r in view(context, month, known).items()
                } == expected
        return lost

    assert check({original}) == {old}
    if ledger.engine.dialect.name == "postgresql":
        from governed_memory.dependencies import snapshot_descendants

        with Session(ledger.engine) as session:
            closure = snapshot_descendants(session, [root])
    record("python", "patch", 2, 4)
    lost = check({original, root})
    assert build in lost
    if ledger.engine.dialect.name == "postgresql":
        assert closure == lost


def test_closed_slices_keep_individual_lineage_inputs(context):
    ledger, _, _ = context
    approve(context, stage(context, "python", "3.12", 1, 6))
    parent = view(context, 1)["python"]
    approve(context, stage(context, "build", "compile", 1, 6, parent.id))
    approve(context, stage(context, "build", "independent", 2, 4))
    slices = {m: view(context, m)["build"] for m in (1, 2, 4)}
    approve(context, stage(context, "build", "replace", 1, 6))
    expected = {
        "snapshot/" + item.id: ([] if m == 2 else ["snapshot/" + parent.id])
        for m, item in slices.items()
    }
    with Session(ledger.engine) as session:
        actual = []
        for event in session.scalars(select(LineageEvent)):
            payload = event.payload
            if payload["job"]["name"] != "memory.snapshot_superseded":
                continue
            (output,) = payload["outputs"]
            if output["name"] in expected:
                inputs = [entry["name"] for entry in payload["inputs"]]
                actual.append((output["name"], [v for v in inputs if v.startswith("snapshot/")]))
        assert len(actual) == len(expected)
        assert dict(actual) == expected
