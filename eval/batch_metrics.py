"""Summarize the matched projection transaction and stream runs."""

import json
from pathlib import Path
from statistics import median

from eval.stream_metrics import percentiles


def read(name):
    path = Path(__file__).with_name("results") / f"batch-{name}.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def report():
    phases = read("phases")
    keys = "claim prepare begin queries commit ack total".split()
    print("width", *keys, "ms per 128, jobs/s")
    for width in (1, 2, 4, 8, 16, 32):
        rows = [r for r in phases if r["width"] == width]
        assert [r["trial"] for r in rows] == list(range(4))
        assert all(r["transactions"] * width == 128 for r in rows)
        print(
            width,
            *[round(1000 * median(r[k] for r in rows), 1) for k in keys],
            round(median(128 / r["total"] for r in rows), 1),
        )
    for name in ("old", "new", "high", "mid", "wide"):
        minute = read(name)[0]
        pairs = minute["ack"]
        assert len(pairs) == minute["rate"] * 60 and all(a <= b for a, b in pairs)
        print(
            name,
            minute["rate"],
            "ack ms",
            percentiles([b - a for a, b in pairs]),
            "backlog",
            [sum(a <= t < b for a, b in pairs) for t in range(10, 61, 10)],
            "commits",
            sum(a <= 60 for a, b in pairs),
            "receipts",
            sum(b <= 60 for a, b in pairs),
            "end",
            max(b for a, b in pairs),
        )
    for name in ("old", "new", "paced"):
        print(name)
        faults = [r for r in read(name) if r.get("fault")]
        assert len(faults) == 2
        for key, count in (("insert", 800), ("delete", 16)):
            assert all(len(r[key]) == count for r in faults)
            print(key, percentiles([b - a for r in faults for a, b in r[key]]))
        for r in faults:
            jobs = r["insert"] + r["delete"]
            print(
                "recovery",
                round(max(b for a, b in jobs if a <= 5) - 5, 3),
                "end",
                max(b for a, b in jobs),
                "failures",
                r["retries"],
                "withdrawals",
                r["delete_retries"],
            )


if __name__ == "__main__":
    report()
