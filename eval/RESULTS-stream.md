# Continuous projection traffic

Under sustained load, a failed withdrawal could wait behind every new
arrival. A PostgreSQL regression test reproduces this with just two jobs.
The graph had to catch up even though the ledger already excluded the
withdrawn evidence.

PostgreSQL now claims the earliest eligible jobs first. Each failure
returns a job to the tail, so an unavailable embedding cannot monopolize
a one-job worker. A second consecutive failure adds a one-second delay.
A generation change resets eligibility. The scheduler uses statement
timestamps, not a global commit sequence. Leases, concurrent commits and
parallel workers can change delivery order.

## Healthy service

One worker, eight jobs per call, two 10-second trials at each rate.
Each latency is measured from SQL commit to the first independent Bolt
read that observed the edge. Values are pooled nearest-rank milliseconds.

| Jobs/s | Baseline p50 | p95 | p99 | Updated p50 | p95 | p99 |
|---:|---:|---:|---:|---:|---:|---:|
| 12 | 110 | 176 | 229 | 96 | 149 | 176 |
| 28 | 111 | 173 | 212 | 107 | 161 | 180 |
| 48 | 266 | 6,696 | 9,925 | 737 | 2,006 | 2,155 |
| 80 | 677 | 15,700 | 18,001 | 4,921 | 10,370 | 10,923 |

At overload the median rose because fresh UUIDs could no longer bypass
older jobs. At 80/s the updated runs finished at 20.84 and 21.11 seconds
versus 20.56 and 19.72 before. Fairness did not raise capacity.

The [short sweep](STREAM_PROTOCOL.md) required both runs to finish the
arrival window within one batch of demand. The updated worker passed
at 36/s (6 and 3 unseen) and missed at 40/s (11 and 14 unseen). At 36/s
the pooled p50/p95/p99 were 128/204/244 ms, at 40/s 172/362/461 ms.

## One-minute check

The 10-second result overstated what the system sustained while being
observed. One additional 60-second trial per rate gave these results.
Backlog counts cover committed but unobserved snapshots at ten-second
intervals. Every scheduled insert committed by second 60.

| Jobs/s | Backlog over time | p50/p95/p99 ms | Last observation (s) |
|---:|---|---:|---:|
| 24 | 0, 0, 1, 1, 4, 0 | 128 / 204 / 237 | 59.99 |
| 28 | 2, 1, 4, 2, 5, 14 | 158 / 547 / 651 | 60.41 |
| 32 | 2, 3, 12, 21, 56, 104 | 373 / 3,347 / 3,892 | 63.97 |
| 36 | 4, 7, 17, 52, 96, 158 | 616 / 4,856 / 5,411 | 65.47 |
| 40 | 5, 17, 63, 124, 228, 345 | 1,899 / 10,821 / 11,818 | 72.08 |

The observer repeatedly fetches all project edge IDs. Its median interval
grew from 56–57 ms in the first ten seconds to 82–97 ms in the last ten.
I repeated the 36 and 40/s runs without scanning the graph until the end.
The control uses the PostgreSQL commit time of each successful receipt.
It includes batch acknowledgement and measures a different endpoint.

| Jobs/s | Unacknowledged every 10 s | Receipt p50/p95/p99 ms | Last receipt (s) |
|---:|---|---:|---:|
| 36 | 4, 4, 0, 0, 4, 0 | 105 / 128 / 152 | 59.99 |
| 40 | 4, 12, 12, 8, 8, 8 | 195 / 452 / 553 | 60.11 |

These were separate one-minute runs, one per rate. At 40/s the worker
acknowledged 2,392 of 2,400 jobs by second 60 and the remaining eight
within 106 ms. With live scans, 345 were still unseen. The scans compete
with writes and introduce detection delay. This comparison cannot
separate those effects. For this setup, 24/s with live scans and 36/s
with receipt tracking both finished the minute with no backlog.

## Rollback and withdrawal

From second 2 to 5, the driver raised an error inside each real Neo4j
write transaction just before commit. This measures rollback and retry,
without connection establishment or database restart. At second 3 a
ledger withdrawal invalidated 16 previously visible edges. The observer
continued reading the graph. Recovery below is elapsed time after second
5 until all work committed through second 5 was observed, even as new
work arrived. Withdrawal percentiles pool 32 edges from two source
transactions per case. Their p99 is the slowest observation.

