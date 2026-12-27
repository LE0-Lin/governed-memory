"""Paired local retrieval study. See READER_PROTOCOL.md for the frozen design."""

import argparse
import asyncio
import json
import os
from pathlib import Path
from time import perf_counter, process_time

import psutil

from eval.controlled_run import database
from eval.gate_transfer import setup
from governed_memory.embedding_cache import DocumentEmbeddingCache
from governed_memory.local_models import MiniLMEmbedder, MiniLMReranker
from governed_memory.relevance import calibrated_policy
from governed_memory.rerank_cache import RerankScoreCache
from governed_memory.retrieval import Retriever


def peak(process):
    if os.name == "nt":
        return process.memory_info().peak_wset
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (
        1 if os.uname().sysname == "Darwin" else 1024
    )


async def run(split, arm, out, margin):
    process = psutil.Process()
    root = os.environ.get("MEMORY_MODEL_CACHE")
    start = perf_counter()
    embedder = MiniLMEmbedder(root)
    scorer = MiniLMReranker(root)
    reader = None
    if arm != "v2":
        from governed_memory.reader import AnswerabilityReader

        class Probe(AnswerabilityReader):
            async def recover(self, query, items, policy, *, cache=None, project=None):
                return await super().recover(
                    query, items, policy, cache=cache if arm == "cached" else None, project=project
                )

            async def margins(self, query, items):
                self.last = await super().margins(query, items)
                return self.last

        reader = Probe(root, margin=margin, contrast=arm in ("contrast", "cached"))
    header = dict(
        arm=arm,
        split=split,
        margin=margin,
        load_s=round(perf_counter() - start, 3),
        loaded_rss=process.memory_info().rss,
    )
    with database() as engine, out.open("x", encoding="utf-8", newline="\n") as stream:
        assert engine.dialect.name == "sqlite"
        ledger, queries, aliases = setup(engine, split)
        reverse = {v: k for k, v in aliases.items()}
        service = Retriever(
            ledger,
            embedder=embedder,
            reranker=scorer,
            relevance_policy=calibrated_policy(scorer),
            document_cache=DocumentEmbeddingCache(),
            rerank_cache=RerankScoreCache(),
            **({"reader": reader} if reader else {}),
        )
        for replay in range(2 if split == "reader-test" else 1):
            hits = empty = wrong = 0
            for i, q in enumerate(queries):
                if reader:
                    reader.last = []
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
                ms = (perf_counter() - start) * 1000
                cpu_ms = (process_time() - cpu) * 1000
                ids = [e["candidate_id"] for e in result["evidence"]]
                assert set(ids) <= set(q["eligible_ids"])
                names = [reverse[x] for x in ids]
                gold = q["gold"]
                hits += int(bool(gold) and set(gold) <= set(names))
                empty += int(not gold and not names)
                wrong += len(set(names) - set(gold))
                row = dict(
                    index=i,
                    replay=replay,
                    project=q["project"],
                    kind=q.get("kind"),
                    gold=gold,
                    ids=names,
                    ms=round(ms, 3),
                    cpu=round(cpu_ms, 3),
                    peak=peak(process),
                    probes=[
                        [reverse[e.candidate_id], score, control]
                        for e, score, control in reader.last
                    ]
                    if reader
                    else [],
                )
                if i == 0 and replay == 0:
                    row["run"] = header
                print(json.dumps(row, allow_nan=False), file=stream, flush=True)
            print(split, arm, replay, hits, empty, wrong, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("split")
    parser.add_argument("arm", choices=["v2", "reader", "contrast", "cached"])
    parser.add_argument("output", type=Path)
    parser.add_argument("--margin", type=int, default=0)
    args = parser.parse_args()
    asyncio.run(run(args.split, args.arm, args.output, args.margin))
