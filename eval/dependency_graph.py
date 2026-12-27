"""Reverse traversal vs full recomputation on a disposable PostgreSQL ledger."""

import argparse
import json
import os
from hashlib import md5
from math import ceil
from pathlib import Path
from statistics import median
from time import perf_counter

from sqlalchemy import event, text
from sqlalchemy.orm import Session

from eval.write_locks import isolated
from governed_memory.identity import bootstrap
from governed_memory.ledger import Ledger, stable_id

CASES = {
    "empty": ("v", 1),
    "wide16": ("v", 2),
    "wide256": ("v", 3),
    "chain16": ("v", 4),
    "diamond": ("v", 5),
    "source16": ("s", 2),
}
DESIGNS = {
    "primary": (),
    "parent": ("parent_version_id",),
    "both": ("parent_version_id", "source_id"),
    "cover": ("parent_version_id", "source_id"),
}
CTE = """WITH RECURSIVE lost(id) AS (
    SELECT candidate_id FROM memory_dependencies WHERE {column}=:key
    UNION
    SELECT d.candidate_id FROM lost
    JOIN fact_versions v ON v.candidate_id=lost.id
    JOIN memory_dependencies d ON d.parent_version_id=v.id
) SELECT id FROM lost"""


def key(kind, i):
    # Match PostgreSQL md5() to distribute synthetic identities across B-trees.
    return md5(f"{kind}{i}".encode(), usedforsecurity=False).hexdigest()


def fixture(engine, total):
    admin = bootstrap(engine, "operator", "dag")
    edges = [(6 + i, 2) for i in range(16)] + [(22 + i, 3) for i in range(256)]
    edges.extend((278 + i, 277 + i if i else 4) for i in range(16))
    edges.extend([(294, 5), (295, 5), (296, 294), (296, 295)])
    padding = total - len(edges)
    width = ceil(padding / 16)
    with engine.begin() as conn:
        sql = conn.exec_driver_sql
        sql(f"""CREATE TEMP TABLE nodes ON COMMIT DROP AS
            SELECT i,md5('c'||i) AS c,md5('s'||i) AS s,md5('v'||i) AS v,
                   md5('f'||i) AS f FROM generate_series(1,{296 + 2 * width}) i""")
        conn.execute(
            text("UPDATE nodes SET f=:fact WHERE i=:i"),
            [{"i": i, "fact": stable_id("dag", str(i), "owner")} for i in range(1, 6)],
        )
        sql("""INSERT INTO sources (id,project,locator,content_hash,body,audience,created_at)
            SELECT s,'dag',i::text,s,'record','[]','2025-01-01' FROM nodes""")
        sql("""INSERT INTO candidates (id,fact_id,project,source_id,proposer,subject,predicate,
            value,fragment,valid_from,proposed_at,state,revision,protected)
            SELECT c,f,'dag',s,'operator',i::text,'owner','team','item',
            '2025-01-01','2025-01-01','active',1,false FROM nodes""")
        sql("""INSERT INTO fact_versions
            (id,candidate_id,fact_id,project,source_id,text,valid_from,system_from)
            SELECT v,c,f,'dag',s,'owner','2025-01-01','2025-01-01' FROM nodes""")
        sql("INSERT INTO fact_heads (fact_id,revision) SELECT f,1 FROM nodes")
        sql("""INSERT INTO projection_jobs (id,attempts,generation,completed)
            SELECT v,1,0,true FROM nodes""")
        conn.execute(
            text("""INSERT INTO memory_dependencies
            (candidate_id,parent_version_id,source_id,parent_revision) VALUES (:c,:v,:s,1)"""),
            [
                dict(c=key("c", child), v=key("v", parent), s=key("s", parent))
                for child, parent in edges
            ],
        )
        sql(f"""INSERT INTO memory_dependencies
            (candidate_id,parent_version_id,source_id,parent_revision)
            SELECT md5('c'||(297+{width}+i/16)),md5('v'||(297+mod(i,{width}))),
                   md5('s'||(297+mod(i,{width}))),1 FROM generate_series(0,{padding - 1}) i""")
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        for table in ("memory_dependencies", "fact_versions", "candidates", "sources"):
            conn.exec_driver_sql("VACUUM ANALYZE " + table)
    return admin


def recompute(conn, total):
    # Each bit means that the assertion lacks at least one mandatory input
    # under that loss. Evaluate every edge in parent-before-child order.
    losses = {key(*pair): 1 << i for i, pair in enumerate(CASES.values())}
    invalid = {}
    count = 0
    query = text("""SELECT d.candidate_id, v.candidate_id, d.parent_version_id,d.source_id
        FROM memory_dependencies d JOIN candidates c ON c.id=d.candidate_id
        JOIN fact_versions v ON v.id=d.parent_version_id ORDER BY c.subject::int""")
    for child, parent, snapshot, source in conn.execute(query.execution_options(yield_per=4096)):
        count += 1
        mask = invalid.get(parent, 0) | losses.get(snapshot, 0) | losses.get(source, 0)
        if mask:
            invalid[child] = invalid.get(child, 0) | mask
    assert count == total
    return {
        name: {child for child, bits in invalid.items() if bits & (1 << i)}
        for i, name in enumerate(CASES)
    }


