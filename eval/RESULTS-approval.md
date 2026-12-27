# Where correction time goes

[Issue #7](https://github.com/LE0-Lin/governed-memory/issues/7) concerns
approval of a replacement that retires an input snapshot. All reviewers
operate on different roots in the same project. Each commits a full
replacement. Every descendant is active when the correction starts.

The [protocol](CASCADE_PROTOCOL.md) separates client queueing from work
under the project lock. The [driver](approval_cost.py) preloads a synthetic
ledger and checks committed state outside the timer. No graph worker,
external authorization service or model runs in the timed path.

## Initial diagnosis

On 87c70a0 with eight clients, median hold time was 40.8 ms without
descendants and 412.5 ms with 32 direct descendants. Invalidation alone
took 369.2 ms in the latter case. The other median costs were 18.1 ms for
the rest of history replacement, 18.5 ms for checks and other work and
3.5 ms for commit. Medians need not add up exactly.

The 32-child case issued 387 cursor calls within invalidation. Of these,
97 wrote audit and lineage data, 96 read candidates and support mappings,
64 read versions, 64 updated heads and graph jobs, 34 read dependency
links and 32 changed states. Eight direct descendants needed 99 calls.
A chain of eight needed 106. Traversal depth explained seven additional
queries. Replacing the graph walk alone would leave the repeated per-child
work intact.

## Change

Keep the exclusive project lock through commit. Compute the same exact
closure, including the self-invalidation check, before changing any child.
PostgreSQL changes eligible rows with one conditional
[UPDATE RETURNING](https://www.postgresql.org/docs/17/sql-update.html).
The returned state and revision drive the immutable audit records.
SQLite retains its conditional per-row transitions.

Read parent IDs and owned snapshot IDs in batches. Build one lineage
event per transition and flush events before their deliveries. Advance
heads and reopen jobs in groups with one changed assertion per fact per
group. This preserves repeated head increments when two historical
assertions of a fact both lose their input. The marker generation advances
per queued snapshot. Missing jobs start at zero. The
[boundary tests](../tests/test_cascade_batches.py) cover a diamond, two
revisions of one fact, pending proposals, missing jobs and rollback after
queue updates.

In the [first batch run](results/approval/batch.jsonl), eight-client
wide32 hold time fell to 57.3 ms. The final implementation also shares the
job update between single writes, cascades and rebuilds. The comparisons
below use fresh paired trials against that final version.

## Paired results

Windows client on a Ryzen 9 7945HX, Python 3.12.0, SQLAlchemy 2.0.57,
psycopg 3.3.8 and PostgreSQL 17.6 in Docker on WSL2 over localhost.
Each row compares 87c70a0 with a02f58a. Three passes per cell, eight
commits per pass. TPS is the median of the three rates. P95 uses nearest
rank over all 24 calls. With eight clients each pass is a simultaneous
burst of eight requests. These are short bursts, not steady-state rates.

Times are milliseconds. Wait includes the advisory lock call and its
round trip. Hold is estimated from the return of that call through the
return of driver commit. Invalidation is a subset of hold. SQL counts
refer to cursor calls during invalidation and include any automatic flush
at phase entry. A driver batch may send several rows per call.

| Descendants | Clients | TPS | P95 | Median wait | Median hold | Median invalidation | SQL |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| None | 1 | 28.79 → 27.74 | 39.9 → 50.8 | 0.97 → 1.12 | 32.24 → 35.26 | 1.5 → 1.67 | 2 → 2 |
| None | 4 | 24.93 → 24.7 | 173.3 → 175.6 | 107.21 → 103.31 | 39.06 → 37.71 | 1.65 → 1.72 | 2 → 2 |
| None | 8 | 24.64 → 23.01 | 322.2 → 346.8 | 145.34 → 151.32 | 39.95 → 43.64 | 1.71 → 1.7 | 2 → 2 |
| 8 direct | 1 | 8.35 → 18.21 | 146.1 → 72.3 | 1.02 → 1.03 | 117.15 → 48.14 | 84.25 → 15.13 | 99 → 13 |
| 8 direct | 4 | 7.41 → 17.61 | 642.7 → 235.3 | 364.49 → 146.17 | 125.99 → 53.49 | 91.16 → 16.22 | 99 → 13 |
| 8 direct | 8 | 7.28 → 18.41 | 1098.6 → 433.9 | 457.15 → 185.79 | 132.37 → 54.37 | 95.81 → 15.65 | 99 → 13 |
| 8 deep | 1 | 5.75 → 15.3 | 206.9 → 80.1 | 1.3 → 1.17 | 161.05 → 62.58 | 112.91 → 23.66 | 106 → 20 |
| 8 deep | 4 | 6.46 → 14.49 | 679.6 → 298.6 | 444.13 → 171.26 | 150.03 → 63.79 | 110.65 → 24.72 | 106 → 20 |
| 8 deep | 8 | 6.65 → 14.47 | 1203 → 551.5 | 527.81 → 227.19 | 146.62 → 65.75 | 103.19 → 24.09 | 106 → 20 |
| 32 direct | 1 | 2.4 → 15.58 | 443.3 → 75.9 | 1.11 → 1.08 | 400.25 → 61.39 | 366.47 → 23.94 | 387 → 13 |
| 32 direct | 4 | 2.72 → 15.19 | 1703.6 → 279.1 | 1063.98 → 174.69 | 365.81 → 63.07 | 329.67 → 24.27 | 387 → 13 |
| 32 direct | 8 | 2.62 → 15.71 | 3047 → 508.1 | 1455.54 → 216.83 | 372.63 → 62 | 334.29 → 23.47 | 387 → 13 |

Both fan-outs met the protocol at all three client counts. With eight
clients and 32 direct descendants throughput rose about sixfold. The
invalidation phase dropped from 334.29 to 23.47 ms. History work outside
that phase was 15.95 → 16.89 ms, checks and other work 17.15 → 17.66 ms
and commit 3.46 → 3.07 ms. Keeping the same project lock still lets
other reviewers start much sooner.

The control with no descendants ran slower at all three concurrency levels.
At eight clients throughput fell 6.6% and P95 increased by 24.6 ms.
There were still two SQL calls during that phase. The short runs do not
isolate the cause. The result supports batching cascades, not a general
speedup for approvals.

The 13-call result applies to these small direct fan-outs. Depth, repeated
fact IDs, driver batch sizes and missing projection jobs can all add calls.
State and lineage data still grow with the number of descendants.
A separate correctness test crosses the 1,024-ID array parameter threshold.

## Replay

Use a disposable GM_EVAL_DATABASE_URL and run from the repository root
with the locked development dependencies. The paired runner imports each
ledger from its own source tree and checks the loaded path. The metrics
command reads the [archived traces](results/approval/) without a database.
Use fresh paths for new runs.

```sh
python -m eval.approval_metrics
python -m eval.approval_cost current.jsonl
mkdir -p .local/cascade-old
git archive 87c70a0 src | tar -x -C .local/cascade-old
python -m eval.approval_pair .local/cascade-old/src src .local/approval-pair
python -c "from pathlib import Path; from eval.approval_metrics import summarize; print(list(summarize(Path('.local/approval-pair/after.jsonl'))))"
```

Set GM_TEST_DATABASE_URL to exercise the PostgreSQL boundary tests.

```sh
python -m pytest -q tests/test_cascade_batches.py tests/test_snapshot_corrections.py tests/test_support_dependencies.py
```
