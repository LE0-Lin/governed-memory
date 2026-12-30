import json

from sqlalchemy import String, any_, bindparam, create_engine, event, func, inspect, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.pool import StaticPool

from governed_memory.constraints import protect_history
from governed_memory.models import Base


def id_filter(session, column, ids):
    """Keep large snapshot and dependency sets within driver bind limits."""
    values = list(ids)
    if len(values) <= 1024:
        return column.in_(values)
    if session.get_bind().dialect.name == "postgresql":
        return column == any_(bindparam(None, values, type_=ARRAY(String)))
    return column.in_(select(func.json_each(json.dumps(values)).table_valued("value").c.value))


def create_db(url: str):
    options = {}
    if url.startswith("sqlite"):
        options["connect_args"] = {"check_same_thread": False}
        if ":memory:" in url:
            options["poolclass"] = StaticPool
    engine = create_engine(url, **options)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def sqlite_foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

    return engine


TRANSITIONS = """
    (OLD.state = 'proposed' AND NEW.state IN ('active', 'rejected')) OR
    (OLD.state = 'active' AND NEW.state IN ('superseded', 'revoked')) OR
    (OLD.state = 'superseded' AND NEW.state = 'revoked')
"""

AUDIT_TABLES = (
    "governance_events",
    "source_events",
    "source_supports",
    "memory_dependencies",
    "entity_resolutions",
    "lineage_events",
)


def require_current_schema(engine):
    if not {
        "source_supports",
        "memory_dependencies",
        "entity_resolutions",
        "lineage_events",
        "lineage_deliveries",
    }.issubset(inspect(engine).get_table_names()) or (
        engine.dialect.name == "postgresql"
        and (
            not _has_dependency_owner(engine)
            or not {"claim_id", "lease_until", "ready_at"}.issubset(
                column["name"] for column in inspect(engine).get_columns("projection_jobs")
            )
        )
    ):
        raise RuntimeError(
            "initialize an empty ledger with init, or run operator upgrade for existing data"
        )


def _has_dependency_owner(bind):
    return any(
        column["name"] == "parent_candidate_id"
        for column in inspect(bind).get_columns("memory_dependencies")
    )


def _index_dependency_owners(conn):
    sql = conn.exec_driver_sql
    if not _has_dependency_owner(conn):
        # ALTER holds the exclusive lock until initialize restores the audit
        # trigger and commits. A failed backfill rolls back the DDL as well.
        sql("ALTER TABLE memory_dependencies ADD COLUMN parent_candidate_id varchar(36)")
        sql("DROP TRIGGER IF EXISTS immutable_audit ON memory_dependencies")
        sql("""UPDATE memory_dependencies d SET parent_candidate_id = v.candidate_id
            FROM fact_versions v WHERE v.id = d.parent_version_id""")
        sql("ALTER TABLE memory_dependencies ALTER COLUMN parent_candidate_id SET NOT NULL")
    sql("""CREATE INDEX IF NOT EXISTS ix_memory_dependencies_parent_candidate_id
        ON memory_dependencies (parent_candidate_id)""")
    # Fact version ownership is immutable. Derive it even for older writers.
    sql("""CREATE OR REPLACE FUNCTION bind_dependency_owner() RETURNS trigger AS $$
        BEGIN
            SELECT candidate_id INTO NEW.parent_candidate_id FROM fact_versions
            WHERE id = NEW.parent_version_id;
            RETURN NEW;
        END $$ LANGUAGE plpgsql""")
    sql("DROP TRIGGER IF EXISTS bind_dependency_owner ON memory_dependencies")
    sql("""CREATE TRIGGER bind_dependency_owner BEFORE INSERT ON memory_dependencies
        FOR EACH ROW EXECUTE FUNCTION bind_dependency_owner()""")


def initialize(engine):
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        protect_history(conn, engine.dialect.name)
        if engine.dialect.name == "sqlite":
            conn.execute(
                text(f"""
                CREATE TRIGGER IF NOT EXISTS legal_candidate_transition
                BEFORE UPDATE OF state ON candidates
                WHEN NEW.state <> OLD.state AND NOT ({TRANSITIONS})
                BEGIN SELECT RAISE(ABORT, 'illegal lifecycle transition'); END
            """)
            )
            for table in AUDIT_TABLES:
                for operation in ("UPDATE", "DELETE"):
                    conn.execute(
                        text(f"""
                        CREATE TRIGGER IF NOT EXISTS immutable_{table}_{operation}
                        BEFORE {operation} ON {table}
                        BEGIN SELECT RAISE(ABORT, 'append-only audit log'); END
                    """)
                    )
        elif engine.dialect.name == "postgresql":
            _index_dependency_owners(conn)
            conn.exec_driver_sql("""ALTER TABLE projection_jobs
                ADD COLUMN IF NOT EXISTS claim_id uuid,
                ADD COLUMN IF NOT EXISTS lease_until timestamptz,
                ADD COLUMN IF NOT EXISTS ready_at timestamptz NOT NULL
                    DEFAULT statement_timestamp()""")
            # The dependency primary key starts with the child. Corrections
            # and source withdrawals enter the graph from the other side.
            conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_memory_dependencies_parent_version_id "
                "ON memory_dependencies (parent_version_id)"
            )
            conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_memory_dependencies_source_id "
                "ON memory_dependencies (source_id)"
            )
            conn.execute(
                text("""
                CREATE INDEX IF NOT EXISTS ix_fact_versions_time ON fact_versions
                USING gist (tstzrange(valid_from, valid_until),
                            tstzrange(system_from, system_until))
            """)
            )
            conn.execute(
                text(f"""
                CREATE OR REPLACE FUNCTION check_candidate_transition() RETURNS trigger AS $$
                BEGIN
                    IF NEW.state <> OLD.state AND NOT ({TRANSITIONS}) THEN
                        RAISE EXCEPTION 'illegal lifecycle transition';
                    END IF;
                    RETURN NEW;
                END; $$ LANGUAGE plpgsql
            """)
            )
            conn.execute(text("DROP TRIGGER IF EXISTS legal_candidate_transition ON candidates"))
            conn.execute(
                text("""
                CREATE TRIGGER legal_candidate_transition BEFORE UPDATE ON candidates
                FOR EACH ROW EXECUTE FUNCTION check_candidate_transition()
            """)
            )
            conn.execute(
                text("""
                CREATE OR REPLACE FUNCTION immutable_audit() RETURNS trigger AS $$
                BEGIN RAISE EXCEPTION 'append-only audit log'; END; $$ LANGUAGE plpgsql
            """)
            )
            for table in AUDIT_TABLES:
                conn.execute(text(f"DROP TRIGGER IF EXISTS immutable_audit ON {table}"))
                conn.execute(
                    text(f"""
                    CREATE TRIGGER immutable_audit BEFORE UPDATE OR DELETE ON {table}
                    FOR EACH ROW EXECUTE FUNCTION immutable_audit()
                """)
                )
