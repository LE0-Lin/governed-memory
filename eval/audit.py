"""Run AUDIT_PROTOCOL.md on disposable services."""

import asyncio
import json
import os
import sys
from contextlib import ExitStack, asynccontextmanager
from time import perf_counter
from uuid import uuid4

from sqlalchemy import text

from eval.stream import Ledger, append, bootstrap, graph_client, isolated, project_pending
from governed_memory.ledger import stable_id
from governed_memory.reconcile import reconcile


class Fixture:
    def __init__(self, stack):
        self.engine, self.observer, _ = stack.enter_context(
            isolated(os.environ["GM_EVAL_DATABASE_URL"], 4)
        )
        self.group, self.old = str(uuid4()), str(uuid4())
        self.token = bootstrap(self.engine, "operator", self.group)
        self.ledger = Ledger(self.engine)
        with self.engine.begin() as c:
            for source in (self.group, self.old):
                c.execute(
                    text("""INSERT INTO sources
                    (id,project,locator,content_hash,body,audience,created_at)
                    VALUES (:s,:g,'directory',:s,'directory','[]',now())"""),
                    dict(s=source, g=self.group),
                )

    async def drain(self, g):
        jobs = 0
        while True:
            r = await project_pending(self.ledger, g, 100, self.group)
            assert not r["failed"]
            jobs += r["projected"]
            if not r["projected"]:
                return jobs

    async def verify(self, g, withdrawn=False):
        with self.engine.connect() as c:
            data = c.exec_driver_sql("""SELECT v.id,v.source_id,v.valid_from,v.system_from,
                j.generation,j.completed FROM fact_versions v
                JOIN projection_jobs j USING(id)""").all()
        assert all(row.completed for row in data)
        query = g.graph.driver.execute_query
        markers, _, _ = await query(
            "MATCH (m:GMProjection {group_id:$g}) RETURN m.uuid AS id,m.generation AS gen",
            g=self.group,
        )
        assert len(markers) == len(data)
        assert {r["id"]: r["gen"] for r in markers} == {r.id: r.generation for r in data}
        rows, _, _ = await query(
            """MATCH (s:Entity)-[e:RELATES_TO {group_id:$g}]->(t:Entity)
            RETURN e.uuid AS id,s.uuid AS a,t.uuid AS b,e.fact AS fact,e.source_id AS src,
            e.candidate_id AS candidate,e.support_source_ids AS refs,e.content_hash AS hash,
            e.embedding_profile AS profile,e.valid_at AS valid,e.invalid_at AS invalid,
            e.created_at AS created,e.expired_at AS expired,e.locator AS locator""",
            g=self.group,
        )
        expected = {r.id: r for r in data if not withdrawn or r.source_id != self.old}
        assert len(rows) == len(expected) and {r["id"] for r in rows} == set(expected)
        for row in rows:
            k = row["id"]
            v = expected[k]
            assert row["a"] == stable_id(self.group, "subject", k) and row["b"] == stable_id(
                k, "value"
            )
            assert row["fact"] == k + " owner team" and row["candidate"] == k
            assert row["src"] == row["hash"] == v.source_id and row["refs"] == [v.source_id]
            assert row["locator"] == "directory" and row["profile"] == g.embedding_profile
            assert row["valid"] == v.valid_from and row["created"] == v.system_from
            assert row["invalid"] is None and row["expired"] is None
        return sorted(expected)

    async def damage(self, g, ids, dense):
        query = g.graph.driver.execute_query
        if not dense:
            await query("MATCH ()-[e:RELATES_TO]->() WHERE e.uuid IN $ids DELETE e", ids=ids[:4])
            await query("MATCH (m:GMProjection) WHERE m.uuid IN $ids DELETE m", ids=ids[4:8])
        await query(
            """MATCH ()-[e:RELATES_TO]->() WHERE e.uuid IN $ids
            SET e.fact='wrong',e.source_id='wrong',e.support_source_ids=[],
            e.embedding_profile='wrong',e.valid_at=datetime(),e.expired_at=datetime()""",
            ids=ids if dense else ids[8:12],
        )

    async def measure(self, g, mode, case, n, trial, out):
        driver = g.graph.driver
        sql = self.observer.exec_driver_sql
        transaction = driver.transaction
        writes = 0

        @asynccontextmanager
        async def counted():
            nonlocal writes
            writes += 1
            async with transaction() as tx:
                yield tx

        async def audit(repair):
            return await reconcile(
                self.ledger,
                self.token,
                self.group,
                driver.client,
                g.embedding_profile,
                repair=repair,
            )

        driver.transaction = counted
        wal = sql("SELECT pg_current_wal_insert_lsn()::text").scalar_one()
        start = perf_counter()
        try:
            if mode == "full":
                self.ledger.requeue(self.token, self.group)
                report = None
            else:
                report = await audit(True)
            ready = perf_counter()
            jobs = await self.drain(g)
            end = perf_counter()
        finally:
            driver.transaction = transaction
        delta = sql("SELECT pg_wal_lsn_diff(pg_current_wal_insert_lsn(),%s)", (wal,)).scalar_one()
        expected = n if mode == "full" or case == "dense" else (32 if case == "restore" else 12)
        assert jobs == expected, (jobs, report)
        if report:
            assert report["queued"] == report["drift"] == expected
        await self.verify(g, case == "restore")
        t = perf_counter()
        clean = await audit(False)
        check = perf_counter() - t
        assert clean["ok"] == clean["scanned"] == n, clean
        row = dict(
            case=case,
            n=n,
            trial=trial,
            mode=mode,
            enqueue=ready - start,
            drain=end - ready,
            total=end - start,
            clean=check,
            jobs=jobs,
            transactions=writes,
            wal=int(delta),
            report=report,
        )
        print(json.dumps(row), file=out, flush=True)
        print(case, n, trial, mode, jobs, round(end - start, 3), flush=True)

    async def cleanup(self, g):
        await g.graph.driver.execute_query(
            "MATCH (n:Entity|GMProjection {group_id:$g}) DETACH DELETE n", g=self.group
        )


async def sweep(out):
    g = graph_client()
    try:
        await g.initialize()
        for n, case in ((256, "sparse"), (2048, "sparse"), (256, "dense")):
            for trial, modes in enumerate((("full", "repair"), ("repair", "full"))):
                for mode in modes:
                    with ExitStack() as stack:
                        f = Fixture(stack)
                        try:
                            append(f.engine, f.group, f.group, n)
                            assert await f.drain(g) == n
                            ids = await f.verify(g)
                            await f.damage(g, ids, case == "dense")
                            await f.measure(g, mode, case, n, trial, out)
                        finally:
                            await f.cleanup(g)
    finally:
        await g.close()


if __name__ == "__main__":
    with open(sys.argv[1], "x", encoding="utf8", newline="\n") as out:
        asyncio.run(sweep(out))