| Jobs/s | Policy | Withdrawal p50/p95/p99 ms | Recovery seconds | Failed attempts |
|---:|---|---:|---:|---:|
| 28 | Original | 4,006 / 7,087 / 7,087 | 5.54, 5.36 | 229, 212 |
| 28 | Updated | 4,718 / 4,872 / 4,872 | 3.04, 2.91 | 218, 220 |
| 80 | Original | 19,643 / 20,747 / 20,747 | 17.84, 18.79 | 228, 229 |
| 80 | Updated | 2,728 / 2,941 / 2,941 | 10.71, 10.50 | 202, 202 |

At 80/s none of the updated deletion attempts ran until the rollback
window ended. At 28/s the worker retried deletions more often during the
fault (48 failed attempts per run versus 19 and 23). Per-job pacing
does not cap aggregate retries across a large backlog.

## Producer backpressure

The [admission experiment](STREAM_BACKPRESSURE.md) applies hysteresis to
new inserts only. Demand remains 800 writes in ten seconds. A separate
thread withdraws evidence on schedule. The producer pauses at 32 pending
jobs and resumes at 16, outside any database transaction. This is an
experiment for bulk ingestion. The ledger does not block an approval
or withdrawal on graph availability.

| Healthy 80/s | Open loop | Bounded producer |
|---|---:|---:|
| Peak committed inserts not yet observed | 393, 403 | 33, 33 |
| Scheduled arrival to commit p99 | 23 ms | 9,176 ms |
| Commit to observation p99 | 10,923 ms | 900 ms |
| Scheduled arrival to observation p99 | 10,927 ms | 9,852 ms |
| Inserts committed by second 10 | 800, 800 | 460, 448 |

The peak can exceed the threshold because the SQL queue and the graph
observer are sampled separately. With rollback, the bounded producer
committed only 288 and 300 inserts by second 10. Withdrawal p95 was
2,190 ms. The shorter recovery interval of 1.11 and 1.10 seconds covers
a smaller committed cohort. All 800 inserts eventually appeared in each
trial. Much of the wait moved to the producer.

## Reproduce and inspect

Ryzen 9 7945HX, Windows Python 3.12, PostgreSQL 17.6 with
`track_commit_timestamp=on` and Neo4j 5.26.12 Community in WSL.
The producer inserts four synthetic approved assertions, versions, heads
and jobs per transaction. The full approval path is measured
[separately](RESULTS-commit.md). Source withdrawals use the real ledger.
The harness reads commit times from immutable versions and source events,
then reads the PostgreSQL clock after each independent graph poll.
Observation includes query time and polling delay. Median polling gaps
were about 55–62 ms in the matched trials. Each trial checks the exact
edge set, unique edge IDs, generation markers and completed jobs.
Runs used the original code first, then the updated scheduler on the same
services. Small latency differences can reflect service warm-up.

Read saved [baseline](results/stream-base.jsonl), [updated](results/stream-fair.jsonl),
[boundary](results/stream-refine.jsonl), [minute](results/stream-soak.jsonl),
[24/s](results/stream-floor.jsonl), [lower rates](results/stream-lower.jsonl), [acknowledgement](results/stream-passive.jsonl)
and [controlled](results/stream-control.jsonl) observations offline with
`python -m eval.stream_metrics`. For fresh runs set `GM_EVAL_DATABASE_URL`,
`GM_TEST_NEO4J_URI` and `GM_TEST_NEO4J_PASSWORD` to disposable services.
The PostgreSQL role needs schema creation privileges. Run from Bash with
new output paths.

```sh
mkdir -p .local/stream-before
git archive df59887 src | tar -x -C .local/stream-before
PYTHONPATH=.local/stream-before/src python -m eval.stream base.jsonl
python -m eval.stream fair.jsonl
python -m eval.stream refine.jsonl refine
python -m eval.stream_control control.jsonl
python -m eval.stream soak.jsonl soak
python -m eval.stream lower.jsonl lower
python -m eval.stream passive.jsonl passive
python -m eval.stream floor.jsonl floor
```

References include [priority starvation](https://www.rabbitmq.com/docs/priority),
[retry pacing](https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/)
and [PostgreSQL commit timestamps](https://www.postgresql.org/docs/17/functions-info.html).
