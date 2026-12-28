"""Profile real approval commits on an isolated PostgreSQL server."""

import json
import os
import sys
from collections import Counter, defaultdict
from time import perf_counter

from sqlalchemy import event

from eval.dependency_graph import fixture
from eval.history_plans import assign, histories, setup
from eval.write_locks import isolated
from governed_memory.ledger import Ledger, instant

CASES = [(1, True), (10, True), (100, True), (100, False)]
TABLES = (
    "projection_jobs",
    "lineage_events",
    "lineage_deliveries",
    "governance_events",
    "fact_versions",
    "fact_heads",
    "candidates",
)


def stats(observer):
    rows = observer.exec_driver_sql("""
        SELECT queryid,lower(query),calls,rows,total_exec_time,wal_bytes
        FROM pg_stat_statements
        WHERE dbid=(SELECT oid FROM pg_database WHERE datname=current_database())
        AND toplevel AND query ~* '^(INSERT|UPDATE|DELETE|WITH|SELECT)'""")
    return {
        key: (query, Counter(calls=calls, rows=count, server_ms=ms, wal=int(wal)))
        for key, query, calls, count, ms, wal in rows
    }


def delta(before, after):
    groups = defaultdict(Counter)
    for key, (query, values) in after.items():
        diff = values - before.get(key, ("", Counter()))[1]
        if not diff["calls"] or "pg_stat_statements" in query:
            continue
        label = "reads"
        if query.startswith(("insert", "update", "delete")):
            target = query.split()[1 if query.startswith("update") else 2]
            label = target if target in TABLES else "other"
        groups[label].update(diff)
    for values in groups.values():
        values["server_ms"] = round(values["server_ms"], 3)
    return groups


class Profile(Ledger):
    def _queue_candidates(self, *args, **kwargs):
        start = perf_counter()
        super()._queue_candidates(*args, **kwargs)
        self.queue += perf_counter() - start

    def _invalidate_dependents(self, *args, **kwargs):
        start = perf_counter()
        result = super()._invalidate_dependents(*args, **kwargs)
        self.cascade = perf_counter() - start
        return result

    def measure(self, observer, token, candidate):
        self.queue = 0
        commit = self.engine.dialect.do_commit

        def finish(conn):
            self.committing = perf_counter()
            commit(conn)
            self.end = perf_counter()

        def locked(conn, cursor, stmt, *args):
            if "pg_advisory_xact_lock(" in stmt:
                self.locked = perf_counter()

        self.engine.dialect.do_commit = finish
        event.listen(self.engine, "after_cursor_execute", locked)
        before = stats(observer)
        lsn = observer.exec_driver_sql("SELECT pg_current_wal_insert_lsn()").scalar_one()
        try:
            start = perf_counter()
            self.decide(
                token, "dag", candidate["id"], "approve", 0, reason="correction", expected_head=1
            )
            elapsed = perf_counter() - start
        finally:
            event.remove(self.engine, "after_cursor_execute", locked)
            self.engine.dialect.do_commit = commit
        wal = observer.exec_driver_sql(
            f"SELECT pg_wal_lsn_diff(pg_current_wal_insert_lsn(),'{lsn}')"
        ).scalar_one()
        times = dict(
            total=elapsed,
            lock=self.end - self.locked,
            commit=self.end - self.committing,
            cascade=self.cascade,
            queue=self.queue,
        )
        return dict(
            ms={k: round(v * 1000, 3) for k, v in times.items()},
            wal=int(wal),
            statements=delta(before, stats(observer)),
        )


def run(engine, observer, h, complete):
    token = fixture(engine, 100000)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        sql = conn.exec_driver_sql
        setup(sql)
        for count in (1, 10, 100):
            histories(sql, count)
            if count == h:
                break
        roots, lost = assign(sql, 16, False)
        if complete:
            sql("""INSERT INTO projection_jobs (id,attempts,generation,completed)
                SELECT id,1,0,true FROM fact_versions ON CONFLICT DO NOTHING""")
        sql("VACUUM ANALYZE projection_jobs")
        existing = set(sql("SELECT id FROM projection_jobs").scalars())
        targets = set(roots) | {
            v for v, c in sql("SELECT id,candidate_id FROM fact_versions") if c in lost
        }
    ledger = Profile(engine, lambda: instant("2026-01-01T00:00:00Z"))
    candidate = ledger.propose(
        token,
        "dag",
        subject="3",
        predicate="owner",
        value="replacement",
        valid_from="2025-01-01T00:00:00Z",
        valid_until="2025-01-17T00:00:00Z",
    )
    result = ledger.measure(observer, token, candidate)
    with engine.connect() as conn:
        sql = conn.exec_driver_sql
        assert set(sql("SELECT id FROM candidates WHERE state='revoked'").scalars()) == lost
        events = list(
            sql("SELECT candidate_id FROM governance_events WHERE action='revoked'").scalars()
        )
        assert len(events) == len(lost) and set(events) == lost
        assert set(
            sql("SELECT id FROM fact_versions WHERE system_until='2026-01-01'").scalars()
        ) == set(roots)
        assert set(sql("SELECT id FROM lineage_events").scalars()) == set(
            sql("SELECT id FROM lineage_deliveries").scalars()
        )
        targets.add(sql("SELECT id FROM fact_versions WHERE system_from='2026-01-01'").scalar_one())
        jobs = {
            v: (g, done)
            for v, g, done in sql("SELECT id,generation,completed FROM projection_jobs")
        }
        assert jobs == {
            v: (int(v in existing and v in targets), v not in targets) for v in existing | targets
        }
    return dict(history=h, complete=complete, targets=len(targets), **result)


if __name__ == "__main__":
    with open(sys.argv[1], "x", encoding="utf8", newline="\n") as out:
        for i in range(5):
            for h, complete in CASES[i % 4 :] + CASES[: i % 4]:
                with isolated(os.environ["GM_EVAL_DATABASE_URL"], 1) as (engine, observer, _):
                    row = run(engine, observer, h, complete)
                    print(json.dumps(row), file=out, flush=True)
                    print(i, h, complete, row["ms"], flush=True)
