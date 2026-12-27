# Does native ranking help on precomputed embeddings?

On the tested CPU, selecting the native path increased elapsed time at both
sizes. All 40 paired calls returned the same complete ID order.

| Documents | Python median | Rust median |
| ---: | ---: | ---: |
| 64 | 1.82 ms | 3.97 ms |
| 512 | 18.10 ms | 44.65 ms |

The [runner](ranking_kernel.py) exercises `hybrid_rank` with deterministic
documents and normalized synthetic 384-dimensional vectors padded to 1,024.
Each backend sees identical Python lists. One warm-up per backend precedes
20 alternating pairs per size. Timing includes tokenization, allocation,
BM25, cosine and reciprocal rank fusion. See [all pairs and binary hash](results/ranking-kernel-2026-12-26.json).

The Python path uses NumPy. The native path converts the NumPy matrix back
to nested lists for PyO3 and copies them into Rust vectors. That boundary is
a candidate for profiling. This comparison does not isolate its cost or
measure semantic chunking, embedding inference, a cross-encoder or MCP.

The run used one caller on a Ryzen 9 7945HX in a local WSL2 Linux container
with Python 3.12.16 and NumPy 2.5.4. The native extension came from the
cached core image `42f8a1403f3f`. The Python source came from this checkout.
The Rust source is unchanged since the v0.7 build.

With the native extra installed, run from the repository root.

```sh
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 python -m eval.ranking_kernel
```

For a CPU deployment with small candidate pools, compare
`MEMORY_RANKING_BACKEND=python` with `rust` under the actual workload before
selecting a backend. The earlier full-path retrieval studies used the same
backend in both arms and cannot attribute any speedup to Rust.
