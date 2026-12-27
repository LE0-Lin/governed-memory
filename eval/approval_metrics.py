"""Summarize each frozen approval run without loading a database."""

import json
from collections import defaultdict
from math import ceil
from pathlib import Path
from statistics import mean, median


def summarize(path):
    groups = defaultdict(list)
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        assert len(row["rows"]) == 8
        groups[row["shape"], row["clients"]].append(row)
    assert len(groups) == 12
    for key, group in sorted(groups.items()):
        assert sorted(r["repeat"] for r in group) == [0, 1, 2]
        calls = [c for r in group for c in r["rows"]]
        p95 = sorted(c["total"] for c in calls)[ceil(len(calls) * 0.95) - 1]
        yield dict(
            shape=key[0],
            clients=key[1],
            tps=round(median(8 / r["seconds"] for r in group), 2),
            p95=round(p95, 1),
            **{
                k: round(median(c[k] for c in calls), 2)
                for k in ("wait", "hold", "cascade", "history", "other", "commit")
            },
            sql=median(sum(c["calls"].values()) for c in calls),
            cursor_ms=round(mean(sum(c["sql_ms"].values()) for c in calls), 2),
        )


if __name__ == "__main__":
    for path in sorted((Path(__file__).parent / "results" / "approval").rglob("*.jsonl")):
        print(path.name)
        for i, result in enumerate(summarize(path)):
            if not i:
                print(*result)
            print(*result.values())
