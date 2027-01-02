"""Compare graph retry policies under concurrent open-loop writes."""

import asyncio
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from functools import partial
from random import Random
from time import perf_counter

from eval.stream import graph_client, isolated, project_pending, sample


async def single(ledger, group, stop, start, fault, index, policy, events, trial):
    graph = graph_client()
    driver = graph.graph.driver
    transaction = driver.transaction
    rng = Random(100 * trial + index)

    @asynccontextmanager
    async def controlled():
        begin = perf_counter() - start
        async with transaction() as tx:
            yield tx
            end = perf_counter() - start
            if fault and 2 <= end < 5:
                events.append((index, round(begin, 6), round(end, 6)))
                raise ConnectionError("injected graph rollback")

    driver.transaction = controlled
    try:
        if policy == "watch":
            from governed_memory.graph_adapter import ProjectionPoller

            worker = ProjectionPoller(ledger, graph, group)
            while not stop.is_set():
                await worker.poll()
                await asyncio.sleep(worker.delay)
            return
        ceiling = 0
        while not stop.is_set():
            result = await project_pending(ledger, graph, 8, group)
            if not sum(result.values()):
                await asyncio.sleep(0.01)
            elif result["projected"]:
                ceiling = 0
            elif policy == "fixed":
                await asyncio.sleep(0.25)
            elif policy == "jitter":
                ceiling = min(0.5, ceiling * 2 or 0.125)
                await asyncio.sleep(rng.uniform(ceiling / 2, ceiling))
    finally:
        await graph.close()


async def consumers(ledger, group, stop, start, fault, *, workers, policy, events, trial):
    with ThreadPoolExecutor(workers) as pool:

        async def worker(i):
            try:
                await single(ledger, group, stop, start, fault, i, policy, events, trial)
            except BaseException:
                stop.set()
                raise

        await asyncio.gather(
            *(asyncio.wrap_future(pool.submit(asyncio.run, worker(i))) for i in range(workers))
        )


async def run(out, watch):
    graph = graph_client()
    policies = ("watch",) if watch else ("immediate", "fixed", "jitter")
    cases = [(n, p) for n in (1, 4) for p in policies]
    try:
        await graph.initialize()
        for trial, order in enumerate((cases, cases[::-1])):
            for workers, policy in order:
                events = []

                with isolated(os.environ["GM_EVAL_DATABASE_URL"], workers + 3) as (
                    engine,
                    observer,
                    _,
                ):
                    row = await sample(
                        graph,
                        engine,
                        observer,
                        80,
                        True,
                        consumer=partial(
                            consumers, workers=workers, policy=policy, events=events, trial=trial
                        ),
                    )
                print(
                    json.dumps(
                        dict(
                            **row,
                            workers=workers,
                            policy=policy,
                            trial=trial,
                            rollbacks=sorted(events, key=lambda x: x[2]),
                        )
                    ),
                    file=out,
                    flush=True,
                )
                print(trial, workers, policy, len(events), row["retries"], flush=True)
    finally:
        await graph.close()


if __name__ == "__main__":
    with open(sys.argv[1], "x", encoding="utf8", newline="\n") as out:
        asyncio.run(run(out, sys.argv[2:] == ["watch"]))