class Probe(Ledger):
    def levels(self, session, kind, identifier):
        self.found = set()
        self._invalidate_dependents(
            session,
            [],
            None,
            None,
            closed_snapshots=[identifier] if kind == "v" else None,
            source_id=identifier if kind == "s" else None,
        )
        return self.found

    def _transition_dependents(self, session, affected):
        self.found = affected
        return []


def recursive(session, kind, identifier):
    column = "parent_version_id" if kind == "v" else "source_id"
    return set(session.scalars(text(CTE.format(column=column)), {"key": identifier}))


def indexes(conn, design):
    for col in DESIGNS["both"]:
        conn.exec_driver_sql(f"DROP INDEX IF EXISTS bench_{col}")
    added = 0
    start = perf_counter()
    for col in DESIGNS[design]:
        suffix = " INCLUDE(candidate_id)" if design == "cover" else ""
        conn.exec_driver_sql(f"CREATE INDEX bench_{col} ON memory_dependencies ({col})" + suffix)
        added += conn.scalar(text(f"SELECT pg_relation_size('bench_{col}')"))
    return added, round(perf_counter() - start, 4)


def insert_cost(conn):
    conn.exec_driver_sql(
        "CREATE TEMP TABLE writes (LIKE memory_dependencies INCLUDING INDEXES) ON COMMIT DROP"
    )
    conn.exec_driver_sql(
        "CREATE TEMP TABLE sample ON COMMIT DROP AS SELECT * FROM memory_dependencies LIMIT 8192"
    )
    costs = []
    for _ in range(3):
        conn.exec_driver_sql("TRUNCATE writes")
        start = perf_counter()
        conn.exec_driver_sql("INSERT INTO writes SELECT * FROM sample")
        costs.append(round((perf_counter() - start) * 1000, 3))
    return costs


def plans(session, operation):
    conn = session.connection()
    queries = []

    def capture(connection, cursor, statement, params, *args):
        queries.append((statement, params))

    event.listen(conn, "before_cursor_execute", capture)
    try:
        operation()
    finally:
        event.remove(conn, "before_cursor_execute", capture)
    return [
        conn.exec_driver_sql(
            "EXPLAIN (ANALYZE,BUFFERS,TIMING OFF,FORMAT JSON) " + sql, params
        ).scalar_one()[0]
        for sql, params in queries
    ]


def compare(engine, total, out):
    with engine.connect() as conn:
        start = perf_counter()
        expected = recompute(conn, total)
        print(
            total,
            "oracle",
            round(perf_counter() - start, 3),
            {k: len(v) for k, v in expected.items()},
            flush=True,
        )
    probe = Probe(engine)
    methods = {"levels": probe.levels, "cte": recursive}
    for design in DESIGNS:
        with engine.begin() as conn:
            size, build = indexes(conn, design)
            costs = insert_cost(conn)
        print(total, design, size, build, flush=True)
        for case, pair in CASES.items():
            durations = {m: [] for m in methods}
            with Session(engine) as session:
                session.connection()
                for repeat in range(6):
                    for name in list(methods) if repeat % 2 else reversed(methods):
                        start = perf_counter()
                        actual = methods[name](session, pair[0], key(*pair))
                        elapsed = round((perf_counter() - start) * 1000, 3)
                        assert actual == expected[case], (case, name, len(actual))
                        if repeat:
                            durations[name].append(elapsed)
                for name, method in methods.items():
                    explain = plans(
                        session,
                        lambda method=method, pair=pair: method(session, pair[0], key(*pair)),
                    )
                    roots = [p["Plan"] for p in explain]
                    row = dict(
                        total=total,
                        design=design,
                        case=case,
                        method=name,
                        affected=len(expected[case]),
                        ms=durations[name],
                        calls=len(roots),
                        buffers=sum(
                            p["Shared Hit Blocks"] + p["Shared Read Blocks"] for p in roots
                        ),
                        temp=sum(p["Temp Written Blocks"] for p in roots),
                        index_bytes=size,
                        build_s=build,
                        insert_ms=costs,
                    )
                    if total == 1000000 and case in ("wide16", "source16", "chain16"):
                        row["plans"] = explain
                    print(json.dumps(row), file=out, flush=True)
            print(case, *[round(median(ts), 2) for ts in durations.values()], flush=True)


def run(path):
    with path.open("x", encoding="utf-8", newline="\n") as out:
        for total in (10000, 1000000):
            with isolated(os.environ["GM_EVAL_DATABASE_URL"], 1) as (engine, _, _):
                with engine.begin() as conn:
                    for col in DESIGNS["both"]:
                        conn.exec_driver_sql(f"DROP INDEX IF EXISTS ix_memory_dependencies_{col}")
                fixture(engine, total)
                compare(engine, total, out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    run(parser.parse_args().path)
