"""Wide retrieval should spend inference and SQL work only where it affects ranking."""

import asyncio
from types import SimpleNamespace

import numpy as np
import pytest

from governed_memory.embedding_cache import DocumentEmbeddingCache
from governed_memory.graph_adapter import GraphProjection
from governed_memory.retrieval import Retriever

from .test_relevance_cache import CountingEmbedder


class Pool:
    def __init__(self):
        self.items = {
            str(i): SimpleNamespace(id=str(i), text=f"database {i}", project="demo")
            for i in range(80)
        }
        self.reads = []

    def clock(self):
        return 1

    def visible(self, token, project, *, memory_ids=None, **kwargs):
        rows = [e for e in self.items.values() if memory_ids is None or e.id in memory_ids]
        self.reads.append(len(rows))
        return rows


class Graph:
    def __init__(self, limit=50):
        self.limit = limit

    async def rank(self, query, project, ids, limit):
        return ["foreign", *ids[: self.limit], ids[0]]


class Inspect:
    metadata = {}

    async def rerank(self, query, documents):
        self.seen = [e.id for e in documents]
        return []


async def test_full_graph_shortlist_skips_unused_embeddings():
    pool, model, scorer = Pool(), CountingEmbedder(), Inspect()
    service = Retriever(pool, Graph(), embedder=model, reranker=scorer)
    await service.search("reader", "demo", "database")
    assert scorer.seen == [str(i) for i in range(50)]
    assert not model.document_calls
    assert pool.reads[1] == 50


async def test_graph_hit_removed_during_lookup_is_replaced_from_the_ledger():
    pool, model, scorer = Pool(), CountingEmbedder(), Inspect()

    class Withdraw(Graph):
        async def rank(self, *args):
            hits = await super().rank(*args)
            pool.items.pop("0")
            return hits

    service = Retriever(pool, Withdraw(), embedder=model, reranker=scorer)
    await service.search("reader", "demo", "database")
    assert scorer.seen[:49] == [str(i) for i in range(1, 50)]
    assert int(scorer.seen[49]) >= 50
    assert all("database 0" not in batch for batch in model.document_calls)


async def test_local_reranker_rechecks_shortlist_before_inference():
    pool, scorer = Pool(), Inspect()
    service = Retriever(pool, embedder=CountingEmbedder(), reranker=scorer)
    await service.search("reader", "demo", "database")
    assert len(scorer.seen) == 50
    assert pool.reads[2] == 50


async def test_matrix_cache_preserves_duplicate_order_without_lending_out_cached_rows():
    cache, model = DocumentEmbeddingCache(2), CountingEmbedder()
    values = await cache.embed_matrix(model, "demo", ["xx", "y", "xx"])
    np.testing.assert_array_equal(values, [[2, 1], [1, 1], [2, 1]])
    values[0][0] = 99
    assert await cache.embed(model, "demo", ["xx"]) == [[2, 1]]
    assert model.document_calls == [["xx", "y"]]


async def test_without_cross_encoder_local_tail_can_still_enter_the_budget():
    pool, model = Pool(), CountingEmbedder()
    service = Retriever(pool, Graph(), embedder=model)
    service.pack = lambda ranked, budget, k: ([e.id for e in ranked], 0)
    result = await service.search("reader", "demo", "database")
    assert set(result["evidence"]) == set(pool.items)
    assert result["backend"] == "graphiti-hybrid-rrf+ledger-fill"


@pytest.fixture
def refused_graph(unused_tcp_port):
    # Construct before the event loop, like the stdio server, to avoid background index setup.
    return GraphProjection(f"bolt://127.0.0.1:{unused_tcp_port}", "neo4j", "test")


async def test_connection_refusal_falls_back_without_managed_transaction_retries(refused_graph):
    pool, scorer = Pool(), Inspect()
    graph = refused_graph
    try:
        service = Retriever(pool, graph, embedder=CountingEmbedder(), reranker=scorer)
        async with asyncio.timeout(5):
            result = await service.search("reader", "demo", "database")
        assert result["backend"] == "ledger-fallback:graph-unavailable"
        assert len(scorer.seen) == 50
    finally:
        await graph.close()
