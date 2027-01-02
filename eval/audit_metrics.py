"""Read measured audit and restore trials without database access."""

import json
from collections import defaultdict
from pathlib import Path
from statistics import mean


def report():
    cases = defaultdict(list)
    for name in ("audit", "audit-restore"):
        path = Path(__file__).with_name("results") / (name + ".jsonl")
        for line in path.read_text().splitlines():
            r = json.loads(line)
            cases[r["case"], r["n"], r["mode"]].append(r)
    fields = ("enqueue", "drain", "total", "clean", "jobs", "transactions", "wal")
    print("case size policy", *fields)
    for case, n in (("sparse", 256), ("sparse", 2048), ("dense", 256), ("restore", 272)):
        for mode in ("full", "repair"):
            rows = cases[case, n, mode]
            assert len(rows) == (1 if case == "restore" else 2)
            print(case, n, mode, *[round(mean(r[k] for r in rows), 4) for k in fields])


if __name__ == "__main__":
    report()
