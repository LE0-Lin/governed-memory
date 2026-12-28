"""Follow-up to the reverse index matrix. See DAG_FOLLOWUP.md."""

import argparse
import json
import os
from pathlib import Path
from statistics import median
from time import perf_counter

from sqlalchemy import text
from sqlalchemy.orm import Session

from eval.dependency_graph import CASES, fixture, indexes, key, levels, plans, recompute, recursive
from eval.history_plans import BASE
from eval.write_locks import isolated


def snapshot(session, kind, identifier):
    return set(session.scalars(text(BASE.replace("$1", ":ids")), {"ids": [identifier]}))


def run(path):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        for total in (10000, 1000000):
            with isolated(os.environ["GM_EVAL_DATABASE_URL"], 1) as (engine, _, _):
                with engine.begin() as conn:
                    for col in ("parent_version_id", "source_id"):
                        conn.exec_driver_sql(f"DROP INDEX IF EXISTS ix_memory_dependencies_{col}")
                fixture(engine, total)
                with engine.begin() as conn:
                    indexes(conn, "both")
                    expected = recompute(conn, total)
                methods = {"levels": levels, "cte": recursive, "snapshot": snapshot}
                for case, pair in CASES.items():
                    if pair[0] != "v":
                        continue
                    timings = {name: [] for name in methods}
                    names = list(methods)
                    args = ("v", key(*pair))
                    with Session(engine) as s:
                        for i in range(10):
                            for name in names:
                                start = perf_counter()
                                found = methods[name](s, *args)
                                ms = round((perf_counter() - start) * 1000, 3)
                                assert found == expected[case]
                                if i:
                                    timings[name].append(ms)
                            names = names[1:] + names[:1]
                        for name, method in methods.items():
                            row = dict(
                                total=total,
                                case=case,
                                method=name,
                                ms=timings[name],
                                affected=len(expected[case]),
                            )
                            if case == "wide256":
                                row["plans"] = plans(
                                    s, lambda method=method, args=args: method(s, *args)
                                )
                            print(json.dumps(row), file=stream, flush=True)
                    print(total, case, *[median(v) for v in timings.values()], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    run(parser.parse_args().output)
