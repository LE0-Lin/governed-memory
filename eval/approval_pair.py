"""Repeat adjacent baseline and revised corrections with alternating order."""

import argparse
import os
import subprocess
import sys
from pathlib import Path

from eval.approval_cost import schedule

CELL = """
import inspect, json, os, sys
from pathlib import Path
from eval.approval_cost import Ledger, isolated, measure
assert Path(inspect.getfile(Ledger)).resolve().is_relative_to(Path(sys.argv[1]))
repeat, shape, clients = sys.argv[2:]
with isolated(os.environ["GM_EVAL_DATABASE_URL"], int(clients)) as (engine, _, _):
    result = measure(engine, shape, int(clients))
print(json.dumps(dict(repeat=int(repeat), **result)))
"""


def run(old, new, out):
    out.mkdir()
    sources = [("before", old.resolve()), ("after", new.resolve())]
    for repeat, shape, clients in schedule():
        for label, src in sources:
            with (out / f"{label}.jsonl").open("a", encoding="utf-8") as stream:
                subprocess.run(
                    [sys.executable, "-c", CELL, str(src), str(repeat), shape, str(clients)],
                    check=True,
                    stdout=stream,
                    env={**os.environ, "PYTHONPATH": str(src)},
                )
        print(repeat, shape, clients, flush=True)
        sources.reverse()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("old", "new", "out"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    run(args.old, args.new, args.out)
