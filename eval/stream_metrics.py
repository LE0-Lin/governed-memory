"""Recompute observed lags and backlog from raw commit and observation timestamps."""

import json
from math import ceil
from pathlib import Path


def percentiles(values):
    ordered = sorted(values)
    return [round(1000 * ordered[ceil(len(values) * p / 100) - 1]) for p in (50, 95, 99)]


def admission(cases):
    waits, demand, peaks = [], [], []
    for row in cases:
        changes = []
        for i, (commit, visible) in enumerate(row["insert"]):
            scheduled = (i // 4) * 4 / row["rate"]
            waits.append(commit - scheduled)
            demand.append(visible - scheduled)
            changes.extend([(commit, 1), (visible, -1)])
        backlog = peak = 0
        for _, change in sorted(changes):
            backlog += change
            peak = max(peak, backlog)
        peaks.append(peak)
    print(" precommit(ms)", percentiles(waits), "demand(ms)", percentiles(demand), "peaks", peaks)


def report(path):
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for rate, fault in sorted({(row["rate"], row["fault"]) for row in rows}):
        cases = [r for r in rows if (r["rate"], r["fault"]) == (rate, fault)]
        inserts = [t for r in cases for t in r["insert"]]
        deletes = [t for r in cases for t in r["delete"]]
        assert all(b >= a for a, b in inserts + deletes)
        assert all(
            len(r["insert"]) == rate * 10 and len(r["delete"]) == 16 * int(fault) for r in cases
        )
        print(
            rate,
            "rollback" if fault else "healthy",
            "insert(ms)",
            percentiles([b - a for a, b in inserts]),
            "delete(ms)",
            percentiles([b - a for a, b in deletes]) if deletes else "-",
        )
        assert {row["repeat"] for row in cases} == {0, 1} and len(cases) == 2
        admission(cases)
        for r in cases:
            jobs = r["insert"] + r["delete"]
            unseen = sum(b > 10 for a, b in jobs)
            delivered = sum(a <= 10 for a, b in r["insert"])
            lag = max(b for a, b in jobs if a <= 5) - 5 if fault else None
            print(
                " run",
                r["repeat"],
                "on-time",
                delivered,
                "unseen",
                unseen,
                "end_s",
                round(max(b for _, b in jobs), 2),
                "recover_s",
                round(lag, 2) if fault else "-",
                "retries",
                r["retries"],
                "delete_retries",
                r["delete_retries"],
                "poll(ms)",
                percentiles([b - a for a, b in zip(r["polls"], r["polls"][1:], strict=False)]),
            )


if __name__ == "__main__":
    for variant in ("base", "fair", "refine", "control"):
        print(variant)
        report(Path(__file__).parent / "results" / f"stream-{variant}.jsonl")
    for mode in ("floor", "lower", "soak", "passive"):
        path = Path(__file__).parent / "results" / f"stream-{mode}.jsonl"
        for line in path.read_text().splitlines():
            sample = json.loads(line)
            jobs = sample["ack" if mode == "passive" else "insert"]
            assert len(jobs) == 60 * sample["rate"]
            print(
                mode,
                sample["rate"],
                "lag(ms)",
                percentiles([b - a for a, b in jobs]),
                "backlog",
                [sum(a <= t < b for a, b in jobs) for t in range(10, 61, 10)],
                "admitted",
                sum(a <= 60 for a, b in jobs),
                "end_s",
                max(b for a, b in jobs),
            )
            if "polls" in sample:
                polls = sample["polls"]
                gaps = list(zip(polls, polls[1:], strict=False))
                print(
                    "first/last 10s poll(ms)",
                    percentiles([b - a for a, b in gaps if 0 < a < 10]),
                    percentiles([b - a for a, b in gaps if 50 < a < 60]),
                )
