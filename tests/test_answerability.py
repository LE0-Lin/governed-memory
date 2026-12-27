"""Boundaries for independent reader scores and the frozen selection."""

import json
from types import SimpleNamespace

import numpy as np
import pytest

from eval.gate_transfer import cases
from eval.reader_metrics import ROOT, report, select
from governed_memory.reader import AnswerabilityReader, named_facts, span_margin
from governed_memory.relevance import RelevanceGate


def fact(name):
    return SimpleNamespace(
        subject=name, predicate="owner", value="ops", text=f"{name} | owner: ops", id=name
    )


POLICY = RelevanceGate("test", -1.2, -3, 0.8, 32, -5)


def test_subject_scope_and_ambiguity():
    base, other, stage = fact("api"), fact("cli"), fact("api staging")
    assert named_facts("owner of API staging?", [base, other, stage], POLICY) == [stage]
    assert not named_facts("api and cli owners?", [base, other], POLICY)
    assert not named_facts("apiary owner", [base], POLICY)
    assert not named_facts("api owner", [base] * 9, POLICY)
    base.text = "narrative passage"
    assert not named_facts("api owner", [base], POLICY)


def test_span_must_be_ordered_inside_value_and_compete_with_null():
    start = np.array([2, 50, 1, 5, 7])
    end = np.array([1, 50, 1, 6, 1])
    offsets = [(0, 0), (0, 3), (0, 3), (4, 7), (8, 10)]
    context = np.array([False, False, True, True, True])
    assert span_margin(start, end, offsets, context, 4, 10) == 8
    assert span_margin(start, end, offsets, context, 8, 10) is None
    start[0] = 12
    assert span_margin(start, end, offsets, context, 4, 10) == -2


@pytest.mark.parametrize(
    ("actual", "masked", "ok"),
    [(6.0, -1, True), (5.99, -1, False), (9, 1, False), (None, -1, False)],
)
async def test_reader_requires_value_evidence(actual, masked, ok):
    class Stub(AnswerabilityReader):
        def __init__(self):
            self.margin = 6

        async def margins(self, query, items):
            return [(items[0], actual, masked)]

    item = fact("api")
    assert await Stub().recover("api owner", [item], POLICY) == ([item] if ok else [])


def test_new_cases_and_original_selection():
    subjects = set()
    for split in ("dev", "test", "keys", "reader-dev", "reader-test"):
        groups = cases(split)["groups"]
        for g in groups[::2]:
            name = g["documents"][0]["subject"].casefold()
            assert name not in subjects
            subjects.add(name)
    assert select() == json.loads((ROOT / "selection.json").read_text())
    assert report() == json.loads((ROOT / "summary.json").read_text())
