"""Paired short-fact gate evaluation. See GATE_TRANSFER.md."""

import argparse
import asyncio
import json
import os
import re
from pathlib import Path
from time import perf_counter

from eval.controlled_run import database
from eval.relevance_v2_study import ENGINEERING, populate_engineering
from eval.retrieval_evidence import load_cases
from eval.retrieval_quality import populate_heldout
from governed_memory.embedding import STOPWORDS
from governed_memory.embedding_cache import DocumentEmbeddingCache
from governed_memory.local_models import MiniLMEmbedder, MiniLMReranker
from governed_memory.relevance import calibrated_cutoff, calibrated_policy
from governed_memory.rerank_cache import RerankScoreCache
from governed_memory.retrieval import Retriever

ROOT = Path(__file__).parent


def cases(split):
    rows = json.loads((ROOT / f"gate-{split}.json").read_text(encoding="utf-8"))
    groups = []
    for row in rows:
        subject = row["subject"]
        predicate = row["predicate"]
        near, value = row["neighbor"].split("=")
        facts = [
            (subject, predicate, row["value"]),
            (subject, near, value),
            (subject + " sandbox", predicate, row["alternative"]),
        ]
        for missing in (False, True):
            project = subject.lower() + ("-missing" if missing else "-full")
            docs = [
                dict(id=f"{project}-{i}", subject=s, predicate=p, value=v)
                for i, (s, p, v) in enumerate(facts)
                if i or not missing
            ]
            queries = [
                dict(
                    query=q,
                    kind="removed" if missing else "positive",
                    gold=[] if missing else [docs[0]["id"]],
                )
                for q in row["positive"]
            ]
            if not missing:
                queries.extend(dict(query=q, kind="adjacent", gold=[]) for q in row["negative"])
                queries.append(
                    dict(query=row["positive"][0].replace(subject, "Rook"), kind="unknown", gold=[])
                )
            groups.append(dict(id=project, documents=docs, queries=queries))
    return {"groups": groups}


def setup(engine, split):
    if split == "engineering":
        return populate_engineering(engine, json.loads(ENGINEERING.read_text(encoding="utf-8")))
    data = load_cases("heldout") if split == "heldout" else cases(split)
    return populate_heldout(engine, data)


def deletions(query, subject):
    match = re.search(r"(?<!\w)" + re.escape(subject) + r"(?!\w)", query, re.I)
    if not match:
        return []
    variants = []
    for token in re.finditer(r"\w+", query):
        if match.start() <= token.start() < match.end() or token.group().casefold() in STOPWORDS:
            continue
        variants.append(query[: token.start()] + query[token.end() :])
    return variants if 1 <= len(variants) <= 6 else []


async def recover(service, q, trace):
    # Offline paired probe. Every project fits in the scoring window.
    def fresh():
        return service.ledger.visible(
            q["token"], q["project"], valid_at=q["valid_at"], known_at=q["known_at"]
        )

    items = fresh()
    assert len(items) <= 50
    query = q["query"]
    gate = service.relevance_policy
    scores = await service._score_texts(q["project"], query, [e.text for e in items])
    choices = []
    for item, score in zip(items, scores, strict=True):
        if score < calibrated_cutoff(service.reranker) or not gate.is_structured_fact(item):
            continue
        variants = deletions(query, item.subject)
        if variants:
            choices.append((item, float(score), variants))
    if not choices:
        return []
    item, score, variants = max(choices, key=lambda c: c[1])
    (subject,) = await service._score_texts(q["project"], query, [item.subject])
    if score - subject < gate.minimum_gain:
        return []
    trace["full"] = round(score, 4)
    trace["removed"] = []
    for variant in variants:
        (value,) = await service._score_texts(q["project"], variant, [item.text])
        trace["removed"].append(round(float(value), 4))
        if value - score > gate.minimum_gain:
            return []
    packed, _ = service.pack([e for e in fresh() if e.id == item.id], 1024, 5)
    return packed


