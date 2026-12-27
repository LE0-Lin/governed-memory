"""Boundaries for independent reader scores and the frozen selection."""

import json
from types import SimpleNamespace

import numpy as np
import pytest

from eval.gate_transfer import cases
from eval.reader_metrics import ROOT, followup, report, select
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
    assert followup() == json.loads((ROOT / "followup.json").read_text())


async def test_cached_margins_keep_current_evidence_and_share_the_limit():
    from governed_memory.rerank_cache import RerankScoreCache

    class Reader:
        profile = ("reader", "pinned", True)
        calls = 0

        async def margins(self, query, items):
            self.calls += 1
            return [(e, 7, -1) for e in items]

    reader = Reader()
    cache = RerankScoreCache(1)
    first, second = fact("first"), fact("first")
    second.id = "replacement"
    await cache.reader_margins(reader, "one", "q", [first])
    hit = await cache.reader_margins(reader, "one", "q", [second])
    assert hit[0][0] is second and reader.calls == 1
    await cache.reader_margins(reader, "two", "q", [second])
    await cache.reader_margins(reader, "one", "q", [first])
    first.value = "new"
    await cache.reader_margins(reader, "one", "q", [first])
    assert reader.calls == 4
    assert cache.info()["entries"] == 1


@pytest.mark.parametrize("change", ["none", "withdraw", "grant"])
async def test_reader_does_not_bypass_final_checks(context, change):
    from governed_memory.errors import Denied
    from governed_memory.identity import revoke_access
    from governed_memory.rerank_cache import RerankScoreCache
    from governed_memory.retrieval import Retriever

    from .conftest import approve, propose
    from .test_relevance_cache import CountingEmbedder, Scorer

    ledger, _, tokens = context
    item = approve(context, propose(context))

    class Reader(AnswerabilityReader):
        def __init__(self):
            self.profile = ("reader", "test")
            self.margin = 6
            self.calls = 0

        async def margins(self, query, items):
            self.calls += 1
            if change == "withdraw":
                ledger.withdraw_source(tokens["admin"], "demo", item["source_id"])
            if change == "grant":
                revoke_access(ledger.engine, tokens["admin"], "demo", "agent")
            return [(items[0], 7, -1)]

    reader = Reader()
    service = Retriever(
        ledger,
        embedder=CountingEmbedder(),
        reranker=Scorer(-8),
        relevance_policy=POLICY,
        reader=reader,
        rerank_cache=RerankScoreCache(),
    )
    args = tokens["agent"], "demo", "Where does storage keep its data?"
    if change == "grant":
        with pytest.raises(Denied):
            await service.search(*args)
        return
    result = await service.search(*args)
    if change == "withdraw":
        assert not result["evidence"] and not result["reader_recovered"]
    else:
        assert result["reader_recovered"]
        assert (await service.search(*args, token_budget=2))["reason"] == "token_budget"
        assert reader.calls == 1
        ledger.withdraw_source(tokens["admin"], "demo", item["source_id"])
        assert not (await service.search(*args))["evidence"]


def test_reader_setting_requires_local_scoring(monkeypatch):
    from governed_memory.settings import Settings

    monkeypatch.setenv("MEMORY_RELEVANCE_FILTER", "reader")
    monkeypatch.delenv("MEMORY_LOCAL_RERANKER", raising=False)
    with pytest.raises(ValueError, match="MEMORY_LOCAL_RERANKER"):
        Settings.from_env().retriever(None)


@pytest.mark.models
async def test_configured_reader_matches_the_paired_replay(monkeypatch):
    import os

    from eval.controlled_run import database
    from eval.gate_transfer import setup
    from eval.reader_metrics import rows
    from governed_memory.settings import Settings

    if os.getenv("GM_TEST_REAL_READER") != "1":
        pytest.skip("set GM_TEST_REAL_READER=1 with the optional reader weights")
    monkeypatch.setenv("MEMORY_LOCAL_EMBEDDING", "1")
    monkeypatch.setenv("MEMORY_LOCAL_RERANKER", "1")
    monkeypatch.setenv("MEMORY_RELEVANCE_FILTER", "reader")
    monkeypatch.setenv("MEMORY_RANKING_BACKEND", "python")
    with database() as engine:
        ledger, queries, aliases = setup(engine, "reader-test")
        service = Settings.from_env().retriever(ledger)
        control = rows("reader-test", "v2")
        reference = rows("reader-test", "contrast")
        for q, b, r in zip(queries * 2, control, reference, strict=True):
            result = await service.search(
                q["token"],
                q["project"],
                q["query"],
                valid_at=q["valid_at"],
                known_at=q["known_at"],
                k=5,
                token_budget=1024,
            )
            assert [e["candidate_id"] for e in result["evidence"]] == [aliases[x] for x in r["ids"]]
            assert result["reader_recovered"] == (r["ids"] != b["ids"])
