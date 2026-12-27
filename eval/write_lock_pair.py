"""Alternate two source trees while keeping the benchmark driver fixed."""

import argparse
import os
import subprocess
import sys
from itertools import product
from pathlib import Path
from random import Random

from eval.write_locks import CASES

CELL = """
import json, sys
from pathlib import Path
from eval.write_locks import Ledger, isolated, measure
import inspect, os
assert Path(inspect.getfile(Ledger)).resolve().is_relative_to(Path(sys.argv[1]))
case, clients, repeat = sys.argv[2:]
with isolated(os.environ["GM_EVAL_DATABASE_URL"], int(clients)) as args:
    row = measure(*args, case, int(clients))
print(json.dumps(dict(repeat=int(repeat), **row)))
"""


def run(old, new, path):
    rng = Random(17)
    path.mkdir()
    sources = [("before", old.resolve()), ("after", new.resolve())]
    for repeat in range(3):
        cells = list(product(CASES, (1, 4, 8)))
        rng.shuffle(cells)
        for case, clients in cells:
            for label, source in sources:
                with (path / f"{label}.jsonl").open("a", encoding="utf-8", newline="\n") as out:
                    subprocess.run(
                        [sys.executable, "-c", CELL, str(source), case, str(clients), str(repeat)],
                        check=True,
                        stdout=out,
                        env={**os.environ, "PYTHONPATH": str(source)},
                    )
            print(repeat, case, clients, flush=True)
            sources.reverse()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("old", "new", "path"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    run(args.old, args.new, args.path)
