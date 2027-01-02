"""Open-loop projection traffic. See STREAM_PROTOCOL.md."""

import asyncio
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from threading import Event
from time import perf_counter, sleep
from uuid import uuid4

from sqlalchemy import text

from eval.drain import graph_client
from eval.write_locks import isolated
from governed_memory.graph_adapter import project_pending
from governed_memory.identity import bootstrap
from governed_memory.ledger import Ledger

CLOCK = "SELECT extract(epoch FROM clock_timestamp())::float8"
CLAIM_SIZE = 8
FLOW = [(12, False), (28, False), (48, False), (80, False), (28, True), (80, True)]


def append(engine, group, source, count):
    with engine.begin() as conn:
        conn.execute(
            text("""INSERT INTO candidates
            (id,fact_id,project,source_id,proposer,subject,predicate,value,fragment,
             valid_from,proposed_at,state,revision,protected)
            SELECT u,u,:g,:s,'operator',u,'owner','team','item',
                '2025-01-01',now(),'active',1,false FROM
            (SELECT gen_random_uuid()::text u FROM generate_series(1,:n)) t"""),
            dict(g=group, s=source, n=count),
        )
        conn.exec_driver_sql("""INSERT INTO fact_versions
            (id,candidate_id,fact_id,project,source_id,text,valid_from,system_from)
            SELECT id,id,fact_id,project,source_id,subject||' owner team',valid_from,now()
            FROM candidates WHERE proposed_at=now()""")
        conn.exec_driver_sql("""INSERT INTO fact_heads SELECT fact_id,1 FROM fact_versions
            WHERE system_from=now()""")
        conn.exec_driver_sql("""INSERT INTO projection_jobs(id,attempts,generation,completed)
            SELECT id,0,0,false FROM fact_versions WHERE system_from=now()""")


