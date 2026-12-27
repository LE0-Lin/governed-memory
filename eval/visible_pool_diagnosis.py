"""Untimed candidate ranks and isolated gold scores on the same visible-pool fixture."""

import asyncio
import json
import os
import sys
from pathlib import Path

from governed_memory.authorization import OpenFgaAuthorizer
from governed_memory.db import create_db
from governed_memory.embedding_cache import DocumentEmbeddingCache
from governed_memory.graph_adapter import GraphProjection
from governed_memory.ledger import Ledger
from governed_memory.local_models import MiniLMEmbedder, MiniLMReranker
from governed_memory.relevance import calibrated_policy
from governed_memory.retrieval import hybrid_rank

from .visible_pool import CASES, KNOWN, stamp


async def diagnose(data, graph, scorer):
    db = create_db(os.environ["GM_TEST_DATABASE_URL"])
    auth = OpenFgaAuthorizer(os.environ["GM_TEST_FGA_URL"], data["store"], data["model"])
    ledger = Ledger(db, authorizer=auth)
    project = data["project"]
    pool = ledger.visible(data["token"], project, valid_at=stamp(3072), known_at=KNOWN)
    ids = [e.id for e in pool]
    assert sorted(ids) == data["allowed"]["3072"]
    cache = DocumentEmbeddingCache(4096)
    policy = calibrated_policy(scorer)
    results = []
    for i, (*_, query) in enumerate(CASES):
        gold = data["gold"][i]
        item = pool[ids.index(gold)]
        local = await hybrid_rank(query, pool, graph.embedder, document_cache=cache)
        hits = await graph.rank(query, project, ids, 50)
        scores = await scorer.scores(
            query, [item.text, item.subject, f"{item.predicate}: {item.value}"]
        )
        full, subject, pv = map(float, scores)
        results.append(
            dict(
                question=i,
                local_rank=[e.id for e in local].index(gold) + 1,
                graph_rank=hits.index(gold) + 1 if gold in hits else None,
                full=full,
                subject=subject,
                predicate_value=pv,
                accepted=policy.accepts(query, item, full, subject_score=subject, pv_score=pv),
            )
        )
    db.dispose()
    return results


async def main(state, output, graph, scorer):
    try:
        rows = await diagnose(json.loads(state.read_text()), graph, scorer)
        with output.open("x") as out:
            json.dump(rows, out, indent=2)
    finally:
        await graph.close()


if __name__ == "__main__":
    models = os.environ["MEMORY_MODEL_CACHE"]
    graph = GraphProjection(
        os.environ["GM_TEST_NEO4J_URI"],
        "neo4j",
        os.environ["GM_TEST_NEO4J_PASSWORD"],
        MiniLMEmbedder(models),
    )
    asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2]), graph, MiniLMReranker(models)))
