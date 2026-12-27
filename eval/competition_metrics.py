"""Verify all paired observations before reporting quality and cost."""

import json
import math
from pathlib import Path
from statistics import mean


def hits(first, n):
    return sum(len(r["gold"]) == n and set(r["gold"]) <= set(r["ids"]) for r in first)


def cost(part):
    return (
        sorted(r["ms"] for r in part)[math.ceil(0.95 * len(part)) - 1],
        round(mean(r["cpu"] for r in part), 1),
    )


def replay_selection(arm, row):
    raw = row["raw"]
    if arm in ("v2", "first"):
        return raw if arm == "v2" else raw[:1]
    scores = dict(zip(raw, row["margins"], strict=True))
    valid = [key for key, value in scores.items() if value is not None and value > 0]
    if arm == "winner" and valid:
        return [max(valid, key=scores.__getitem__)]
    return valid


def summarize(root):
    baseline = None
    for arm in ("v2", "first", "span", "winner"):
        rows = [json.loads(line) for line in (root / f"{arm}.jsonl").read_text().splitlines()]
        assert rows[0]["arm"] == arm
        assert [(r["replay"], r["i"]) for r in rows] == [
            (j, i) for j in range(2) for i in range(112)
        ]
        if baseline is None:
            baseline = rows
        for row, base in zip(rows, baseline, strict=True):
            assert all(row[k] == base[k] for k in ("raw", "gold", "kind"))
            assert row["ids"] == rows[row["i"]]["ids"]
            assert row["ids"] == replay_selection(arm, row)
        first = rows[:112]

        yield dict(
            arm=arm,
            single=hits(first, 1),
            pair=hits(first, 2),
            empty={
                kind: sum(r["kind"] == kind and not r["ids"] for r in first)
                for kind in ("absent", "related", "removed")
            },
            wrong=sum(len(set(r["ids"]) - set(r["gold"])) for r in first),
            lost=sum(len((set(r["raw"]) & set(r["gold"])) - set(r["ids"])) for r in first),
            exact=sum(set(r["ids"]) == set(r["gold"]) for r in first),
            gold_items=sum(len(set(r["ids"]) & set(r["gold"])) for r in first),
            load=first[0]["load"],
            first=cost(first),
            repeat=cost(rows[112:]),
            peak=round(max(r["peak"] for r in rows) / 2**20),
        )


if __name__ == "__main__":
    for result in summarize(Path(__file__).parent / "results" / "competition"):
        print(result)
