"""Inspect throughput and delivery amplification without running the services."""

import json
from pathlib import Path
from statistics import median


def report(path):
    samples = {}
    for line in path.read_text(encoding="utf8").splitlines():
        row = json.loads(line)
        assert row["ok"] and not row["failed"]
        assert sum(row["attempts"]) == 32 + row["extra"]
        if row["repeat"] >= 0:
            cell = samples.setdefault((row["workers"], row["phase"]), {})
            assert row["repeat"] not in cell
            cell[row["repeat"]] = row
    for workers in (1, 2, 4):
        for phase in ("insert", "delete"):
            cell = samples[workers, phase]
            assert set(cell) == set(range(5))
            print(
                path.stem,
                workers,
                phase,
                *(median(row[key] for row in cell.values()) for key in ("ms", "rate", "extra")),
                sum(row["extra"] for row in cell.values()),
            )


if __name__ == "__main__":
    print("trial workers phase median_ms median_jobs/s median_extra total_extra")
    for trial in ("base", "claim", "batch"):
        report(Path(__file__).parent / "results" / f"drain-{trial}.jsonl")
