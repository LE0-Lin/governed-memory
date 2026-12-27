"""Measure selection on the evidence v2 actually returns."""

import argparse
import asyncio
import csv
import json
import os
from pathlib import Path
from time import perf_counter, process_time
from types import SimpleNamespace

import psutil

from eval.controlled_run import database
from eval.reader_study import peak
from eval.retrieval_quality import populate_heldout
from governed_memory.embedding_cache import DocumentEmbeddingCache
from governed_memory.local_models import MiniLMEmbedder, MiniLMReranker
from governed_memory.relevance import calibrated_policy
from governed_memory.rerank_cache import RerankScoreCache
from governed_memory.retrieval import Retriever


def groups():
    with Path(__file__).with_suffix(".tsv").open(encoding="utf-8") as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            subject = row["subject"]
            for omit in ("none", "first", "second"):
                project = f"{subject.lower()}-{omit}"
                docs = []
                for key in ("first", "second", "third"):
                    if key != omit:
                        predicate, value = row[key].split("=")
                        docs.append(
                            dict(
                                id=f"{project}-{key}",
                                subject=subject,
                                predicate=predicate,
                                value=value,
                            )
                        )
                if omit == "none":
                    a, b = (d["id"] for d in docs[:2])
                    queries = [
                        ("ask_first", [a]),
                        ("ask_second", [b]),
                        ("both", [a, b]),
                        ("absent", []),
                        ("related", []),
                    ]
                else:
                    queries = [("ask_" + omit, [])]
                yield dict(
                    id=project,
                    documents=docs,
                    queries=[
                        dict(query=row[key], kind=key if omit == "none" else "removed", gold=gold)
                        for key, gold in queries
                    ],
                )


async def run(arm, path):
    root = os.environ["MEMORY_MODEL_CACHE"]
    process = psutil.Process()
    start = perf_counter()
    embedder, scorer = MiniLMEmbedder(root), MiniLMReranker(root)
    cache = RerankScoreCache()
    reader = None
    if arm in ("span", "winner"):
        from governed_memory.reader import AnswerabilityReader

        reader = AnswerabilityReader(root, contrast=False)
    load = perf_counter() - start
    fixtures = list(groups())
    with database() as engine, path.open("x", encoding="utf-8", newline="\n") as stream:
        assert engine.dialect.name == "sqlite"
        ledger, queries, aliases = populate_heldout(engine, {"groups": fixtures})
        reverse = {v: k for k, v in aliases.items()}
        facts = {aliases[d["id"]]: SimpleNamespace(**d) for g in fixtures for d in g["documents"]}
        service = Retriever(
            ledger,
            embedder=embedder,
            reranker=scorer,
            relevance_policy=calibrated_policy(scorer),
            document_cache=DocumentEmbeddingCache(),
            rerank_cache=cache,
        )
        for replay in range(2):
            for i, q in enumerate(queries):
                start, cpu = perf_counter(), process_time()
                result = await service.search(
                    q["token"],
                    q["project"],
                    q["query"],
                    valid_at=q["valid_at"],
                    known_at=q["known_at"],
                    k=5,
                    token_budget=1024,
                )
                ids = [e["candidate_id"] for e in result["evidence"]]
                chosen = ids
                margins = []
                if arm == "first":
                    chosen = ids[:1]
                elif reader and ids:
                    scored = await cache.reader_margins(
                        reader, q["project"], q["query"], [facts[key] for key in ids]
                    )
                    margins = [score for _, score, _ in scored]
                    accepted = [
                        (key, score)
                        for key, score in zip(ids, margins, strict=True)
                        if score is not None and score > 0
                    ]
                    if arm == "winner" and accepted:
                        accepted = [max(accepted, key=lambda x: x[1])]
                    chosen = [key for key, _ in accepted]
                elapsed = (perf_counter() - start) * 1000
                used = (process_time() - cpu) * 1000
                assert set(ids) <= set(q["eligible_ids"])
                row = dict(
                    i=i,
                    replay=replay,
                    kind=q["kind"],
                    gold=q["gold"],
                    raw=[reverse[x] for x in ids],
                    ids=[reverse[x] for x in chosen],
                    margins=margins,
                    ms=round(elapsed, 3),
                    cpu=round(used, 3),
                    peak=peak(process),
                )
                if not replay and not i:
                    row.update(arm=arm, load=round(load, 3))
                print(json.dumps(row, allow_nan=False), file=stream, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=["v2", "first", "span", "winner"])
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    asyncio.run(run(args.arm, args.path))
