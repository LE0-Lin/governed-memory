"""One committed correction per query on independently seeded histories."""

import json
import os
import sys
from time import perf_counter
from unittest.mock import patch

from sqlalchemy import text

from eval.dependency_graph import fixture
from eval.history_plans import BATCH, assign, histories, setup
from eval.write_locks import isolated
from governed_memory import dependencies
from governed_memory.ledger import Ledger, instant


def commit(engine, statement):
    token = fixture(engine, 100000)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        sql = conn.exec_driver_sql
        setup(sql)
        for h in (1, 10, 100):
            histories(sql, h)
        roots, lost = assign(sql, 16, False)
        assert len(roots) == 16
    ledger = Ledger(engine, lambda: instant("2026-01-01T00:00:00Z"))
    candidate = ledger.propose(
        token,
        "dag",
        subject="3",
        predicate="owner",
        value="replacement",
        valid_from="2025-01-01T00:00:00Z",
        valid_until="2025-01-17T00:00:00Z",
    )
    with patch.object(dependencies, "_SNAPSHOT_WALK", statement):
        start = perf_counter()
        ledger.decide(
            token, "dag", candidate["id"], "approve", 0, reason="correction", expected_head=1
        )
        ms = round(1000 * (perf_counter() - start), 3)
    with engine.connect() as conn:
        sql = conn.exec_driver_sql
        assert set(sql("SELECT id FROM candidates WHERE state='revoked'").scalars()) == lost
        assert (
            set(sql("SELECT candidate_id FROM governance_events WHERE action='revoked'").scalars())
            == lost
        )
        closed = set(
            sql("""SELECT id FROM fact_versions WHERE candidate_id=md5('c3')
            AND system_until='2026-01-01'""").scalars()
        )
        assert closed == set(roots)
    return dict(ms=ms, closed=len(closed), revoked=len(lost))


if __name__ == "__main__":
    with open(sys.argv[1], "x", encoding="utf8") as out:
        for name, stmt in [
            ("original", text(BATCH.replace("$1", "CAST(:ids AS varchar[])"))),
            ("indexed", dependencies._SNAPSHOT_WALK),
        ]:
            with isolated(os.environ["GM_EVAL_DATABASE_URL"], 1) as (engine, _, _):
                result = commit(engine, stmt)
                print(json.dumps(dict(method=name, **result)), file=out, flush=True)
                print(name, result, flush=True)
