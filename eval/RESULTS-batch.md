# Neo4j transaction width under projection load

PostgreSQL already leases multiple jobs at a time. On ea01a62, 128
inserts still opened 128 graph transactions. The built-in adapter now
sends up to 16 inserts or updates per transaction. At that width the
median drain rate was 92% of the rate at 32, with half as many writes
sharing a rollback.

## Where the time went

Four drains per width, each with 128 independent snapshots and four
claims. Columns show independent medians in milliseconds, including
the first run. They need not add up. Query time includes sending
vectors and consuming marker IDs. Transaction exit includes any
buffered results, Bolt commit and driver cleanup.

| Width | SQL claim and load | Prepare | Begin | Queries | Exit | SQL ack | Total | Jobs/s |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 63.7 | 65.8 | 112.1 | 1002.0 | 1233.5 | 19.1 | 2525.9 | 50.7 |
| 2 | 59.7 | 55.0 | 56.8 | 664.7 | 643.3 | 19.3 | 1499.9 | 85.3 |
| 4 | 61.8 | 47.5 | 32.6 | 574.2 | 365.3 | 18.8 | 1125.2 | 113.9 |
| 8 | 61.4 | 44.5 | 16.5 | 553.2 | 192.4 | 18.8 | 891.0 | 143.7 |
| 16 | 59.8 | 40.4 | 9.7 | 497.7 | 120.8 | 19.2 | 745.5 | 171.7 |
| 32 | 61.6 | 41.6 | 4.9 | 487.4 | 71.3 | 19.3 | 686.9 | 186.6 |

The largest saving comes from exiting eight transactions instead of 128.
Node and edge writes use Graphiti 0.31.2 bulk operations inside the
marker transaction. The singleton arm uses the existing upsert method
on the same installation. See [phase samples](results/batch-phases.jsonl)
and the [protocol and hardware](BATCH_PROTOCOL.md).

## One minute of scheduled arrivals

One worker. The producer commits four synthetic snapshots and outbox
jobs together. Times run from PostgreSQL commit to SQL receipt after
graph commit. Backlog counts committed jobs without a receipt at ten
second intervals. The final check independently compares graph edges
and marker generations against SQL. There is no continuous graph scan
in this test.

| Path | Demand/s | Claim | Receipt p50/p95/p99 ms | Backlog | Receipts by 60 s | Last ack (s) |
|---|---:|---:|---:|---|---:|---:|
| [Single](results/batch-old.jsonl) | 48 | 8 | 4822 / 6887 / 7114 | 68,132,204,252,284,316 | 2564 | 67.08 |
| [Bulk](results/batch-new.jsonl) | 48 | 8 | 56 / 72 / 111 | 4,0,0,0,0,0 | 2880 | 59.98 |
| [Bulk](results/batch-mid.jsonl) | 96 | 8 | 131 / 787 / 845 | 12,8,12,64,80,20 | 5740 | 60.14 |
| [Bulk](results/batch-high.jsonl) | 120 | 8 | 2310 / 3088 / 3149 | 92,172,276,284,308,368 | 6828 | 63.21 |
| [Bulk](results/batch-wide.jsonl) | 120 | 16 | 99 / 166 / 211 | 8,12,12,8,12,16 | 7184 | 60.10 |

At 48/s, bulk acknowledged all 2,880 jobs during the minute. With
eight-job claims it missed the one-claim backlog target at 96/s and
120/s. At 120/s four arrivals also committed after the minute. Raising
the claim to 16 let the worker acknowledge 7,184 of 7,200 jobs by
second 60 (119.7/s), with the last 16 acknowledged within 99 ms.
Each setting ran once on the same services in the reproduction order
below. Cache state and background load can vary. These are operating
points for this producer and hash embedder, not a long-run capacity
estimate for model inference or the approval API.

## Concurrent withdrawal during rollback

In two ten-second runs per path, inject a rollback after graph writes
from second 2 to 5. Withdraw one shared source at second 3 while 80
new snapshots/s arrive. These latencies end at an independent Bolt
read. Each row pools 1,600 inserts and 32 removed edges from two
withdrawals. Recovery measures time after second 5 until all jobs
committed through that point are observed. Failed job counts include
all members of a rolled-back transaction.

| Path | Insert p50/p95/p99 ms | Withdrawal p50/p95/p99 ms | Recovery s | Failed jobs |
|---|---:|---:|---:|---:|
| Single | 9018 / 13578 / 14061 | 2522 / 2619 / 2677 | 10.18, 10.83 | 212, 220 |
| Bulk | 2046 / 4785 / 5572 | 3554 / 4020 / 4020 | 3.76, 3.26 | 380, 396 |
| [Bulk with pause](results/batch-paced.jsonl) | 2678 / 4246 / 5746 | 2718 / 2969 / 2969 | 3.97, 2.82 | 76, 80 |

Bulk recovered the older cohort sooner, but withdrawal p95 regressed.
It reached the deletions during rollback and recorded 32 failed deletion
attempts per run. The singleton worker first reached them after recovery.
A [polling example](batch_backoff.py) waits 250 ms outside transactions
after a wholly failed call. It avoided failed deletions here, though
withdrawal p95 still exceeded the singleton result by 350 ms. The
one-shot CLI has no polling delay. Rollbacks exercise retry and replay,
without a server restart.

## Reproduction

Run `python -m eval.batch_metrics` offline. For fresh runs use the
[stream setup](RESULTS-stream.md) with disposable services and new
filenames. Use ea01a62 for the first command, then the merged code.

```sh
python -c "import asyncio; from eval.stream import run; f=open('old.jsonl','x'); asyncio.run(run(f,[(48,False)],60,True)); asyncio.run(run(f,[(80,True)]))"
python -m eval.batch phases.jsonl
python -c "import asyncio; from eval.stream import run; f=open('new.jsonl','x'); asyncio.run(run(f,[(48,False)],60,True)); asyncio.run(run(f,[(80,True)]))"
python -c "import asyncio; from eval.stream import run; asyncio.run(run(open('high.jsonl','x'),[(120,False)],60,True))"
python -m eval.batch_backoff paced.jsonl
python -c "import asyncio; from eval.stream import run; asyncio.run(run(open('mid.jsonl','x'),[(96,False)],60,True))"
python -c "import asyncio; from eval import stream; stream.CLAIM_SIZE=16; asyncio.run(stream.run(open('wide.jsonl','x'),[(120,False)],60,True))"
```

Neo4j documents [batch writes](https://neo4j.com/docs/python-manual/current/performance/)
and [concurrent lock acquisition](https://neo4j.com/docs/operations-manual/current/database-internals/concurrent-data-access/).
