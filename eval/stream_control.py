"""Measure waiting on both sides of admission. See STREAM_BACKPRESSURE.md."""

import asyncio
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter, sleep

from sqlalchemy import text

from eval.drain import graph_client
from eval.stream import append, sample
from eval.write_locks import isolated
from governed_memory.ledger import Ledger


def bounded(engine, group, token, sources, rate, fault, start, seconds):
    def withdrawal():
        sleep(max(0, start + 3 - perf_counter()))
        Ledger(engine).withdraw_source(token, group, sources[0])

    def pending():
        with engine.connect() as conn:
            return conn.scalar(
                text("""SELECT count(*) FROM projection_jobs j
                JOIN fact_versions v ON j.id=v.id WHERE NOT j.completed AND v.project=:p"""),
                {"p": group},
            )

    with ThreadPoolExecutor(1) as pool:
        if fault:
            request = pool.submit(withdrawal)
        for i in range(rate * seconds // 4):
            sleep(max(0, start + i * 4 / rate - perf_counter()))
            if pending() >= 32:
                while pending() > 16:
                    if perf_counter() - start > 110:
                        raise TimeoutError("drain stalled")
                    sleep(0.02)
            append(engine, group, sources[1], 4)
        if fault:
            request.result()


async def run(out):
    graph = graph_client()
    try:
        await graph.initialize()
        for i, fault in enumerate((False, True, True, False)):
            with isolated(os.environ["GM_EVAL_DATABASE_URL"], 4) as (engine, observer, _):
                row = await sample(graph, engine, observer, 80, fault, bounded)
                print(json.dumps(dict(repeat=i // 2, **row)), file=out, flush=True)
                print(i, fault, row["polls"][-1], flush=True)
    finally:
        await graph.close()


if __name__ == "__main__":
    with open(sys.argv[1], "x", encoding="utf8", newline="\n") as out:
        asyncio.run(run(out))
