"""Run HISTORY_PROTOCOL.md on a disposable PostgreSQL database."""

import json
import os
import sys
from statistics import median
from time import perf_counter

from eval.dependency_graph import fixture, key
from eval.write_locks import isolated

BASE = """WITH RECURSIVE lost(candidate_id, snapshot_id) AS (
    SELECT NULL::varchar, unnest(CAST($1 AS varchar[]))
    UNION
    SELECT d.candidate_id, v.id FROM lost
    JOIN memory_dependencies d ON d.parent_version_id = lost.snapshot_id
    LEFT JOIN fact_versions v ON v.candidate_id = d.candidate_id
)
SELECT DISTINCT candidate_id FROM lost WHERE candidate_id IS NOT NULL"""
PAIR = """WITH RECURSIVE lost(candidate_id, snapshot_id) AS (
    SELECT NULL::varchar, unnest(CAST($1 AS varchar[]))
    UNION
    SELECT d.candidate_id, v.id FROM lost
    CROSS JOIN LATERAL (
        SELECT candidate_id FROM memory_dependencies
        WHERE parent_version_id = lost.snapshot_id OFFSET 0
    ) d
    LEFT JOIN LATERAL (
        SELECT id FROM fact_versions WHERE candidate_id = d.candidate_id OFFSET 0
    ) v ON true
)
SELECT DISTINCT candidate_id FROM lost WHERE candidate_id IS NOT NULL"""
CHILD = """WITH RECURSIVE lost(id) AS (
    SELECT candidate_id FROM memory_dependencies WHERE parent_version_id = ANY($1)
    UNION
    SELECT d.candidate_id FROM lost
    CROSS JOIN LATERAL (
        SELECT id FROM fact_versions WHERE candidate_id = lost.id OFFSET 0
    ) v
    CROSS JOIN LATERAL (
        SELECT candidate_id FROM memory_dependencies WHERE parent_version_id = v.id OFFSET 0
    ) d
)
SELECT id FROM lost"""
BATCH = """WITH RECURSIVE lost(id) AS (
    SELECT NULL::varchar
    UNION
    SELECT child.candidate_id FROM lost
    CROSS JOIN LATERAL (
        SELECT candidate_id FROM memory_dependencies
        WHERE lost.id IS NULL AND parent_version_id = ANY($1)
        UNION ALL
        SELECT d.candidate_id FROM fact_versions v
        CROSS JOIN LATERAL (
            SELECT candidate_id FROM memory_dependencies
            WHERE parent_version_id = v.id OFFSET 0
        ) d
        WHERE v.candidate_id = lost.id
    ) child
)
SELECT id FROM lost WHERE id IS NOT NULL"""
TRIALS = {
    "base": {"original": BASE},
    "compare": {"original": BASE, "pair_walk": PAIR, "child_walk": CHILD},
    "anchor": {"pair_walk": PAIR, "batch_walk": BATCH},
    "final": {"original": BASE, "batch_walk": BATCH},
}


def setup(sql):
    sql("""UPDATE fact_versions SET system_until='2025-01-02' WHERE id=md5('v3')""")
    sql("""INSERT INTO fact_versions
        (id,candidate_id,fact_id,project,source_id,text,valid_from,valid_until,system_from)
        SELECT md5('slice'||i),candidate_id,fact_id,project,source_id,text,
        valid_from+i*interval '1 day',valid_from+(i+1)*interval '1 day',system_until
        FROM fact_versions CROSS JOIN generate_series(0,255) i WHERE id=md5('v3')""")
    sql("CREATE TEMP TABLE seed AS TABLE memory_dependencies")
    sql("""UPDATE seed SET parent_version_id=md5('v22'),source_id=md5('s22')
        WHERE candidate_id=md5('c278')""")


