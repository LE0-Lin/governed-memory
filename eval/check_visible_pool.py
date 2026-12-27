"""Check paired MCP traces and print per-arm visible pool metrics."""

import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median


def load_run(directory):
    meta = json.loads((directory / "manifest.json").read_text())
    calls = (directory / "calls.jsonl").read_text().splitlines()
    return meta, [json.loads(line) for line in calls]


def summarize(rows):
    durations = sorted(r["ms"] for r in rows)
    passes = [[r for r in rows if r["replay"] == i] for i in range(2)]
    return dict(
        n=len(rows),
        first_ms=rows[0]["ms"],
        pass_medians_ms=[round(median(r["ms"] for r in p), 2) for p in passes],
        median_ms=round(median(durations), 2),
        p95_ms=durations[math.ceil(len(rows) * 0.95) - 1],
        max_ms=durations[-1],
        warm_mib=round(rows[0]["warm_rss"] / 2**20, 1),
        peak_mib=round(max(r["peak_rss"] for r in rows) / 2**20, 1),
        hwm_mib=round(max(r["hwm_kib"] for r in rows) / 1024, 1),
        encoded=sum(r["encoded"] for r in rows),
        full_graph=sum(r["graph"] == [50] for r in rows),
        hits=[sum(bool(r["hit"]) for r in p) for p in passes],
        empty=[sum(r["hit"] is None and not r["ids"] for r in p) for p in passes],
    )


def outputs(rows):
    return [(r["ids"], r["reason"]) for r in rows]


def compare(root):
    fixture, _ = load_run(root / "before")
    gold = fixture["gold"]
    groups = defaultdict(list)
    builds = {}
    for name in ("before", "before-wide", "after", "capacity-before", "capacity-after", "outage"):
        if name == "before-wide" and not (root / name).exists():
            continue
        meta, calls = load_run(root / name)
        for key in ("project", "questions", "gold", "packages", "python"):
            assert meta[key] == fixture[key], (name, key)
        version = "before" if "before" in name else "after"
        assert meta["runtime"] == builds.setdefault(version, meta["runtime"])
        for row in calls:
            mode = row["mode"]
            i = row["question"]
            assert not row["forbidden"] and len(row["ids"]) <= 5
            assert row["hit"] == (gold[i] in row["ids"] if i < len(gold) else None)
            assert row["reads"][0][0] == row["size"]
            assert row["backend"].startswith(
                {
                    "local": "local-",
                    "graph": "graphiti-",
                    "outage": "ledger-fallback:graph-unavailable",
                }[mode]
            )
            groups[version, meta.get("capacity", 2048), row["size"], mode].append(row)

    expected = [(p, i) for p in range(2) for i in range(len(fixture["questions"]))]
    report = {}
    for key, rows in sorted(groups.items()):
        version, capacity, size, mode = key
        label = f"{version}/{capacity}/{size}/{mode}"
        if version == "before" and mode == "outage" and len(rows) < len(expected):
            report[label] = {"incomplete_ms": [r["ms"] for r in rows]}
            continue
        assert [(r["replay"], r["question"]) for r in rows] == expected, label
        metrics = summarize(rows)
        if mode != "local":
            local = groups[version, capacity, size, "local"]
            metrics["vs_local_changed_outputs"] = sum(
                a != b for a, b in zip(outputs(rows), outputs(local), strict=True)
            )
            if mode == "outage":
                assert not metrics["vs_local_changed_outputs"]
            metrics["vs_local_gained"] = [
                r["question"]
                for r, peer in zip(rows, local, strict=True)
                if r["hit"] and not peer["hit"]
            ]
            metrics["vs_local_lost"] = [
                r["question"]
                for r, peer in zip(rows, local, strict=True)
                if peer["hit"] and not r["hit"]
            ]
        if mode != "outage":
            assert outputs(rows) == outputs(groups["before", 2048, size, mode]), label
        report[label] = metrics
    for size in (256, 3072):
        for version in ("before", "after"):
            for capacity in [2048] if size == 256 else [2048, 4096]:
                for mode in ("local", "graph"):
                    assert (version, capacity, size, mode) in groups
        assert ("after", 2048, size, "outage") in groups
    return report


if __name__ == "__main__":
    print(json.dumps(compare(Path(sys.argv[1])), indent=2))
