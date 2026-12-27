"""Compare the shipped hybrid_rank paths on identical precomputed vectors.

Single caller, one BLAS thread. Include tokenization, list/array conversion,
BM25, cosine and fusion. Exclude model inference, storage and reranking.
Warm both paths once per size, then alternate order across 20 pairs. Keep
mismatches and all times. Synthetic scores do not measure semantic quality.
"""

import asyncio
import hashlib
import json
import platform
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

import numpy as np

from governed_memory.native import kernels
from governed_memory.retrieval import hybrid_rank


async def sample(size):
    rng = np.random.default_rng(81112 + size)
    vectors = rng.normal(size=(size + 1, 384))
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    data = np.pad(vectors, ((0, 0), (0, 640))).tolist()
    corpus = [
        SimpleNamespace(
            id=f"document-{i}",
            text=f"service {i} | database: {rng.choice(['sqlite', 'postgres', 'mysql'])} "
            f"snapshot policy {i % 7} region {i % 11}",
        )
        for i in range(size)
    ]

    class Precomputed:
        async def create_batch(self, texts):
            return data[:-1]

        async def create(self, query):
            return data[-1]

    embedder = Precomputed()
    pairs = []
    for i in range(21):
        order = ("python", "rust") if i % 2 else ("rust", "python")
        ids, elapsed = {}, {}
        for backend in order:
            start = perf_counter()
            rows = await hybrid_rank(
                "postgres snapshot policy", corpus, embedder, ranking_backend=backend
            )
            elapsed[backend] = round((perf_counter() - start) * 1000, 4)
            ids[backend] = [row.id for row in rows]
        if i:
            pairs.append({**elapsed, "equal": ids["python"] == ids["rust"]})
    return {
        "size": size,
        "median_ms": {b: float(np.median([p[b] for p in pairs])) for b in order},
        "pairs": pairs,
    }


async def main():
    result = {
        "python": platform.python_version(),
        "numpy": np.__version__,
        "native_sha256": hashlib.sha256(Path(kernels("rust").__file__).read_bytes()).hexdigest(),
        "samples": [await sample(size) for size in (64, 512)],
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