async def run(split, output, methods):
    models = os.environ.get("MEMORY_MODEL_CACHE")
    embedder = MiniLMEmbedder(models)
    scorer = MiniLMReranker(models)
    policy = calibrated_policy(scorer)
    with database() as engine:
        assert engine.dialect.name == "sqlite"
        ledger, queries, aliases = setup(engine, split)
        reverse = {v: k for k, v in aliases.items()}
        services = {}
        for method in methods:
            gate = None if method == "raw" else policy
            if method == "keys":
                gate = calibrated_policy(scorer, exact_keys=True)
            services[method] = Retriever(
                ledger,
                embedder=embedder,
                reranker=scorer,
                relevance_policy=gate,
                document_cache=DocumentEmbeddingCache(),
                rerank_cache=RerankScoreCache(),
            )
        rows = []
        for i, q in enumerate(queries):
            row = dict(index=i, project=q["project"], kind=q.get("kind"), gold=q["gold"])
            for method in methods if i % 2 == 0 else reversed(methods):
                service = services[method]
                cache = service.rerank_cache
                before = cache.info()["scoring_requests"]
                start = perf_counter()
                trace = {}
                result = await service.search(
                    q["token"],
                    q["project"],
                    q["query"],
                    valid_at=q["valid_at"],
                    known_at=q["known_at"],
                    k=5,
                    token_budget=1024,
                )
                if method == "candidate" and result["reason"] == "no_relevant_evidence":
                    result["evidence"] = await recover(service, q, trace)
                ms = (perf_counter() - start) * 1000
                ids = [e["candidate_id"] for e in result["evidence"]]
                assert set(ids) <= set(q["eligible_ids"])
                row[method] = dict(
                    ids=[reverse[key] for key in ids],
                    ms=round(ms, 3),
                    **trace,
                    scores=cache.info()["scoring_requests"] - before,
                )
            rows.append(row)
        if split == "dev":
            await diagnostics(ledger, queries, rows, scorer, reverse)
        with output.open("x", encoding="utf-8", newline="\n") as out:
            for row in rows:
                print(json.dumps(row), file=out)
        for method in methods:
            pos = [r for r in rows if r["gold"]]
            neg = [r for r in rows if not r["gold"]]
            print(
                split,
                method,
                "hits",
                sum(set(r["gold"]) <= set(r[method]["ids"]) for r in pos),
                len(pos),
                "empty",
                sum(not r[method]["ids"] for r in neg),
                len(neg),
                "wrong",
                sum(len(set(r[method]["ids"]) - set(r["gold"])) for r in rows),
                "scores",
                sum(r[method]["scores"] for r in rows),
            )


async def diagnostics(ledger, queries, rows, scorer, reverse):
    for q, row in zip(queries, rows, strict=True):
        if row["v2"]["ids"]:
            continue
        items = ledger.visible(
            q["token"], q["project"], valid_at=q["valid_at"], known_at=q["known_at"]
        )
        for item in items:
            query = q["query"]
            if item.subject not in query:
                continue
            pv = f"{item.predicate}: {item.value}"
            full, sub, part = await scorer.scores(query, [item.text, item.subject, pv])
            masked, attr = await scorer.scores(
                query.replace(item.subject, ""), [pv, item.predicate]
            )
            row.setdefault("probes", {})[reverse[item.candidate_id]] = [
                round(x, 4) for x in [full, sub, part, masked, attr]
            ]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("split", choices=["dev", "test", "heldout", "engineering", "keys"])
    parser.add_argument("output", type=Path)
    parser.add_argument("--method", choices=["candidate", "baseline", "keys"], default="candidate")
    args = parser.parse_args()
    methods = ["raw", "v2"] if args.method == "baseline" else ["raw", "v2", args.method]
    asyncio.run(run(args.split, args.output, methods))
