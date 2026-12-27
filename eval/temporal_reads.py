"""Isolated PostgreSQL ledger benchmark. See TEMPORAL_READS.md."""

import argparse
import gc
import hashlib
import json
import os
import platform
import tracemalloc
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from time import perf_counter
from uuid import uuid4

import psycopg
import sqlalchemy
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import DBAPIError

from governed_memory import ledger
from governed_memory.db import initialize
from governed_memory.identity import bootstrap

BASE = datetime(2030, 1, 1, tzinfo=UTC)
NAMES = ("first", "middle", "last", "empty", "five")
INDEX = "ix_fact_versions_time"

# A revision replaces one whole daily interval. Groups of 16 records share a source.
LOAD = """
CREATE TEMP TABLE fixture AS
SELECT i, (i % 512) AS fact, i / 16 AS doc, (i / 512) % :days AS day, i / (512 * :days) AS rev
FROM generate_series(0, 4096 * :days - 1) i;

INSERT INTO sources (id, project, locator, content_hash, body, audience, created_at)
SELECT 's'||i, 'demo', 'session-'||i, repeat('a',64), repeat('x',32768), '[]',
       timestamptz '2029-01-01 00:00Z' FROM generate_series(0, 256 * :days - 1) i;

INSERT INTO candidates (id, fact_id, project, source_id, proposer, subject, predicate,
    value, fragment, valid_from, valid_until, proposed_at, state, revision, protected)
SELECT 'c'||i, 'f'||fact, 'demo', 's'||doc, 'operator', 'service-'||fact, 'runtime',
    'v'||rev, 'line:'||(i % 16 + 1), timestamptz '2030-01-01 00:00Z' + day * interval '24 hours',
    timestamptz '2030-01-02 00:00Z' + day * interval '24 hours', timestamptz '2029-01-02 00:00Z',
    CASE WHEN rev=7 THEN 'active' ELSE 'superseded' END,
    CASE WHEN rev=7 THEN 1 ELSE 2 END, false FROM fixture;

INSERT INTO fact_versions (id, candidate_id, fact_id, project, source_id, text,
    valid_from, valid_until, system_from, system_until)
SELECT 'v'||i, id, fact_id, project, source_id, subject||' | runtime: '||value,
    valid_from, valid_until, timestamptz '2030-01-01 00:00Z' + rev * interval '24 hours',
    CASE WHEN rev < 7 THEN timestamptz '2030-01-02 00:00Z' + rev * interval '24 hours' END
FROM fixture JOIN candidates ON id='c'||i;
"""


def probe(name, days):
    day, rev = {
        "first": (0, 0),
        "middle": (days // 2, 4),
        "last": (days - 1, 7),
        "empty": (days, 7),
        "five": (days // 2, 4),
    }[name]
    start = (rev * days + day) * 512
    expected = [f"v{i}" for i in range(start, start + (5 if name == "five" else 512))]
    kwargs = {"valid_at": BASE + timedelta(days=day), "known_at": BASE + timedelta(days=rev)}
    if name == "five":
        kwargs["memory_ids"] = expected
    return kwargs, set() if name == "empty" else set(expected)


def measure(db, token, result):
    days = result["days"]
    reader = ledger.Ledger(db)
    calls = result["calls"] = []
    digests = result["evidence_sha256"] = {}

    def read(name, record=False):
        kwargs, expected = probe(name, days)
        start = perf_counter()
        rows = reader.visible(token, "demo", **kwargs)
        elapsed = (perf_counter() - start) * 1000
        assert len(rows) == len(expected) and {r.id for r in rows} == expected
        payload = json.dumps([asdict(r) for r in sorted(rows, key=lambda r: r.id)], default=str)
        digest = hashlib.sha256(payload.encode()).hexdigest()
        assert digests.setdefault(name, digest) == digest
        if record:
            calls.append([name, round(elapsed, 3)])

    names = list(NAMES)
    for name in names:
        read(name)
    for _ in range(12):
        for name in names:
            read(name, True)
        names.append(names.pop(0))
    full = sorted(ms for name, ms in calls if name in ("first", "middle", "last"))
    result["ms"] = {
        "median": median(full),
        "p95": full[34],
        **{name: median(t for n, t in calls if n == name) for name in names},
    }
    kwargs, expected = probe("middle", days)
    gc.collect()
    tracemalloc.start()
    rows = reader.visible(token, "demo", **kwargs)
    result["python_peak_bytes"] = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert {r.id for r in rows} == expected

    queries = []

    def capture(conn, cursor, statement, parameters, *args):
        if "FROM fact_versions" in statement:
            if getattr(cursor, "name", None):
                statement = "DECLARE bench NO SCROLL CURSOR FOR " + statement
                result["cursor_plan"] = True
            queries.append((statement, parameters))

    event.listen(db, "before_cursor_execute", capture)
    read("middle")
    event.remove(db, "before_cursor_execute", capture)
    sql, params = queries[0]
    with db.connect() as conn:
        result["plan"] = (
            conn.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS) " + sql, params).scalars().all()
        )

    try:
        offset = 65536 if days == 32 else (4 * days + days // 2) * 512
        ids = [f"v{i}" for i in range(offset, offset + 65536)]
        rows = reader.visible(token, "demo", **kwargs, memory_ids=ids)
        assert len(rows) == len(expected) and {r.id for r in rows} == expected
        result["large_filter"] = len(rows)
    except DBAPIError as exc:
        result["large_filter"] = str(exc.orig).splitlines()[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--index", action="store_true")
    parser.add_argument("--days", type=int, choices=(32, 256), default=32)
    args = parser.parse_args()
    url = os.environ["GM_TEST_DATABASE_URL"]
    schema = "temporal_" + uuid4().hex
    admin = create_engine(url)
    db = create_engine(url, connect_args={"options": f"-c search_path={schema} -c timezone=UTC"})
    result = {
        "days": args.days,
        "started": datetime.now(UTC).isoformat(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "sqlalchemy": sqlalchemy.__version__,
        "psycopg": psycopg.__version__,
        "source": {
            p.name: hashlib.sha256(p.read_text(encoding="utf-8").encode()).hexdigest()
            for p in sorted(Path(ledger.__file__).parent.glob("*.py"))
            if p.stem in ("ledger", "evidence", "db", "dependencies", "identity")
        },
    }
    with args.output.open("x", encoding="utf-8") as out:
        with admin.begin() as conn:
            conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
        try:
            initialize(db)
            token = bootstrap(db, "operator", "demo")
            with db.begin() as conn:
                result["postgres"] = conn.scalar(text("SELECT version()"))
                conn.exec_driver_sql(f"DROP INDEX IF EXISTS {INDEX}")
                for statement in LOAD.split(";"):
                    if statement.strip():
                        conn.execute(text(statement), {"days": args.days})
            if args.index:
                start = perf_counter()
                initialize(db)
                result["upgrade_s"] = perf_counter() - start
                with db.connect() as conn:
                    result["index_bytes"] = conn.scalar(text(f"SELECT pg_relation_size('{INDEX}')"))
            with db.begin() as conn:
                conn.exec_driver_sql(
                    "ANALYZE fact_versions, candidates, sources, "
                    "memory_dependencies, source_supports"
                )
            measure(db, token, result)
            print(result["ms"], result["python_peak_bytes"], result["large_filter"])
        finally:
            json.dump(result, out, indent=2)
            out.write("\n")
            db.dispose()
            with admin.begin() as conn:
                conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")


if __name__ == "__main__":
    main()
