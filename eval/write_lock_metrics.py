"""Summarize the frozen PostgreSQL write experiment without loading a database."""

import json
from collections import defaultdict
from math import ceil
from pathlib import Path
from statistics import mean, median


def summarize(path):
    runs = defaultdict(list)
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        assert len(row["ms"]) == 64 and row["waiting"]
        runs[row["case"], row["clients"]].append(row)
    assert len(runs) == 12
    for key, rows in sorted(runs.items()):
        assert sorted(r["repeat"] for r in rows) == [0, 1, 2]
        times = sorted(t for r in rows for t in r["ms"])
        yield (
            *key,
            round(median(64 / r["seconds"] for r in rows), 1),
            *(round(times[ceil(len(times) * p / 100) - 1], 1) for p in (50, 95, 99)),
            round(mean(v for r in rows for v in r["waiting"]), 2),
        )


if __name__ == "__main__":
    for path in sorted((Path(__file__).parent / "results" / "write-locks").rglob("*.jsonl")):
        print(path.name, "workload clients TPS p50_ms p95_ms p99_ms mean_waiters")
        for result in summarize(path):
            print(*result)