def produce(engine, group, token, sources, rate, fault, start, seconds):
    events = [(i * 4 / rate, False) for i in range(rate * seconds // 4)]
    if fault:
        events.append((3, True))
    for offset, withdraw in sorted(events):
        sleep(max(0, start + offset - perf_counter()))
        if withdraw:
            Ledger(engine).withdraw_source(token, group, sources[0])
        else:
            append(engine, group, sources[1], 4)


async def consume(ledger, group, stop, start, fault):
    graph = graph_client()
    driver = graph.graph.driver
    transaction = driver.transaction

    @asynccontextmanager
    async def controlled():
        async with transaction() as tx:
            yield tx
            if fault and 2 <= perf_counter() - start < 5:
                raise ConnectionError("injected graph rollback")

    driver.transaction = controlled
    try:
        while not stop.is_set():
            result = await project_pending(ledger, graph, CLAIM_SIZE, group)
            if not sum(result.values()):
                await asyncio.sleep(0.01)
    finally:
        await graph.close()


async def sample(
    graph,
    engine,
    observer,
    rate,
    fault,
    writer=produce,
    seconds=10,
    passive=False,
    consumer=consume,
):
    group = "stream-" + uuid4().hex
    token = bootstrap(engine, "operator", group)
    ledger = Ledger(engine)
    sources = [str(uuid4()), str(uuid4())]
    with engine.begin() as conn:
        for src in sources:
            conn.execute(
                text("""INSERT INTO sources
                (id,project,locator,content_hash,body,audience,created_at)
                VALUES (:s,:g,'directory',:s,'directory','[]',now())"""),
                dict(s=src, g=group),
            )
    query = graph.graph.driver.execute_query

    async def edges():
        rows, _, _ = await query(
            "MATCH ()-[e:RELATES_TO {group_id:$g}]->() RETURN e.uuid AS id", g=group
        )
        assert len(rows) == len({r["id"] for r in rows})
        return {r["id"] for r in rows}

    try:
        append(engine, group, sources[0], 16)
        await project_pending(ledger, graph, 16, group)
        original = await edges()
        assert len(original) == 16

        def clock():
            return observer.exec_driver_sql(CLOCK).scalar_one()

        epoch = clock() + 0.5
        start = perf_counter() + 0.5
        stop = Event()
        seen = {}
        polls = []
        with ThreadPoolExecutor(2) as pool:
            producer = pool.submit(
                writer, engine, group, token, sources, rate, fault, start, seconds
            )
            worker = pool.submit(asyncio.run, consumer(ledger, group, stop, start, fault))
            try:
                if passive:
                    while not producer.done() or ledger.pending(limit=1):
                        if worker.done():
                            worker.result()
                        assert perf_counter() - start < 120
                        await asyncio.sleep(0.1)
                while True:
                    current = await edges()
                    now = clock() - epoch
                    polls.append(round(now, 5))
                    for key in current - original:
                        seen.setdefault(key, now)
                    if fault:
                        for key in original - current:
                            seen.setdefault(key, now)
                    if worker.done():
                        worker.result()
                    if producer.done():
                        producer.result()
                        if (
                            now >= seconds
                            and len(seen) == rate * seconds + 16 * int(fault)
                            and not ledger.pending()
                        ):
                            break
                    assert now < 120
                    await asyncio.sleep(0.04)
            finally:
                stop.set()
        worker.result()
        with engine.connect() as conn:
            sql = conn.exec_driver_sql
            inserts = {
                key: t - epoch
                for key, t in sql("""SELECT id,
                extract(epoch FROM pg_xact_commit_timestamp(xmin))::float8 FROM fact_versions""")
                if key not in original
            }
            if passive:
                acknowledgements = dict(
                    sql("""SELECT id,
                    extract(epoch FROM pg_xact_commit_timestamp(xmin))::float8
                    FROM projection_jobs""").all()
                )
            removed = {}
            if fault:
                commit = sql("""SELECT extract(epoch FROM pg_xact_commit_timestamp(xmin))::float8
                    FROM source_events""").scalar_one()
                removed = dict.fromkeys(original, commit - epoch)
            jobs = sql("SELECT id,completed,attempts,generation FROM projection_jobs").all()
        assert len(inserts) == seconds * rate
        assert current == set(inserts) | (set() if fault else original)
        assert all(done and gen == int(key in removed) for key, done, _, gen in jobs)
        markers, _, _ = await query(
            "MATCH (m:GMProjection {group_id:$g}) RETURN m.uuid AS id,m.generation AS gen", g=group
        )
        assert {r["id"]: r["gen"] for r in markers} == {k: g for k, _, _, g in jobs}

        if passive:
            assert not fault
            return dict(
                rate=rate,
                ack=sorted(
                    (round(t, 5), round(acknowledgements[k] - epoch, 5)) for k, t in inserts.items()
                ),
            )

        def times(items):
            return sorted((round(t, 5), round(seen[k], 5)) for k, t in items.items())

        return dict(
            rate=rate,
            fault=fault,
            polls=polls,
            insert=times(inserts),
            delete=times(removed),
            retries=sum(n - 1 - int(k in removed) for k, _, n, _ in jobs),
            delete_retries=sum(n - 2 for k, _, n, _ in jobs if k in removed),
        )
    finally:
        await query("MATCH (n:Entity|GMProjection {group_id:$g}) DETACH DELETE n", g=group)


async def run(out, cases=FLOW, seconds=10, passive=False):
    graph = graph_client()
    try:
        await graph.initialize()
        for repeat, flow in enumerate((cases, cases[::-1]) if seconds == 10 else (cases,)):
            for rate, fault in flow:
                with isolated(os.environ["GM_EVAL_DATABASE_URL"], 4) as (engine, observer, _):
                    row = await sample(
                        graph, engine, observer, rate, fault, seconds=seconds, passive=passive
                    )
                    print(json.dumps(dict(repeat=repeat, **row)), file=out, flush=True)
                    if passive:
                        print(rate, max(t for _, t in row["ack"]), flush=True)
                        continue
                    print(
                        repeat,
                        rate,
                        fault,
                        row["polls"][-1],
                        row["retries"],
                        row["delete_retries"],
                        flush=True,
                    )
    finally:
        await graph.close()


if __name__ == "__main__":
    with open(sys.argv[1], "x", encoding="utf8", newline="\n") as out:
        if sys.argv[2:] == ["soak"]:
            asyncio.run(run(out, [(36, False), (40, False)], seconds=60))
        elif sys.argv[2:] == ["floor"]:
            asyncio.run(run(out, [(24, False)], seconds=60))
        elif sys.argv[2:] == ["passive"]:
            asyncio.run(run(out, [(36, False), (40, False)], seconds=60, passive=True))
        elif sys.argv[2:] == ["lower"]:
            asyncio.run(run(out, [(28, False), (32, False)], seconds=60))
        elif sys.argv[2:] == ["refine"]:
            asyncio.run(run(out, [(36, False), (40, False)]))
        else:
            asyncio.run(run(out))
