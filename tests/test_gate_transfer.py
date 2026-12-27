"""Check the deployed gate and the archived controlled counterexamples."""

import json
from types import SimpleNamespace

import pytest

from eval.check_gate_transfer import read, report
from eval.gate_audit import ROOT, conflicts, explain
from eval.gate_transfer import cases
from governed_memory.relevance import RelevanceGate

RESULTS = ROOT / "results/gate-transfer"


@pytest.mark.parametrize(
    ("full", "subject", "part", "reason"),
    [
        (-1.21, 1, 1, "full"),
        (2, -4, -3.1, "anchor"),
        (2, 1.5, 2, "gain"),
        (2, 0, -3, None),
    ],
)
def test_diagnostic_tracks_acceptance(full, subject, part, reason):
    policy = RelevanceGate("fixture", -1.2, -3, 0.8, 32, -5)
    item = SimpleNamespace(
        subject="cli", predicate="platform", value="linux", text="cli | platform: linux"
    )
    scores = dict(subject_score=subject, pv_score=part)
    assert policy.rejection_reason("cli platform", item, full, **scores) == reason
    assert policy.accepts("cli platform", item, full, **scores) == (reason is None)
    item.text = "long passage"
    assert policy.rejection_reason("cli", item, -5) is None
    assert policy.rejection_reason("cli", item, -5.01) == "passage"


def test_witness_needs_all_three_features_from_one_rejected_negative():
    rows = [
        dict(index=0, gold=["target"], ids=[], pairs=[dict(id="target", scores=[3, 1, 2])]),
        dict(
            index=1,
            gold=[],
            ids=[],
            pairs=[
                dict(id="low gain", scores=[4, 3, 3]),
                dict(id="low anchor", scores=[5, 0, 1]),
                dict(id="tie", scores=[3, 1, 2]),
            ],
        ),
        dict(index=2, gold=[], ids=["returned"], pairs=[dict(id="returned", scores=[6, 2, 4])]),
    ]
    assert conflicts(rows)[0]["witnesses"] == [[1, "tie"]]


def test_grading_and_paired_abstentions():
    subjects = set()
    for split, missed, blocked in [("dev", 13, 12), ("test", 16, 15), ("keys", 20, 20)]:
        groups = cases(split)["groups"]
        rows = read(RESULTS / f"audit-{split}.jsonl")
        for full, missing in zip(groups[::2], groups[1::2], strict=True):
            subject = full["documents"][0]["subject"]
            assert subject not in subjects
            subjects.add(subject)
            assert [q["query"] for q in full["queries"][:2]] == [
                q["query"] for q in missing["queries"]
            ]
            assert [q["gold"] for q in missing["queries"]] == [[], []]
            assert subject not in full["queries"][-1]["query"]
        misses = list(explain(split, rows))
        assert len(misses) == missed
        assert sum(bool(m["witnesses"]) for m in misses) == blocked
    for method, file in [("candidate", "summary.json"), ("keys", "keys-summary.json")]:
        assert report(RESULTS, method) == json.loads((RESULTS / file).read_text())
