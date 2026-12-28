"""Measure and validate the PostgreSQL upgrade on the history fixture."""

import json
import os
import sys
from time import perf_counter

from sqlalchemy import text
from sqlalchemy.orm import Session

from eval.dependency_graph import fixture
from eval.history_plans import BATCH, assign, histories, setup
from eval.reverse_paths import legacy
from eval.write_locks import isolated
from governed_memory.db import initialize, require_current_schema
from governed_memory.dependencies import snapshot_descendants


def state(engine):
    with engine.connect() as conn:
        return conn.exec_driver_sql("""SELECT pg_total_relation_size('memory_dependencies'),
            pg_current_wal_insert_lsn()""").one()


def check(engine, roots, lost):
    old = text(BATCH.replace("$1", "CAST(:ids AS varchar[])"))
    times = {"original": [], "indexed": []}
    with Session(engine) as session:
        for i in range(8):
            for name in list(times)[:: 1 if i % 2 else -1]:
                start = perf_counter()
                actual = (
                    set(session.scalars(old, {"ids": roots}))
                    if name == "original"
                    else snapshot_descendants(session, roots)
                )
                elapsed = round(1000 * (perf_counter() - start), 3)
                assert actual == lost
                if i:
                    times[name].append(elapsed)
    return times


def run():
    with isolated(os.environ["GM_EVAL_DATABASE_URL"], 1) as (engine, _, _):
        legacy(engine)
        fixture(engine, 100000)
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            sql = conn.exec_driver_sql
            setup(sql)
            for h in (1, 10, 100):
                histories(sql, h)
            roots, lost = assign(sql, 16, False)
        before, lsn = state(engine)
        start = perf_counter()
        initialize(engine)
        elapsed = round(1000 * (perf_counter() - start), 3)
        after, end = state(engine)
        require_current_schema(engine)
        with engine.begin() as conn:
            wal = int(
                conn.scalar(text("SELECT pg_wal_lsn_diff(:end,:start)"), {"end": end, "start": lsn})
            )
            assert (
                conn.exec_driver_sql("""SELECT count(*) FROM memory_dependencies d
                JOIN fact_versions v ON d.parent_version_id=v.id
                WHERE v.candidate_id=d.parent_candidate_id""").scalar_one()
                == 100000
            )
            conn.exec_driver_sql("ANALYZE memory_dependencies")
        times = check(engine, roots, lost)
        return dict(before_bytes=before, after_bytes=after, wal=wal, upgrade_ms=elapsed, ms=times)


if __name__ == "__main__":
    result = run()
    with open(sys.argv[1], "x", encoding="utf8") as stream:
        print(json.dumps(result), file=stream)
    print(result)
