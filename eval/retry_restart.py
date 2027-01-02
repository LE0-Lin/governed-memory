"""Interrupt a disposable Neo4j instance while keeping the same driver."""

import asyncio
import json
import os
from time import perf_counter
from uuid import uuid4

from sqlalchemy import text

from eval.stream import Ledger, append, bootstrap, graph_client, isolated, project_pending
from governed_memory.graph_adapter import ProjectionPoller


async def restart(engine):
    group = str(uuid4())
    token = bootstrap(engine, "operator", group)
    ledger = Ledger(engine)
    graph = graph_client()
    old, new = str(uuid4()), str(uuid4())
    query = graph.graph.driver.execute_query
    try:
        await graph.initialize()
        with engine.begin() as conn:
            for source in (old, new):
                conn.execute(
                    text("""INSERT INTO sources
                (id,project,locator,content_hash,body,audience,created_at)
                VALUES (:s,:g,'directory',:s,'directory','[]',now())"""),
                    dict(s=source, g=group),
                )
        append(engine, group, old, 16)
        assert (await project_pending(ledger, graph, 16, group))["projected"] == 16

        async def edges():
            rows, _, _ = await query(
                "MATCH ()-[e:RELATES_TO {group_id:$g}]->() RETURN e.uuid AS id", g=group
            )
            return [row["id"] for row in rows]

        original = await edges()
        assert len(set(original)) == 16
        input("Stop only the disposable Neo4j server, then press Enter. ")
        ledger.withdraw_source(token, group, old)
        append(engine, group, new, 32)
        worker = ProjectionPoller(ledger, graph, group)
        failures = []
        for _ in range(3):
            result = await worker.poll()
            assert result["failed"] == 8 and worker.delay > 0
            failures.append(worker.delay)
            await asyncio.sleep(worker.delay)
        assert len(ledger.pending()) == 48
        with engine.connect() as conn:
            errors = (
                conn.exec_driver_sql(
                    "SELECT DISTINCT error FROM projection_jobs WHERE error IS NOT NULL"
                )
                .scalars()
                .all()
            )
        input("Start the same Neo4j server, then press Enter immediately. ")
        start = perf_counter()
        polls = []
        while ledger.pending():
            assert perf_counter() - start < 120
            result = await worker.poll()
            polls.append(
                dict(**result, delay=worker.delay, elapsed=round(perf_counter() - start, 4))
            )
            if worker.delay:
                await asyncio.sleep(worker.delay)
        markers, _, _ = await query(
            "MATCH (m:GMProjection {group_id:$g}) RETURN m.uuid AS id, m.generation AS gen", g=group
        )
        with engine.connect() as conn:
            expected = dict(
                conn.exec_driver_sql(
                    "SELECT id,generation FROM projection_jobs WHERE completed"
                ).all()
            )
        assert len(expected) == 48
        assert {r["id"]: r["gen"] for r in markers} == expected
        current = await edges()
        assert len(current) == 32 and set(current) == set(expected) - set(original)
        assert all(gen == int(key in original) for key, gen in expected.items())
        print(
            json.dumps(
                dict(
                    delays=failures,
                    errors=errors,
                    polls=polls,
                    edges=len(current),
                    markers=len(markers),
                )
            )
        )
    finally:
        try:
            await query("MATCH (n:Entity|GMProjection {group_id:$g}) DETACH DELETE n", g=group)
        finally:
            await graph.close()


if __name__ == "__main__":
    with isolated(os.environ["GM_EVAL_DATABASE_URL"], 4) as (engine, _, _):
        asyncio.run(restart(engine))
