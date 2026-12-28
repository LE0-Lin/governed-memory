"""Report medians for each access path and check the stored lookup plans."""

import json
from pathlib import Path
from statistics import median


def indexes(node):
    if "Index Name" in node:
        yield node["Index Name"]
    for child in node.get("Plans", []):
        yield from indexes(child)


def report(path):
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for name in ("snap", "owned", "summary"):
        data = [r for r in rows if r["design"] == name]
        for kind, count in (("rollback", 11), ("insert", 5)):
            writes = [r for r in data if r["kind"] == kind]
            assert len(writes) == count
            print(name, kind, median(r["ms"] for r in writes), median(r["wal"] for r in writes))
        (size,) = [r["bytes"] for r in data if r["kind"] == "storage"]
        print(name, "MiB", round(size / 2**20, 2))
        for h in (1, 10, 100):
            (row,) = [r for r in data if r.get("history") == h]
            plan = row["plan"][0]["Plan"]
            assert len(row["ms"]) == 7 and plan["Actual Rows"] == 272
            print(name, h, median(row["ms"]), *indexes(plan))


if __name__ == "__main__":
    report(Path(__file__).parent / "results" / "reverse.jsonl")
