"""Check committed corrections against the full forward recomputation."""

import argparse
import json
import os
from pathlib import Path
from time import perf_counter

from sqlalchemy import text

from eval.dependency_graph import CASES, fixture, key, recompute
from eval.write_locks import isolated
from governed_memory.ledger import Ledger, instant


def replay(engine, total):
    token = fixture(engine, total)
    with engine.connect() as conn:
        expected = recompute(conn, total)
    ledger = Ledger(engine, lambda: instant("2026-01-01T00:00:00Z"))
    revoked = set()
    changed = set()
    for case in ("empty", "wide256", "diamond", "chain16", "source16"):
        kind, i = CASES[case]
        if kind == "v":
            candidate = ledger.propose(
                token,
                "dag",
                subject=str(i),
                predicate="owner",
                value="replacement",
                valid_from="2025-01-01T00:00:00Z",
            )
            start = perf_counter()
            ledger.decide(
                token, "dag", candidate["id"], "approve", 0, reason="correction", expected_head=1
            )
        else:
            start = perf_counter()
            ledger.withdraw_source(token, "dag", key(kind, i))
        elapsed = round((perf_counter() - start) * 1000, 3)
        revoked.update(expected[case])
        changed.add(key("c", i))
        with engine.connect() as conn:

            def ids(statement):
                return set(conn.scalars(text(statement)))

            assert ids("SELECT id FROM candidates WHERE state='revoked'") == revoked
            assert (
                ids("SELECT candidate_id FROM governance_events WHERE action='revoked'") == revoked
            )
            assert (
                ids("""SELECT v.candidate_id FROM projection_jobs j
                JOIN fact_versions v ON v.id=j.id WHERE NOT j.completed AND j.generation=1""")
                == revoked | changed
            )
            assert (
                ids("""SELECT c.id FROM candidates c JOIN fact_heads h ON h.fact_id=c.fact_id
                WHERE h.revision=2 AND c.value='team'""")
                == revoked | changed
            )
            assert not ids("SELECT id FROM projection_jobs WHERE generation>1")
        yield dict(total=total, case=case, revoked=len(revoked), ms=elapsed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    with args.out.open("x", encoding="utf-8", newline="\n") as stream:
        for total in (10000, 1000000):
            with isolated(os.environ["GM_EVAL_DATABASE_URL"], 1) as (engine, _, _):
                for row in replay(engine, total):
                    print(json.dumps(row), file=stream, flush=True)
                    print(row, flush=True)
