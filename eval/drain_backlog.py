"""Scale check: one run each at 1 and 4 workers, 100 jobs per poll.

Seed 256 assertions with 100 versions, existing generation-zero markers,
and one synthetic graph edge per version. Withdraw one source through
the ledger. Record drain time and commit to verified convergence separately.
"""

import asyncio
import json
import os
import sys
from time import perf_counter
from uuid import uuid4

from sqlalchemy import text

from eval.drain import drain, graph_client
from eval.write_locks import isolated
from governed_memory.identity import bootstrap
from governed_memory.ledger import Ledger


def seed(engine, group, source):
    with engine.begin() as conn:
        conn.execute(
            text("""INSERT INTO sources
            (id,project,locator,content_hash,body,audience,created_at)
            VALUES (:s,:g,'directory',:s,'directory','[]','2025-01-01')"""),
            {"s": source, "g": group},
        )
        conn.execute(
            text("""INSERT INTO candidates
            (id,fact_id,project,source_id,proposer,subject,predicate,value,fragment,
             valid_from,proposed_at,state,revision,protected)
            SELECT gen_random_uuid(),gen_random_uuid(),:g,:s,'operator',i::text,'owner',
                'team','item','2025-01-01','2025-01-01','active',1,false
            FROM generate_series(1,256) i"""),
            {"s": source, "g": group},
        )
        sql = conn.exec_driver_sql
        sql("INSERT INTO fact_heads (fact_id,revision) SELECT fact_id,1 FROM candidates")
        sql("""INSERT INTO fact_versions
            (id,candidate_id,fact_id,project,source_id,text,valid_from,system_from,system_until)
            SELECT gen_random_uuid(),id,fact_id,project,source_id,'owner',valid_from,
                proposed_at+i*interval '1 second',
                CASE WHEN i<99 THEN proposed_at+(i+1)*interval '1 second' END
            FROM candidates CROSS JOIN generate_series(0,99) i""")
        sql("""INSERT INTO projection_jobs(id,attempts,generation,completed)
            SELECT id,1,0,true FROM fact_versions""")
        return list(sql("SELECT id FROM fact_versions").scalars())


async def run(out):
    graph = graph_client()
    query = graph.graph.driver.execute_query
    try:
        await graph.initialize()
        for workers in (1, 4):
            group = "backlog-" + uuid4().hex
            source = str(uuid4())
            with isolated(os.environ["GM_EVAL_DATABASE_URL"], workers) as (engine, _, _):
                ledger = Ledger(engine)
                token = bootstrap(engine, "operator", group)
                ids = seed(engine, group, source)
                assert len(ids) == 25600
                try:
                    for start in range(0, len(ids), 1000):
                        await query(
                            """UNWIND $ids AS id
                            CREATE (:GMProjection {uuid:id,group_id:$g,generation:0})
                            CREATE (:Entity {uuid:id+'a',group_id:$g})
                            -[:RELATES_TO {uuid:id, group_id:$g}]->
                            (:Entity {uuid:id+'b',group_id:$g})""",
                            ids=ids[start : start + 1000],
                            g=group,
                        )
                    ledger.withdraw_source(token, group, source)
                    begin = perf_counter()
                    result = drain(ledger, group, workers, len(ids), 100)
                    rows, _, _ = await query(
                        """MATCH (m:GMProjection {group_id:$g})
                        WHERE m.generation=1 RETURN m.uuid AS id""",
                        g=group,
                    )
                    assert {r["id"] for r in rows} == set(ids)
                    rows, _, _ = await query(
                        """MATCH ()-[e:RELATES_TO {group_id:$g}]->()
                        RETURN count(e) AS edges""",
                        g=group,
                    )
                    assert rows[0]["edges"] == 0 and not ledger.pending()
                    result.update(
                        workers=workers, verified_ms=round((perf_counter() - begin) * 1000, 3)
                    )
                    print(json.dumps(result), file=out, flush=True)
                    print(result, flush=True)
                finally:
                    await query(
                        "MATCH (n:Entity|GMProjection {group_id:$g}) DETACH DELETE n", g=group
                    )
    finally:
        await graph.close()


if __name__ == "__main__":
    with open(sys.argv[1], "x", encoding="utf8", newline="\n") as stream:
        asyncio.run(run(stream))
