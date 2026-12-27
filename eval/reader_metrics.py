"""Check paired reader observations and reproduce the development choice."""

import json
from collections import Counter
from math import ceil
from pathlib import Path
from statistics import median

from eval.check_gate_transfer import read

ROOT = Path(__file__).parent / "results/answerability"


def rows(split, arm):
    return read(ROOT / f"{split}-{arm}.jsonl")


def replay(row, margin):
    if not row["probes"]:
        return row["ids"]
    eligible = [
        (score, key)
        for key, score, null in row["probes"]
        if score is not None and score >= margin and (null is None or null <= 0)
    ]
    return [max(eligible)[1]] if eligible else []


def compare(base, other, margin=None):
    gains, wrong, opened = [], [], []
    for b, r in zip(base, other, strict=True):
        assert all(b[k] == r[k] for k in ("index", "replay", "project", "kind", "gold"))
        ids = r["ids"] if margin is None else replay(r, margin)
        assert not b["ids"] or b["ids"] == ids
        if b["ids"] or not ids:
            continue
        if set(ids) - set(r["gold"]):
            wrong.append(r["index"])
        if not r["gold"]:
            opened.append(r["index"])
        if r["gold"] and set(r["gold"]) <= set(ids):
            gains.append(r["index"])
    return dict(
        gains=gains,
        subjects=len({r["project"] for r in base if r["index"] in gains}),
        new_wrong=wrong,
        opened=opened,
    )


def select():
    base = rows("reader-dev", "v2")
    assert len(base) == 84
    sweep = {}
    eligible = []
    for arm in ["reader", "contrast"]:
        other = rows("reader-dev", arm)
        assert all(r["ids"] == replay(r, 0) for r in other)
        sweep[arm] = {}
        for margin in range(0, 13, 2):
            diff = compare(base, other, margin)
            sweep[arm][str(margin)] = diff
            if diff["gains"] and not diff["new_wrong"]:
                eligible.append((len(diff["gains"]), margin, arm))
    choice = {
        arm: max((i for i in eligible if i[-1] == arm), default=(0, 12, arm))[1] for arm in sweep
    }
    return dict(margins=choice, winner=max(eligible)[2] if eligible else None, sweep=sweep)


def metrics(sample):
    ms = sorted(r["ms"] for r in sample)
    return dict(
        hits=sum(bool(r["gold"]) and set(r["gold"]) <= set(r["ids"]) for r in sample),
        empty=sum(not r["gold"] and not r["ids"] for r in sample),
        empty_by_kind=dict(Counter(r["kind"] for r in sample if not r["gold"] and not r["ids"])),
        wrong=sum(len(set(r["ids"]) - set(r["gold"])) for r in sample),
        calls=sum(bool(r["probes"]) for r in sample),
        median_ms=round(median(ms), 2),
        p95_ms=ms[ceil(len(ms) * 0.95) - 1],
        cpu_ms=round(sum(r["cpu"] for r in sample) / len(ms), 2),
        peak_mib=round(max(r["peak"] for r in sample) / 2**20, 1),
    )


def report():
    selection = select()
    assert selection == json.loads((ROOT / "selection.json").read_text())
    control = rows("reader-test", "v2")
    result = {}
    for arm in ("v2", "reader", "contrast"):
        observed = rows("reader-test", arm)
        assert [(x["replay"], x["index"]) for x in observed] == [
            (p, i) for p in range(2) for i in range(140)
        ]
        assert sum(bool(r["gold"]) for r in observed) == 80
        first, repeat = observed[:140], observed[140:]
        assert [r["ids"] for r in first] == [r["ids"] for r in repeat]
        run = first[0]["run"]
        assert run["margin"] == selection["margins"].get(arm, 0)
        assert all(replay(r, run["margin"]) == r["ids"] for r in observed)
        diff = compare(control[:140], first)
        result[arm] = dict(
            run=run,
            first=metrics(first),
            repeat=metrics(repeat),
            overall_p95_ms=metrics(observed)["p95_ms"],
            changes=diff,
        )
    winner = selection["winner"]
    changes = result[winner]["changes"]
    result["accepted"] = changes["subjects"] >= 2 and not changes["new_wrong"]
    return result


def followup():
    cached = rows("reader-test", "cached")
    contrast = rows("reader-test", "contrast")
    assert len(cached) == 280
    for a, b in zip(cached, contrast, strict=True):
        assert all(a[k] == b[k] for k in ("index", "replay", "ids", "gold", "project"))
    first, repeat = metrics(cached[:140]), metrics(cached[140:])
    assert repeat["p95_ms"] < metrics(contrast[140:])["p95_ms"]
    controls = {}
    for split in ("dev", "test", "keys", "heldout", "engineering"):
        path = "keys-keys" if split == "keys" else split
        prior = read(ROOT.parent / "gate-transfer" / f"{path}.jsonl")
        base = [dict(r, ids=r["v2"]["ids"], replay=0) for r in prior]
        actual = rows(split, "contrast")
        controls[split] = dict(changes=compare(base, actual), metrics=metrics(actual))
    return dict(cached=dict(run=cached[0]["run"], first=first, repeat=repeat), regressions=controls)


if __name__ == "__main__":
    print(json.dumps(dict(study=report(), followup=followup()), indent=2))
