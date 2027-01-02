# Polling through graph failures

A PostgreSQL claim used to fall back to one Neo4j transaction per item
whenever a withdrawal and an insert appeared together. Even a worker
that paused after every failed claim could send eight writes before
pausing. The built-in adapter now commits withdrawals together first,
then commits inserts separately. Both paths check marker generations.

## Rollback experiments

Use the [protocol](RETRY_PROTOCOL.md) and [stream fixture](STREAM_PROTOCOL.md).
Two runs per cell on a Ryzen 9 7945HX, Windows Python 3.12, WSL Docker,
PostgreSQL 17.6 with commit timestamps, Neo4j 5.26.12 Community,
Graphiti 0.31.2 and hash embeddings. Each run schedules 800 snapshots
in ten seconds and withdraws 16 previously visible edges with one
source transaction at second 3. Force rollback immediately before graph
commit from second 2 to 5. Test one or four threads with separate
drivers, eight jobs per claim.

The two numbers under rollbacks and peak are the individual runs.
Peak counts transactions entering rollback in a sliding 100 ms window.
Withdrawal percentiles pool 32 edges from only two source transactions.
The observer reads the graph independently over Bolt. Recovery measures
seconds after second 5 until all changes committed through then were
observed. Raw samples include the producer and observer timing.

| Claim | Workers | Wait | Rollbacks | Peak | Withdrawal p50/p95/p99 ms | Scheduled p95 ms | Recovery s |
|---|---:|---|---:|---:|---:|---:|---:|
| Original | 1 | fixed | 9, 9 | 1, 1 | 3113 / 3482 / 3567 | 3511 | 5.82, 5.0 |
| Original | 1 | immediate | 30, 55 | 2, 8 | 3672 / 8418 / 8418 | 8501 | 7.79, 6.66 |
| Original | 1 | jitter | 8, 7 | 1, 1 | 3363 / 3702 / 3811 | 3763 | 5.86, 4.1 |
| Original | 4 | fixed | 51, 47 | 10, 9 | 2908 / 3789 / 3880 | 3959 | 3.6, 3.51 |
| Original | 4 | immediate | 64, 63 | 9, 7 | 1885 / 4516 / 4613 | 5398 | 2.35, 3.49 |
| Original | 4 | jitter | 41, 34 | 11, 10 | 4247 / 5311 / 5412 | 5340 | 3.65, 3.44 |
| Split | 1 | fixed | 7, 8 | 1, 1 | 3279 / 3577 / 3577 | 3616 | 4.31, 5.39 |
| Split | 1 | immediate | 36, 33 | 3, 3 | 3301 / 3566 / 3566 | 3664 | 5.31, 5.41 |
| Split | 1 | jitter | 8, 7 | 1, 1 | 2871 / 3052 / 3052 | 3093 | 4.66, 3.77 |
| Split | 4 | fixed | 39, 31 | 3, 4 | 2148 / 4625 / 4625 | 4680 | 2.68, 2.49 |
| Split | 4 | immediate | 49, 60 | 6, 6 | 1905 / 2543 / 2543 | 2843 | 1.7, 1.9 |
| Split | 4 | jitter | 29, 28 | 4, 3 | 2878 / 2915 / 2915 | 3085 | 2.77, 2.31 |
| Split | 1 | watch | 8, 7 | 1, 1 | 2783 / 3449 / 3449 | 3492 | 4.34, 3.51 |
| Split | 4 | watch | 30, 26 | 3, 3 | 3317 / 3373 / 3373 | 3529 | 3.3, 3.12 |

The original and split matrices ran sequentially on the same services.
Each reversed its case order on the second pass. Rates refer to scheduled
demand. The original four-worker immediate runs committed their last
insert at 13.43 and 12.91 s. The withdrawal itself committed at 4.24
and 3.88 s, shortening the remaining outage seen by that job. The
scheduled column includes that producer delay.

With four workers, jitter alone reduced total rollback attempts but
still produced peaks of 11 and 10. Splitting mixed claims brought these
peaks down to 4 and 3. For split claims immediate polling recovered the
earlier cohort fastest, with withdrawal p95 of 2.543 s. The jittered
policy took 2.915 s but cut rollback attempts from 109 to 57 over both
runs. Fixed waits produced 70 rollbacks and withdrawal p95 of 4.625 s.
The tradeoff favors jitter for continuous polling when the graph is
under pressure. No global rate limit is enforced.

The first three policies used a 10 ms empty poll. The watch rows
use the actual poller, including its 250 ms idle sleep, without CLI
authentication or output. Four workers saw 56 rollbacks in total and
a peak of three in both runs. Insert p50/p95/p99 was 1946/4140/5431 ms.
One worker saw 15 rollbacks and insert latencies of 3594/5165/6035 ms.
These are failure-window runs. The CLI trades a longer idle wait for
fewer empty claims and permission checks.

## Failure boundaries

The worker only increases its delay when every item failed with a
connection, timeout or transient database error. Waiting starts after
receipts commit. A successful item resets backoff. A failed item still
uses the existing PostgreSQL retry deadline. A new generation invalidates
the old lease and clears that deadline. Polling does not bypass the
ledger's authority checks.

In a separate fault injection, Neo4j rejected a map stored as a property
on one edge. Graphiti's rollback of an already closed transaction masked
the Cypher type error. All three items previously remained pending.
The adapter now checks the underlying failure. For a type or constraint
error it retries each prepared row once, retaining its generation guard.
The two valid edges commit. After repairing the input the third edge
commits on the next poll. A connection failure never triggers that
per-row fallback. See [recovery tests](../tests/test_graph_recovery.py).

## Live restart

After projecting 16 snapshots, stop the disposable Neo4j container.
Withdraw their source and commit 32 new snapshots to PostgreSQL. After
three failed claims all 48 jobs remained pending. Start the same
container and retain the same driver. From the return of the container
start command, the first successful receipt arrived at 18.49 s and
the last at 19.94 s, including database startup. There were 248 failed job deliveries during startup. All 48
jobs completed, all 48 marker generations matched PostgreSQL, and the
graph contained exactly the 32 new edges. See the
[restart trace](results/retry-restart.json).

## Reproduction

Run `python -m eval.retry_metrics` offline on the
[original](results/retry.jsonl), [split](results/retry-mixed.jsonl)
and [watch](results/retry-watch.jsonl) samples. For fresh trials, follow
the [service setup](RESULTS-stream.md) with disposable databases.
Run the first command with 2c7740f, then use the merged code for
the remaining commands. Use fresh output names.

```sh
python -m eval.retry original.jsonl
python -m eval.retry mixed.jsonl
python -m eval.retry watch.jsonl watch
python -m eval.retry_restart
```

The last command prompts for stopping and starting the same disposable
Neo4j instance. Leave PostgreSQL running. Background reading includes
[AWS on correlated retries](https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/)
and [Neo4j transaction handling](https://neo4j.com/docs/python-manual/current/transactions/).
