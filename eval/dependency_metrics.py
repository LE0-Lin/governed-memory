"""Inspect stored traversal timings, index costs and plan evidence."""

import json
from pathlib import Path
from statistics import median


def summary(path):
    groups = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        key = (row["total"], row["design"], row["case"])
        methods = groups.setdefault(key, {})
        assert row["method"] not in methods and len(row["ms"]) == 5
        methods[row["method"]] = row
    for key, methods in groups.items():
        left, right = methods["levels"], methods["cte"]
        assert left["affected"] == right["affected"]
        if key[2] == "empty":
            print(
                *key[:2],
                "MiB",
                round(left["index_bytes"] / 2**20, 2),
                "build_s",
                left["build_s"],
                "insert_ms",
                median(left["insert_ms"]),
            )
        print(
            key[2],
            left["affected"],
            *(round(median(r["ms"]), 2) for r in (left, right)),
            left["buffers"],
            right["buffers"],
        )


if __name__ == "__main__":
    summary(Path(__file__).parent / "results" / "dag" / "matrix.jsonl")
