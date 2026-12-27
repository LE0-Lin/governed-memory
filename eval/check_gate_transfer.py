"""Check paired evidence sets and the frozen short-fact acceptance criteria."""

import json
from collections import Counter
from pathlib import Path
from statistics import median


def compare(rows, method="candidate"):
    gains, losses, opened, wrong = [], [], [], []
    subjects = set()
    for r in rows:
        gold = set(r["gold"])
        base, new = r["v2"]["ids"], r[method]["ids"]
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


def read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def report(directory, method="candidate"):
    results = {}
    sizes = {"dev": 84, "test": 112, "heldout": 80, "engineering": 20}
    prefix = ""
    if method == "keys":
        sizes["keys"] = 168
        prefix = "keys-"
    for name, n in sizes.items():
        rows = read(directory / f"{prefix}{name}.jsonl")
        assert [r["index"] for r in rows] == list(range(n))
        metrics = {m: summarize(rows, m) for m in ("raw", "v2", method)}
        diff = compare(rows, method)
        if name != ("test" if method == "candidate" else "keys"):
            del diff["passes_test"]
        if name == "keys":
            control = read(directory / "keys-baseline.jsonl")
            for a, b in zip(rows, control, strict=True):
                assert all(a[k] == b[k] for k in ("project", "index", "kind", "gold"))
                assert a["v2"]["ids"] == b["v2"]["ids"]
                assert a["keys"]["scores"] == a["v2"]["scores"]
            for i, label in enumerate(("named", "free")):
                sample = rows[i::7]
                assert len(sample) == 24 and all(r["gold"] for r in sample)
                for m in metrics:
                    metrics[m][label] = summarize(sample, m)["hits"]
        results[name] = {**metrics, "changes": diff}
    return results


if __name__ == "__main__":
    directory = Path(__file__).parent / "results/gate-transfer"
    for method, file in (("candidate", "summary.json"), ("keys", "keys-summary.json")):
        results = report(directory, method)
        assert results == json.loads((directory / file).read_text())
        for name, metrics in results.items():
            print(method, name, metrics["changes"])
