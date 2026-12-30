"""Replay DRAIN_PROTOCOL.md with real PostgreSQL and Neo4j workers."""

import asyncio
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import perf_counter
from uuid import uuid4

from eval.write_locks import isolated
from governed_memory.graph_adapter import GraphProjection, project_pending
from governed_memory.identity import bootstrap
from governed_memory.ledger import Ledger

SIZE = 32


def graph_client():
    return GraphProjection(
        os.environ["GM_TEST_NEO4J_URI"], "neo4j", os.environ["GM_TEST_NEO4J_PASSWORD"]
    )


async def worker(ledger, group, gate, size, limit):
    graph = graph_client()
    try:
        await graph.graph.driver.execute_query("RETURN 1")
        gate.wait(timeout=60)
        done = failed = 0
        while True:
            result = await project_pending(ledger, graph, limit=limit, project=group)
            done += result["projected"]
            failed += result["failed"]
            if not sum(result.values()) or done + failed > size * 4:
                return perf_counter(), done, failed
    finally:
        await graph.close()


def drain(ledger, group, workers, size=SIZE, limit=8):
    starts = []
    gate = Barrier(workers, action=lambda: starts.append(perf_counter()))
    with ThreadPoolExecutor(workers) as pool:
        results = list(
            pool.map(
                asyncio.run, [worker(ledger, group, gate, size, limit) for _ in range(workers)]
            )
        )
    elapsed = max(t for t, _, _ in results) - starts[0]
    attempts = [n + f for _, n, f in results]
    return dict(
        ms=round(elapsed * 1000, 3),
        rate=round(size / elapsed, 2),
        attempts=attempts,
        extra=sum(attempts) - size,
        failed=sum(f for _, _, f in results),
    )


async def trial(graph, workers, repeat, out):
    group = "drain-" + uuid4().hex
    driver = graph.graph.driver
    with isolated(os.environ["GM_EVAL_DATABASE_URL"], workers) as (engine, _, _):
        ledger = Ledger(engine)
        token = bootstrap(engine, "operator", group)
        ids = set()
        try:
            for i in range(SIZE):
                item = ledger.propose(
                    token,
                    group,
                    subject=f"svc-{i}",
                    predicate="owner",
                    value="infra",
                    body="directory",
                    valid_from="2025-01-01T00:00:00Z",
                )
                ledger.decide(
                    token, group, item["id"], "approve", 0, reason="directory", expected_head=0
                )
                ids.add(item["source_id"])
            assert len(ids) == 1
            versions = {v.id for v, _ in ledger.pending()}
            assert len(versions) == SIZE
            for generation, phase in enumerate(("insert", "delete")):
                if generation:
                    ledger.withdraw_source(token, group, ids.pop())
                result = drain(ledger, group, workers)
                edges, _, _ = await driver.execute_query(
                    "MATCH ()-[e:RELATES_TO {group_id:$group}]->() RETURN e.uuid AS id", group=group
                )
                markers, _, _ = await driver.execute_query(
                    "MATCH (m:GMProjection {group_id:$group}) "
                    "RETURN m.uuid AS id,m.generation AS gen",
                    group=group,
                )
                ok = (
                    not ledger.pending()
                    and sorted(r["id"] for r in edges) == ([] if generation else sorted(versions))
                    and {r["id"]: r["gen"] for r in markers} == dict.fromkeys(versions, generation)
                )
                row = dict(workers=workers, repeat=repeat, phase=phase, ok=ok, **result)
                print(json.dumps(row), file=out, flush=True)
                print(row, flush=True)
                assert ok
        finally:
            await driver.execute_query(
                "MATCH (n:Entity|GMProjection {group_id:$group}) DETACH DELETE n", group=group
            )


async def run(out):
    graph = graph_client()
    try:
        await graph.initialize()
        await trial(graph, 1, -1, out)
        for i in range(5):
            for j in range(3):
                await trial(graph, (1, 2, 4)[(i + j) % 3], i, out)
    finally:
        await graph.close()


if __name__ == "__main__":
    with open(sys.argv[1], "x", encoding="utf8", newline="\n") as stream:
        asyncio.run(run(stream))
