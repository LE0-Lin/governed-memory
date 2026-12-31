"""Profile fixed-size SQL claims and graph transaction widths."""

import asyncio
import json
import os
import sys
from collections import Counter
from contextlib import asynccontextmanager
from time import perf_counter
from uuid import uuid4

from sqlalchemy import text

from eval.stream import Ledger, append, bootstrap, graph_client, isolated, project_pending


async def measure(graph, engine, width):
    group = str(uuid4())
    bootstrap(engine, "operator", group)
    ledger = Ledger(engine)
    with engine.begin() as conn:
        conn.execute(
            text("""INSERT INTO sources
        (id,project,locator,content_hash,body,audience,created_at)
        VALUES (:g,:g,'directory',:g,'directory','[]',now())"""),
            dict(g=group),
        )
    append(engine, group, group, 128)
    elapsed = Counter()
    driver = graph.graph.driver
    transaction = driver.transaction
    entities = graph._entities
    upsert = graph.upsert

    @asynccontextmanager
    async def timed():
        t = perf_counter()
        async with transaction() as tx:
            elapsed["begin"] += perf_counter() - t
            t = perf_counter()
            yield tx
            elapsed["queries"] += perf_counter() - t
            t = perf_counter()
        elapsed["commit"] += perf_counter() - t
        elapsed["transactions"] += 1

    async def prepare(item):
        t = perf_counter()
        result = await entities(item)
        elapsed["prepare"] += perf_counter() - t
        return result

    def instrument(fn, key):
        def call(*args):
            t = perf_counter()
            result = fn(*args)
            elapsed[key] += perf_counter() - t
            return result

        return call

    async def single(*args, **kwargs):
        await upsert(*args, **kwargs)

    ledger.claim_projections = instrument(ledger.claim_projections, "claim")
    ledger.finish_projections = instrument(ledger.finish_projections, "ack")
    driver.transaction = timed
    graph._entities = prepare
    if width == 1:
        graph.upsert = single
    graph._batch_size = width
    try:
        t = perf_counter()
        for _ in range(4):
            result = await project_pending(ledger, graph, 32, group)
            assert result == {"projected": 32, "failed": 0}, result
        elapsed["total"] = perf_counter() - t
        assert elapsed["transactions"] == 128 // width
        rows, _, _ = await driver.execute_query(
            "MATCH ()-[e:RELATES_TO {group_id:$g}]->() RETURN e.uuid AS id", g=group
        )
        with engine.connect() as conn:
            ids = set(
                conn.exec_driver_sql("SELECT id FROM projection_jobs WHERE completed").scalars()
            )
        assert len(rows) == len(ids) == 128 and {r["id"] for r in rows} == ids
        return dict(width=width, **elapsed)
    finally:
        graph.upsert = upsert
        driver.transaction = transaction
        graph._entities = entities
        await driver.execute_query(
            "MATCH (n:Entity|GMProjection {group_id:$g}) DETACH DELETE n", g=group
        )


async def run(out, widths):
    graph = graph_client()
    try:
        await graph.initialize()
        for trial, order in enumerate((widths, widths[::-1], widths, widths[::-1])):
            for width in order:
                with isolated(os.environ["GM_EVAL_DATABASE_URL"], 4) as (engine, _, _):
                    row = await measure(graph, engine, width)
                    print(json.dumps(dict(trial=trial, **row)), file=out, flush=True)
                    print(trial, width, round(128 / row["total"], 1), flush=True)
    finally:
        await graph.close()


if __name__ == "__main__":
    with open(sys.argv[1], "x", encoding="utf8", newline="\n") as out:
        asyncio.run(run(out, [1] if "baseline" in sys.argv else [1, 2, 4, 8, 16, 32]))
