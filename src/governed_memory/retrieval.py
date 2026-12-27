from time import perf_counter

import numpy as np
from rank_bm25 import BM25Okapi

from governed_memory.budget import EvidenceBudget
from governed_memory.budget import serialize as serialize
from governed_memory.embedding import HashEmbedder, content_words, embed_many, words
from governed_memory.native import kernels

RERANK_LIMIT = 50


def fusion_order(lexical, cosine, ids):
    """Reciprocal rank fusion with stable ID tie breaking, shared with external evaluation."""
    lexical_order = sorted(range(len(ids)), key=lambda i: (-lexical[i], ids[i]))
    vector_order = sorted(range(len(ids)), key=lambda i: (-cosine[i], ids[i]))
    scores = np.zeros(len(ids))
    for order in (lexical_order, vector_order):
        for rank, i in enumerate(order):
            scores[i] += 1 / (60 + rank + 1)
    return sorted(range(len(ids)), key=lambda i: (-scores[i], ids[i]))


async def hybrid_rank(
    query: str, evidence, embedder=None, *, ranking_backend="python", document_cache=None
):
    if not evidence or not query.strip():
        return []
    embedder = embedder or HashEmbedder()
    if isinstance(embedder, HashEmbedder):
        # Hash features carry lexical overlap, not semantic similarity.
        terms = set(content_words(query))
        evidence = [item for item in evidence if terms.intersection(content_words(item.text))]
        if not evidence:
            return []
    corpus = [words(item.text) or [""] for item in evidence]
    texts = [item.text for item in evidence]
    if document_cache is None:
        vectors = np.array(await embed_many(embedder, texts))
    else:
        projects = {item.project for item in evidence}
        if len(projects) != 1:
            raise ValueError("cached ranking must contain one project")
        vectors = await document_cache.embed_matrix(embedder, projects.pop(), texts)
    # Send approved document text before awaiting unrelated query encoding. A withdrawal
    # during query encoding must not trigger a later outbound request with stale text.
    query_vector = np.array(await embedder.create(query))
    native = kernels(ranking_backend)
    if native:
        indices = native.hybrid_order(
            words(query), corpus, query_vector.tolist(), vectors.tolist(), [e.id for e in evidence]
        )
        return [evidence[i] for i in indices]
    lexical = BM25Okapi(corpus).get_scores(words(query))
    norms = np.linalg.norm(vectors, axis=1) * np.linalg.norm(query_vector)
    cosine = (vectors @ query_vector) / np.maximum(norms, 1e-12)
    return [evidence[i] for i in fusion_order(lexical, cosine, [e.id for e in evidence])]


