"""Check paired evidence sets and the frozen short-fact acceptance criteria."""

import json
from collections import Counter
from pathlib import Path
from statistics import median


def compare(rows):
    gains, losses, opened, wrong = [], [], [], []
    subjects = set()
    for r in rows:
        gold = set(r["gold"])
        base, new = r["v2"]["ids"], r["candidate"]["ids"]
        assert not base or base == new, r["index"]
        if gold and gold <= set(new) and not gold <= set(base):
            gains.append(r["index"])
            subjects.add(r["project"])
        if gold and gold <= set(base) and not gold <= set(new):
            losses.append(r["index"])
        if not gold and new and not base:
            opened.append(r["index"])
        if set(new) - set(base) - gold:
            wrong.append(r["index"])
    return dict(
        gains=gains,
        gained_projects=len(subjects),
        losses=losses,
        reopened_negatives=opened,
        extra_wrong=wrong,
        passes_test=len(subjects) >= 2 and not (losses or opened or wrong),
    )


def summarize(rows, method):
    pos = [r for r in rows if r["gold"]]
    neg = [r for r in rows if not r["gold"]]
    return dict(
        hits=sum(set(r["gold"]) <= set(r[method]["ids"]) for r in pos),
        positives=len(pos),
        empty=sum(not r[method]["ids"] for r in neg),
        negatives=len(neg),
        empty_by_kind=dict(Counter(r["kind"] or "negative" for r in neg if not r[method]["ids"])),
        wrong=sum(len(set(r[method]["ids"]) - set(r["gold"])) for r in rows),
        scored=sum(r[method]["scores"] for r in rows),
        median_ms=round(median(r[method]["ms"] for r in rows), 2),
    )


def report(directory):
    results = {}
    for name, n in [("dev", 84), ("test", 112), ("heldout", 80), ("engineering", 20)]:
        rows = [json.loads(line) for line in (directory / f"{name}.jsonl").read_text().splitlines()]
        assert [r["index"] for r in rows] == list(range(n))
        metrics = {m: summarize(rows, m) for m in ("raw", "v2", "candidate")}
        diff = compare(rows)
        if name != "test":
            del diff["passes_test"]
        results[name] = {**metrics, "changes": diff}
    return results


if __name__ == "__main__":
    print(json.dumps(report(Path(__file__).parent / "results/gate-transfer"), indent=2))
