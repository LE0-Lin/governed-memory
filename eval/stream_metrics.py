"""Recompute observed lags and backlog from raw commit and observation timestamps."""

import json
from math import ceil
from pathlib import Path


def percentiles(values):
    ordered = sorted(values)
    return [round(1000 * ordered[ceil(len(values) * p / 100) - 1]) for p in (50, 95, 99)]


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
    for variant in ("base", "fair"):
        print(variant)
        report(Path(__file__).parent / "results" / f"stream-{variant}.jsonl")
