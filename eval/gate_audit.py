"""Find negative witnesses that dominate missed gold facts on all three v2 features."""

import argparse
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

from eval.check_gate_transfer import read
from eval.controlled_run import database
from eval.gate_transfer import ROOT, cases, setup
from governed_memory.embedding import content_words
from governed_memory.local_models import MiniLMReranker
from governed_memory.relevance import calibrated_policy


def features(pair):
    full, subject, pv = pair["scores"]
    return full, max(subject, pv), full - subject


def conflicts(rows):
    """Any monotone rule accepting the gold must also accept these negative pairs."""
    empty = [
        (row["index"], p)
        for row in rows
        if not row["gold"] and not row["ids"]
        for p in row["pairs"]
    ]
    result = []
    for row in rows:
        for pair in row["pairs"]:
            if pair["id"] not in row["gold"] or pair["id"] in row["ids"]:
                continue
            target = features(pair)
            witnesses = [
                [i, p["id"]]
                for i, p in empty
                if all(a >= b for a, b in zip(features(p), target, strict=True))
            ]
            result.append(dict(index=row["index"], target=pair["id"], witnesses=witnesses))
    return result


async def audit(split, model):
    policy = calibrated_policy(model)
    file = "keys-keys" if split == "keys" else split
    baseline = read(ROOT / "results" / "gate-transfer" / f"{file}.jsonl")
    rows = []
    with database() as engine:
        ledger, queries, aliases = setup(engine, split)
        reverse = {v: k for k, v in aliases.items()}
        for q, prior in zip(queries, baseline, strict=True):
            items = ledger.visible(
                q["token"], q["project"], valid_at=q["valid_at"], known_at=q["known_at"]
            )
            query = q["query"]
            assert len(items) <= 50 and prior["gold"] == q["gold"]
            texts = list(
                dict.fromkeys(
                    text for e in items for text in (e.text, e.subject, f"{e.predicate}: {e.value}")
                )
            )
            scores = dict(zip(texts, await model.scores(query, texts), strict=True))
            pairs = []
            accepted = []
            for item in items:
                assert policy.is_structured_fact(item)
                assert set(content_words(query)) - set(content_words(item.subject))
                full, sub, pv = (
                    scores[item.text],
                    scores[item.subject],
                    scores[f"{item.predicate}: {item.value}"],
                )
                alias = reverse[item.candidate_id]
                if policy.accepts(query, item, full, subject_score=sub, pv_score=pv):
                    accepted.append((full, alias))
                pairs.append(dict(id=alias, scores=[full, sub, pv]))
            ids = [alias for _, alias in sorted(accepted, reverse=True)]
            assert ids == prior["v2"]["ids"], (split, prior["index"], ids, prior["v2"])
            assert set(prior["raw"]["ids"]) == {p["id"] for p in pairs}
            rows.append(dict(index=prior["index"], gold=q["gold"], ids=ids, pairs=pairs))
    return rows


def explain(split, rows):
    """Reconstruct the labeled query and verify each decision without loading weights."""
    from governed_memory.local_models import RERANKING_MODEL, RERANKING_REVISION

    policy = calibrated_policy(
        SimpleNamespace(
            metadata={
                "model": RERANKING_MODEL,
                "revision": RERANKING_REVISION,
                "scores": "raw logits",
            }
        )
    )
    examples = [(g["documents"], q) for g in cases(split)["groups"] for q in g["queries"]]
    reasons = {}
    for i, (row, (docs, q)) in enumerate(zip(rows, examples, strict=True)):
        assert i == row["index"] and q["gold"] == row["gold"]
        scores = {pair["id"]: pair["scores"] for pair in row["pairs"]}
        assert set(scores) == {d["id"] for d in docs}
        for doc in docs:
            item = SimpleNamespace(**doc, text="{subject} | {predicate}: {value}".format(**doc))
            assert policy.is_structured_fact(item)
            assert set(content_words(q["query"])) - set(content_words(item.subject))
            full, subject, pv = scores[item.id]
            reason = policy.rejection_reason(
                q["query"], item, full, subject_score=subject, pv_score=pv
            )
            assert (reason is None) == (item.id in row["ids"])
            reasons[i, item.id] = reason
    for miss in conflicts(rows):
        yield dict(split=split, **miss, reason=reasons[miss["index"], miss["target"]])


def inspect_saved(directory):
    for split in ("dev", "test", "keys"):
        rows = read(directory / f"audit-{split}.jsonl")
        for item in explain(split, rows):
            print(json.dumps(item))


async def main(directory):
    model = MiniLMReranker(os.environ.get("MEMORY_MODEL_CACHE"))
    for name in ["dev", "test", "keys"]:
        rows = await audit(name, model)
        missed = conflicts(rows)
        print(name, len(missed), "missed,", sum(bool(r["witnesses"]) for r in missed), "dominated")
        with (directory / f"audit-{name}.jsonl").open("x", encoding="utf8", newline="\n") as out:
            for row in rows:
                print(json.dumps(row), file=out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--rescore", type=Path, help="Write fresh pinned-model scores to a new directory"
    )
    args = parser.parse_args()
    if args.rescore:
        args.rescore.mkdir()
        asyncio.run(main(args.rescore))
    else:
        inspect_saved(ROOT / "results/gate-transfer")
