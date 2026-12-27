# Reading 512 facts from a million historical snapshots

A coding session can contribute many assertions backed by the same document.
The old reader joined the full source into every snapshot row, then loaded
sources again to check provenance. With 16 assertions per 32 KiB source,
512 hits carried 16 MiB of repeated bodies in the first query alone. The
response needs the locator, fragment and digest, but never uses those bodies.

The revised reader omits the source join, loads provenance metadata per batch
and checks dependencies within the same PostgreSQL snapshot. It uses a GiST
index over both time ranges to avoid scanning deep histories.

## Results

One local reader, PostgreSQL 17.6 in WSL2, Windows 11, Ryzen 9 7945HX,
Python 3.12.0, psycopg 3.3.8 and SQLAlchemy 2.0.57. Each row measures 36
nonempty calls to `Ledger.visible` on a synthetic project, plus 12 empty
and 12 five-ID control calls. Values are milliseconds. The
[protocol](TEMPORAL_READS.md) fixes the dates, result sizes and timing
boundary. The links contain every observation, plan and source digest.

| History | Reader | Median | P95 | Empty median | Five IDs median |
| ---: | --- | ---: | ---: | ---: | ---: |
| 131,072 | [Original](results/temporal-reads-2026-12-26/baseline.json) | 358.48 | 475.61 | 12.87 | 10.75 |
| | [Batched, scalar comparisons](results/temporal-reads-2026-12-26/scalar-32.json) | 38.88 | 62.17 | 13.63 | 9.29 |
| | [Ranges without index](results/temporal-reads-2026-12-26/ranges-32.json) | 44.99 | 65.88 | 19.58 | 8.84 |
| | [Ranges with GiST](results/temporal-reads-2026-12-26/gist-32.json) | 30.99 | 46.24 | 5.39 | 8.53 |
| | [Final source with GiST](results/temporal-reads-2026-12-26/final-32.json) | 32.45 | 57.02 | 5.79 | 9.72 |
| 1,048,576 | [Original](results/temporal-reads-2026-12-26/baseline-256.json) | 375.32 | 497.71 | 53.52 | 12.25 |
| | [Batched, scalar comparisons](results/temporal-reads-2026-12-26/scalar-256.json) | 115.23 | 143.92 | 84.66 | 10.15 |
| | [Ranges without index](results/temporal-reads-2026-12-26/ranges-256.json) | 152.08 | 199.79 | 122.11 | 8.91 |
| | [Ranges with GiST](results/temporal-reads-2026-12-26/gist-256.json) | 30.27 | 47.31 | 5.28 | 8.44 |
| | [Final source with GiST](results/temporal-reads-2026-12-26/final-256.json) | 35.93 | 59.11 | 5.44 | 9.05 |

The final source includes the preview and outbox fixes. On the deeper
history the median fell by **90.4%** relative to the original reader and
**68.8%** relative to the batched scalar reader. Peak traced Python allocations
for a separate middle-slice call fell from 18.05 to 2.25 MiB. The measurement
excludes database and native driver memory. Returning a large fraction of the
project still requires space for all eligible evidence and ranking vectors.

All five sorted evidence digests matched across all variants at each scale.
Filtering by 65,536 IDs previously exceeded the PostgreSQL parameter limit.
The revised reader returned the expected 512 snapshots using one array.
[Regression tests](../tests/test_temporal_reads.py) also cover a second fetch
batch, source withdrawal, nested corrections and an existing-schema upgrade.

## Why keep the index?

In the first 32-day run, [GiST](results/temporal-reads-2026-12-26/gist.json)
lost to [scalar comparisons](results/temporal-reads-2026-12-26/stream.json)
at the call boundary, 41.25 vs 39.21 ms. [Unindexed ranges](results/temporal-reads-2026-12-26/ranges.json)
took 46.76 ms. Those plans explained a standalone SELECT. The follow-up
also measured the cursor plan and varied history depth with the same 512 hits.
The smaller result varies across runs.

On the million-row middle slice, the scalar cursor scanned the version table,
discarded 1,048,064 rows and took 84.51 ms in EXPLAIN ANALYZE. The final plan
used the range index and 512 candidate primary-key probes in 1.23 ms. Both
plans still filter on project. The expense of skipping history dominates at
this depth. The final index occupied 110.36 MiB. Running schema initialization
again on the loaded tables, including index creation, took 9.20 s. The index
also adds write work. No write-throughput gain is assumed.

Run [upgrade](../docs/usage.md#upgrade-an-existing-installation) on an existing
PostgreSQL database. The unindexed range predicate was slower than the scalar
one at both depths. These results apply to selective point reads with shared
documents. They exclude embeddings, Graphiti, OpenFGA, MCP and reranking.
See [full retrieval](RESULTS-v0.8.1.md) for a separate workload.

## Reproduction

Set `GM_TEST_DATABASE_URL` to a disposable PostgreSQL database. Use new output
names. The [runner](temporal_reads.py) creates and drops a unique schema.

```sh
python -m eval.temporal_reads indexed.json --days 256 --index
python -m eval.temporal_reads unindexed.json --days 256
```

Repeat with `--days 32`. For the scalar control, use a separate source copy
with the SQLite comparison block in `Ledger.visible` applied on both backends,
and omit `--index`. For the original reader point `PYTHONPATH` at the prior
`src` directory and invoke the same runner by file path. Its read path matches
`513932f` with the [snapshot-scoped correction](SNAPSHOT_CORRECTIONS.md) applied.
Use `39e63d4` for this reader in the current history.
That patch changes the write path. The runner records the exact runtime hashes.
