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


def followup(directory):
    groups = {}
    for line in (directory / "snapshot.jsonl").read_text().splitlines():
        row = json.loads(line)
        methods = groups.setdefault((row["total"], row["case"]), {})
        assert len(row["ms"]) == 9 and row["method"] not in methods
        methods[row["method"]] = row
    print("edges case levels candidate snapshot (median ms)")
    for key, methods in groups.items():
        assert len({r["affected"] for r in methods.values()}) == 1
        print(*key, *(median(methods[m]["ms"]) for m in ("levels", "cte", "snapshot")))

    print("edges case revoked legacy current (single commit ms)")
    old, new = [
        [json.loads(line) for line in (directory / filename).read_text().splitlines()]
        for filename in ("legacy-commits.jsonl", "commits.jsonl")
    ]
    for before, after in zip(old, new, strict=True):
        legacy, current = before.pop("ms"), after.pop("ms")
        assert before == after
        print(after["total"], after["case"], after["revoked"], legacy, current)


if __name__ == "__main__":
    directory = Path(__file__).parent / "results" / "dag"
    summary(directory / "matrix.jsonl")
    followup(directory)
