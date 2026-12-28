"""Summarize full transaction intervals and per-table server counters."""

import json
from pathlib import Path
from statistics import median


def report(path):
    groups = {}
    for line in path.read_text().splitlines():
        row = json.loads(line)
        key = row["history"], row["complete"]
        statements = row["statements"]
        assert statements["projection_jobs"]["rows"] == row["targets"] == 256 * key[0] + 33
        assert (
            statements["lineage_events"]["rows"] == statements["lineage_deliveries"]["rows"] == 291
        )
        assert statements["governance_events"]["rows"] == 274
        groups.setdefault(key, []).append(row)
    assert set(groups) == {(1, True), (10, True), (100, True), (100, False)}
    for key, rows in sorted(groups.items()):
        assert len(rows) == 5
        print(path.stem, *key, "WAL", median(r["wal"] for r in rows))
        print({k: median(r["ms"][k] for r in rows) for k in rows[0]["ms"]})
        for table in sorted(rows[0]["statements"]):
            print(
                table,
                *(
                    median(r["statements"][table].get(k, 0) for r in rows)
                    for k in ("calls", "rows", "server_ms", "wal")
                ),
            )


if __name__ == "__main__":
    for name in ("base", "indexed"):
        report(Path(__file__).parent / "results" / f"commit-{name}.jsonl")
