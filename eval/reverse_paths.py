"""Compare downstream indexes on identical logged edge streams."""

import json
import os
import sys
from statistics import median
from time import perf_counter

from sqlalchemy import text

from eval.dependency_graph import fixture
from eval.history_plans import BATCH, assign, histories, setup
from eval.write_locks import isolated

DESIGNS = ["snap", "owned", "summary"]
OWNED = """
CREATE FUNCTION bind_owner() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    SELECT candidate_id INTO NEW.parent_candidate_id FROM fact_versions
    WHERE id=NEW.parent_version_id;
    RETURN NEW;
END $$;
CREATE TRIGGER bind_owner BEFORE INSERT ON owned
FOR EACH ROW EXECUTE FUNCTION bind_owner()
"""
SUMMARY = """
CREATE TABLE pairs (parent_candidate_id varchar(36),candidate_id varchar(36),
    PRIMARY KEY(parent_candidate_id,candidate_id));
CREATE FUNCTION add_pairs() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO pairs SELECT v.candidate_id,e.candidate_id FROM inserted_edges e
    JOIN fact_versions v ON v.id=e.parent_version_id ON CONFLICT DO NOTHING;
    RETURN NULL;
END $$;
CREATE TRIGGER add_pairs AFTER INSERT ON summary
REFERENCING NEW TABLE AS inserted_edges FOR EACH STATEMENT EXECUTE FUNCTION add_pairs()
"""
COLUMNS = "candidate_id,parent_version_id,source_id,parent_revision"


def prepare(sql):
    sql("""CREATE TEMP TABLE stream AS SELECT row_number() OVER (ORDER BY candidate_id,
        parent_version_id) AS n, * FROM memory_dependencies""")
    sql("CREATE INDEX ON stream(n)")
    sql("ANALYZE stream")
    for name in DESIGNS:
        sql(f"""CREATE TABLE {name} (LIKE memory_dependencies INCLUDING INDEXES,
            FOREIGN KEY(candidate_id) REFERENCES candidates(id),
            FOREIGN KEY(parent_version_id) REFERENCES fact_versions(id),
            FOREIGN KEY(source_id) REFERENCES sources(id))""")
    sql("ALTER TABLE owned ADD parent_candidate_id varchar(36) NOT NULL")
    sql("CREATE INDEX owned_parent ON owned(parent_candidate_id)")
    sql(OWNED)
    sql(SUMMARY)


def write(sql, name, first, last, rollback):
    statement = f"""INSERT INTO {name} ({COLUMNS}) SELECT {COLUMNS} FROM stream
        WHERE n BETWEEN {first} AND {last} ORDER BY n"""
    lsn = sql("SELECT pg_current_wal_insert_lsn()").scalar_one()
    start = perf_counter()
    sql("BEGIN")
    sql(statement)
    sql("ROLLBACK" if rollback else "COMMIT")
    elapsed = round(1000 * (perf_counter() - start), 3)
    wal = sql(f"SELECT pg_wal_lsn_diff(pg_current_wal_insert_lsn(),'{lsn}')").scalar_one()
    return elapsed, int(wal)


def verify(sql):
    for name in DESIGNS:
        assert sql(f"SELECT count(*) FROM {name}").scalar_one() == 100000
        sql("VACUUM ANALYZE " + name)
    sql("VACUUM ANALYZE pairs")
    for name in ("owned", "pairs"):
        # For inline ownership compare every version, not just distinct pairs.
        suffix = ",parent_version_id" if name == "owned" else ""
        expected = f"""SELECT v.candidate_id,d.candidate_id{suffix} FROM memory_dependencies d
            JOIN fact_versions v ON v.id=d.parent_version_id"""
        actual = f"SELECT parent_candidate_id,candidate_id{suffix} FROM {name}"
        assert not sql(
            f"({actual} EXCEPT {expected}) UNION ALL ({expected} EXCEPT {actual})"
        ).first()


def load(sql, out):
    for i in range(16):
        for name in DESIGNS[i % 3 :] + DESIGNS[: i % 3]:
            small = i < 11
            start = 1 if small else (i - 11) * 20000 + 1
            ms, wal = write(sql, name, start, start if small else start + 19999, small)
            out(dict(design=name, kind="rollback" if small else "insert", ms=ms, wal=wal))
        if small:
            for table in DESIGNS + ["pairs"]:
                assert not sql(f"SELECT 1 FROM {table} LIMIT 1").first()
    verify(sql)
    for name in DESIGNS:
        size = sum(
            sql(f"SELECT pg_total_relation_size('{table}')").scalar_one()
            for table in ([name, "pairs"] if name == "summary" else [name])
        )
        out(dict(design=name, kind="storage", bytes=size))


def query(name):
    stmt = BATCH.replace("$1", "CAST(:ids AS varchar[])").replace("memory_dependencies", name)
    if name != "snap":
        table = "pairs" if name == "summary" else name
        stmt = (
            stmt[: stmt.index("SELECT d.candidate_id")]
            + f"""SELECT candidate_id FROM {table}
            WHERE parent_candidate_id=lost.id
        """
            + stmt[stmt.index(") child") :]
        )
    return stmt


def measure(conn, h, roots, lost, out):
    samples = {name: [] for name in DESIGNS}
    for i in range(8):
        for name in DESIGNS[i % 3 :] + DESIGNS[: i % 3]:
            statement = text(query(name))
            start = perf_counter()
            actual = set(conn.scalars(statement, {"ids": roots}))
            ms = round(1000 * (perf_counter() - start), 3)
            assert actual == lost
            if i:
                samples[name].append(ms)
    for name, values in samples.items():
        plan = conn.scalar(
            text("EXPLAIN (ANALYZE,BUFFERS,TIMING OFF,FORMAT JSON) " + query(name)), {"ids": roots}
        )
        out(dict(kind="read", history=h, design=name, ms=values, plan=plan))
        print(h, name, median(values), flush=True)


def legacy(engine):
    # Restore the pre-upgrade schema only inside this disposable fixture.
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TRIGGER IF EXISTS bind_dependency_owner ON memory_dependencies")
        conn.exec_driver_sql(
            "ALTER TABLE memory_dependencies DROP COLUMN IF EXISTS parent_candidate_id"
        )


def run(out):
    with isolated(os.environ["GM_EVAL_DATABASE_URL"], 1) as (engine, _, _):
        legacy(engine)
        fixture(engine, 100000)
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            sql = conn.exec_driver_sql
            setup(sql)
            for h in (1, 10, 100):
                histories(sql, h)
                roots, lost = assign(sql, 16, False)
                if h == 1:
                    prepare(sql)
                    load(sql, out)
                measure(conn, h, roots, lost, out)


if __name__ == "__main__":
    with open(sys.argv[1], "x", encoding="utf8", newline="\n") as stream:
        run(lambda row: print(json.dumps(row), file=stream, flush=True))