class Retriever:
    def __init__(
        self,
        ledger,
        graph=None,
        *,
        embedder=None,
        reranker=None,
        ranking_backend="python",
        document_cache=None,
        rerank_cache=None,
        min_relevance_score=None,
        relevance_policy=None,
        reader=None,
    ):
        self.ledger, self.graph = ledger, graph
        self.embedder = embedder or getattr(graph, "embedder", None) or HashEmbedder()
        self.reranker = reranker
        if rerank_cache is not None and (
            reranker is None or not callable(getattr(reranker, "scores", None))
        ):
            raise ValueError("a score cache requires a scored reranker")
        if min_relevance_score is not None and relevance_policy is not None:
            raise ValueError("specify either min_relevance_score or relevance_policy, not both")
        if min_relevance_score is not None:
            if (
                isinstance(min_relevance_score, bool)
                or not isinstance(min_relevance_score, (int, float))
                or not np.isfinite(min_relevance_score)
            ):
                raise ValueError("minimum relevance score must be finite")
            if reranker is None or not callable(getattr(reranker, "scores", None)):
                raise ValueError("a relevance cutoff requires a scored reranker")
        if relevance_policy is not None and (
            reranker is None or not callable(getattr(reranker, "scores", None))
        ):
            raise ValueError("a relevance policy requires a scored reranker")
        self.document_cache = document_cache
        self.rerank_cache = rerank_cache
        self.min_relevance_score = min_relevance_score
        self.relevance_policy = relevance_policy
        if reader is not None and relevance_policy is None:
            raise ValueError("answerability reader requires a relevance policy")
        self.reader = reader
        self.ranking_backend = "rust" if kernels(ranking_backend) else "python"
        self.budget = EvidenceBudget()
        self.encoding = self.budget.encoding

    async def _score_texts(self, project: str, query: str, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.empty(0, dtype=float)
        try:
            values = (
                await self.rerank_cache.scores(self.reranker, project, query, texts)
                if self.rerank_cache is not None
                else await self.reranker.scores(query, texts)
            )
            scores = np.asarray(values, dtype=float)
        except (ValueError, TypeError):
            raise RuntimeError("reranker returned invalid relevance scores") from None
        if scores.shape != (len(texts),) or not np.isfinite(scores).all():
            raise RuntimeError("reranker returned invalid relevance scores")
        return scores

    def pack(self, ranked, budget: int, k: int) -> tuple[list[dict], int]:
        return self.budget.pack(ranked, budget, k)

    async def search(
        self,
        token: str,
        project: str,
        query: str,
        *,
        valid_at=None,
        known_at=None,
        token_budget: int = 2048,
        k: int = 5,
    ) -> dict:
        start = perf_counter()
        if not 2 <= token_budget <= 32768 or not 1 <= k <= 50:
            raise ValueError("budget must be 2..32768 tokens; k must be 1..50")
        if not query.strip() or len(query) > 10000:
            raise ValueError("query must contain 1..10000 characters")
        query_now = self.ledger.clock()
        valid_at, known_at = valid_at or query_now, known_at or query_now
        eligible = self.ledger.visible(token, project, valid_at=valid_at, known_at=known_at)
        embedder = self.embedder
        if isinstance(embedder, HashEmbedder):
            terms = set(content_words(query))
            eligible = [e for e in eligible if terms.intersection(content_words(e.text))]
        backend = (
            "local-bm25+hash-rrf"
            if isinstance(embedder, HashEmbedder)
            else "local-bm25+embedding-rrf"
        )
        recovered = False
        ranked = []
        if self.graph and eligible:
            try:
                ids = await self.graph.rank(
                    query,
                    project,
                    [e.id for e in eligible],
                    min(len(eligible), max(k * 4, RERANK_LIMIT)),
                )
                lookup = {e.id: e for e in eligible}
                ranked = [lookup[item] for item in dict.fromkeys(ids) if item in lookup]
                backend = "graphiti-hybrid-rrf"
            except Exception:
                backend = "ledger-fallback:graph-unavailable"

        def refresh(items=None):
            selection = {} if items is None else {"memory_ids": [e.id for e in items]}
            return {
                e.id: e
                for e in self.ledger.visible(
                    token, project, valid_at=valid_at, known_at=known_at, **selection
                )
            }

        # A full graph prefix leaves no slots for local hits in the cross-encoder.
        ready = False
        if self.reranker and len(ranked) >= RERANK_LIMIT:
            prefix = ranked[:RERANK_LIMIT]
            current = refresh(prefix)
            if len(current) == RERANK_LIMIT:
                ranked = [current[e.id] for e in prefix]
                ready = True

        if not ready:
            available = refresh()
            ranked = [available[e.id] for e in ranked if e.id in available]
            present = {e.id for e in ranked}
            fill = await hybrid_rank(
                query,
                [available[e.id] for e in eligible if e.id in available and e.id not in present],
                embedder,
                ranking_backend=self.ranking_backend,
                document_cache=self.document_cache,
            )
            if fill and backend == "graphiti-hybrid-rrf":
                backend = (
                    "graphiti-hybrid-rrf+ledger-fill"
                    if ranked
                    else "ledger-fallback:projection-missing"
                )
            ranked += fill
            if self.reranker and ranked:
                # A withdrawal during encoding may promote a hit from outside the prefix.
                if len(ranked) > RERANK_LIMIT:
                    current = refresh(ranked[:RERANK_LIMIT])
                    if len(current) < RERANK_LIMIT:
                        current = refresh()
                else:
                    current = refresh()
                ranked = [current[e.id] for e in ranked if e.id in current][:RERANK_LIMIT]

        if self.reranker and ranked:
            if (
                self.min_relevance_score is None
                and self.relevance_policy is None
                and self.rerank_cache is None
            ):
                ranked = await self.reranker.rerank(query, ranked)
            else:
                candidates = ranked
                scores = await self._score_texts(project, query, [e.text for e in candidates])
                ordered = sorted(
                    zip(candidates, scores, strict=True), key=lambda pair: (-pair[1], pair[0].id)
                )
                if self.relevance_policy is not None:
                    policy = self.relevance_policy
                    survivors = [
                        (item, float(score))
                        for item, score in ordered
                        if score >= policy.prefilter_floor(item)
                    ]
                    structured = [item for item, _ in survivors if policy.is_structured_fact(item)]
                    part_scores = {}
                    if structured:
                        parts = list(
                            dict.fromkeys(
                                [item.subject for item in structured]
                                + [f"{item.predicate}: {item.value}" for item in structured]
                            )
                        )
                        part_values = await self._score_texts(project, query, parts)
                        part_scores = dict(zip(parts, part_values.tolist(), strict=True))
                    ranked = [
                        item
                        for item, score in survivors
                        if policy.accepts(
                            query,
                            item,
                            score,
                            subject_score=part_scores.get(getattr(item, "subject", None)),
                            pv_score=part_scores.get(
                                f"{getattr(item, 'predicate', '')}: {getattr(item, 'value', '')}"
                            ),
                        )
                    ]
                    if not ranked and self.reader is not None:
                        ranked = await self.reader.recover(
                            query, candidates, policy, cache=self.rerank_cache, project=project
                        )
                        recovered = bool(ranked)
                else:
                    ranked = [
                        item
                        for item, score in ordered
                        if self.min_relevance_score is None or score >= self.min_relevance_score
                    ]
        # Recheck current ACL/revocation after retrieval, before serializing any text.
        narrow = bool(ranked) and len(ranked) < len(eligible)
        refreshed = refresh(ranked if narrow else None)
        if narrow and not refreshed:
            # Keep the existing reason when selected hits vanish but other evidence remains.
            refreshed = refresh()
        ranked = [refreshed[e.id] for e in ranked if e.id in refreshed]
        results, used = self.pack(ranked, token_budget, k)
        reason = "ok"
        if not results:
            reason = (
                "no_eligible_evidence"
                if not refreshed
                else "no_relevant_evidence"
                if not ranked
                else "token_budget"
            )
        response = {
            "evidence": results,
            "evidence_tokens": used,
            "token_budget": token_budget,
            "tokenizer": "cl100k_base",
            "backend": backend,
            "ranking_engine": self.ranking_backend,
            "reranker": self.reranker.metadata if self.reranker else None,
            "minimum_relevance_score": self.min_relevance_score,
            "relevance_policy": self.relevance_policy.version if self.relevance_policy else None,
            "document_cache": self.document_cache is not None,
            "rerank_cache": self.rerank_cache is not None,
            "reason": reason,
        }
        if self.reader is not None:
            response["reader_recovered"] = recovered and bool(results)
        # Force serialization into the measured interval (transport/answer generation excluded).
        serialize(response)
        response["latency_ms"] = (perf_counter() - start) * 1000
        return response
