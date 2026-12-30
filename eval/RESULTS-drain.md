# Concurrent PostgreSQL to Neo4j delivery

Four workers on da267c6 delivered the same 32 deletions 128 times
in the median run. They all read the head of the queue before any worker
could acknowledge it. Stable edge IDs protected the final graph, but
the repeated work made the queue slower to drain.

## Throughput

Median unique jobs/s across five fresh projects per cell, after a
single-worker warm-up for each variant. Every project had 32 approved
edges from one source. Each worker polled eight jobs at a time. Timings
include empty polls and SQL receipts. They exclude opening connections,
approval and withdrawal. See the [protocol](DRAIN_PROTOCOL.md).

| Action | Workers | Original | Claims and batch receipts | Plus batched deletion |
|---|---:|---:|---:|---:|
| Insert | 1 | 29.37 | 37.56 | 40.45 |
| Insert | 2 | 19.67 | 49.76 | 59.25 |
| Insert | 4 | 14.52 | 55.97 | 59.22 |
| Delete | 1 | 45.34 | 67.21 | 225.15 |
| Delete | 2 | 41.12 | 105.94 | 239.41 |
| Delete | 4 | 30.05 | 98.16 | 191.99 |

Both concurrent original configurations together produced 1,258 excess
deliveries across 20 measured phases. Neither updated run had excess
deliveries or failed attempts. Every run checked the final edge UUIDs,
marker generations and empty ledger queue. Variants ran sequentially
on the same services. Insertion code did not change between the last
two columns, so the difference there reflects run variability. Two
workers were enough for these small batches.

## Historical backlog

A [separate scale check](drain_backlog.py) seeded 256 assertions with
100 versions each, one synthetic relationship per version and generation
zero markers. Withdrawing the source queued all 25,600 deletions through
the ledger. The worker limit was 100. The final check required zero
remaining edges, all 25,600 markers at generation one and no pending jobs.

| Workers | Drain seconds | Jobs/s | Withdrawal return to verification |
|---:|---:|---:|---:|
| 1 | 30.19 | 848 | 31.06 s |
| 4 | 13.71 | 1,868 | 14.71 s |

One run each. The latter interval includes worker startup and final reads.
Both delivered each job once. The graph seed used disjoint endpoints and
no embeddings. This exercises deletion throughput only.

## Recovery

A worker now commits a short PostgreSQL claim before reading evidence.
It acknowledges the batch only after graph operations finish. A crash
between these commits can replay graph operations after the 60-second
lease. A replacement generation becomes immediately eligible. Claim
tokens prevent delayed acknowledgements from completing reclaimed work.
Generation markers survive edge deletion. PostgreSQL tests exercise
locked rows, expired leases, stale receipts, failed attempts, rebuilds
and upgrades. Neo4j tests replay an unacknowledged deletion batch and
verify a newer graph generation survives an older batch.

## Reproduce

Ryzen 9 7945HX, Windows Python 3.12, PostgreSQL 17.6 and Neo4j 5.26.12
Community under WSL over localhost. Use `python -m eval.drain_metrics`
to inspect the [original](results/drain-base.jsonl), [claim](results/drain-claim.jsonl)
and [batch](results/drain-batch.jsonl) observations. The [backlog results](results/drain-backlog.jsonl)
include per-worker counts. For live runs set `GM_EVAL_DATABASE_URL`,
`GM_TEST_NEO4J_URI` and `GM_TEST_NEO4J_PASSWORD` to disposable services.
The PostgreSQL role needs schema creation privileges. Use fresh paths.

```sh
for rev in da267c6 bbf2c0d
do
    mkdir -p ".local/drain-$rev"
    git archive "$rev" src | tar -x -C ".local/drain-$rev"
    PYTHONPATH=".local/drain-$rev/src" python -m eval.drain "$rev.jsonl"
done
python -m eval.drain batch.jsonl
python -m eval.drain_backlog backlog.jsonl
```

Design references include PostgreSQL [row locking](https://www.postgresql.org/docs/17/sql-select.html#SQL-FOR-UPDATE-SHARE),
[visibility timeouts](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-visibility-timeout.html)
and Neo4j [batching](https://neo4j.com/docs/python-manual/current/performance/).