def histories(sql, h):
    first = 10 if h == 100 else 1
    sql(f"""INSERT INTO fact_versions
        (id,candidate_id,fact_id,project,source_id,text,valid_from,system_from,system_until)
        SELECT md5(id||'-'||j),candidate_id,fact_id,project,source_id,text,valid_from,
        system_from-j*interval '1 second',system_from-(j-1)*interval '1 second'
        FROM fact_versions JOIN generate_series(22,277) i ON candidate_id=md5('c'||i)
        CROSS JOIN generate_series({first},{h - 1}) j WHERE system_until IS NULL""")
    sql("VACUUM ANALYZE fact_versions")


def assign(sql, n, hot):
    expr = f"mod(i,{n})" if not hot else f"CASE WHEN i<230 THEN 0 ELSE 1+mod(i-230,{n - 1}) END"
    sql(f"""UPDATE seed SET parent_version_id=
        md5('slice'||r)
        FROM (SELECT i,{expr} r FROM generate_series(0,255) i) roots
        WHERE candidate_id=md5('c'||(22+i))""")
    sql("TRUNCATE memory_dependencies")
    sql("INSERT INTO memory_dependencies SELECT * FROM seed")
    sql("VACUUM ANALYZE memory_dependencies")
    roots = [key("slice", 0)] + [key("slice", i) for i in range(1, n)]
    lost = set()
    rows = sql("""SELECT d.candidate_id,v.candidate_id,v.id FROM memory_dependencies d
        JOIN fact_versions v ON v.id=d.parent_version_id JOIN candidates c ON c.id=d.candidate_id
        ORDER BY c.subject::int""")
    closed = set(roots)
    count = 0
    for child, parent, version in rows:
        count += 1
        if version in closed or parent in lost:
            lost.add(child)
    assert count == 100000 and len(lost) == 272, (count, len(lost))
    return roots, lost


def measure(methods, sql, out, h, n, hot, mode, roots, lost):
    sql("SET plan_cache_mode=" + ("auto" if mode == "auto" else "force_" + mode + "_plan"))
    names = list(methods)
    samples = {name: [] for name in names}
    for name, query in methods.items():
        sql(f"PREPARE {name}(varchar[]) AS " + query)
    # Only synthetic hexadecimal keys from key() enter EXECUTE.
    args = "(ARRAY[" + ",".join("'" + k + "'" for k in roots) + "])"
    for i in range(8):
        for name in names:
            start = perf_counter()
            result = set(sql("EXECUTE " + name + args).scalars())
            ms = round(1000 * (perf_counter() - start), 3)
            assert result == lost
            if i:
                samples[name].append(ms)
        names = names[1:] + names[:1]
    for name in names:
        plan = sql(
            "EXPLAIN (ANALYZE,BUFFERS,TIMING OFF,FORMAT JSON) EXECUTE " + name + args
        ).scalar_one()[0]
        print(
            json.dumps(
                dict(
                    history=h, roots=n, hot=hot, mode=mode, method=name, ms=samples[name], plan=plan
                )
            ),
            file=out,
            flush=True,
        )
        sql("DEALLOCATE " + name)
    print(h, n, hot, mode, *[median(v) for v in samples.values()], flush=True)


def run(out, trial):
    modes = {"base": ("custom", "generic"), "final": ("auto",)}.get(
        trial, ("custom", "generic", "auto")
    )
    with isolated(os.environ["GM_EVAL_DATABASE_URL"], 1) as (engine, _, _):
        fixture(engine, 100000)
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.connection.driver_connection.prepare_threshold = None
            sql = conn.exec_driver_sql
            setup(sql)
            for h in (1, 10, 100):
                histories(sql, h)
                for n, hot in [(1, False), (16, False), (16, True), (256, False), (256, True)]:
                    roots, lost = assign(sql, n, hot)
                    for mode in modes:
                        measure(TRIALS[trial], sql, out, h, n, hot, mode, roots, lost)


if __name__ == "__main__":
    trial, path = sys.argv[1:]
    with open(path, "x", encoding="utf8", newline="\n") as out:
        run(out, trial)
