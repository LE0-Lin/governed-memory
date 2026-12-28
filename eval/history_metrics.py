"""Summarize stored prepared statement samples without a database."""

import json
from pathlib import Path
from statistics import median

from eval.history_plans import TRIALS


def scans(plan):
    rows = 0
    if plan["Node Type"] == "Seq Scan" and plan.get("Relation Name") == "memory_dependencies":
        rows = plan["Actual Loops"] * plan["Actual Rows"]
    return rows + sum(scans(child) for child in plan.get("Plans", []))


def summary(trial):
    groups = {}
    path = Path(__file__).parent / "results" / "history" / (trial + ".jsonl")
    for line in path.read_text(encoding="utf8").splitlines():
        row = json.loads(line)
        key = row["history"], row["roots"], row["hot"], row["mode"]
        values = groups.setdefault(key, {})
        assert len(row["ms"]) == 7 and row["method"] not in values
        plan = row["plan"]["Plan"]
        assert plan["Actual Rows"] == 272
        values[row["method"]] = median(row["ms"]), scans(plan)
    assert len(groups) == {"base": 30, "final": 15}.get(trial, 45)
    print(trial, "versions roots hot mode", *TRIALS[trial], "(median ms, sequential edge rows)")
    for key, values in groups.items():
        assert values.keys() == TRIALS[trial].keys()
        print(*key, *(values[method] for method in TRIALS[trial]))


if __name__ == "__main__":
    for trial in TRIALS:
        summary(trial)
