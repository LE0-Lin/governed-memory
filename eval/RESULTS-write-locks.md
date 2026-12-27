# PostgreSQL project lock contention

[Issue #5](https://github.com/LE0-Lin/governed-memory/issues/5) started
with a scaling failure on 0be4328. Independent proposals in one project
fell from 94.4 calls/s with one client to 89.9 with eight. Eight projects
reached 221.4 calls/s with the same eight clients. The observer saw an
average of 6.49 waiting advisory locks in the first eight-client run and
none in the second. Only the project lock was taken on the original
proposal path. See the [protocol](WRITE_LOCKS.md) and [raw calls](results/write-locks/).

## What changed

PostgreSQL supports [shared and exclusive transaction locks](https://www.postgresql.org/docs/17/functions-admin.html#FUNCTIONS-ADVISORY-LOCKS).
Single proposals share the project key, then lock one source before
reading it. A candidate ID includes its source ID. A second writer
therefore cannot race the first insert for either ID. Source creation,
candidate staging and audit records still commit together. Even different
fragments of one source serialize. Decisions and withdrawals exclude
all staging while they validate and update the dependency graph.

The old extra fact lock and refresh came after the exclusive project
lock and the initial candidate read. Since every decision already
acquires exclusive access before that read, another decision cannot
change the candidate in between. The reviewed head and revision checks
remain necessary across transactions. The [interleaving tests](../tests/test_writer_locks.py)
pause a transaction before commit, test conflicting operations on separate
connections, race two approvals and exercise rollback. The
[grant test](../tests/test_transaction_boundaries.py) revokes access while
a proposal or approval is queued.

## Development runs

Each row uses 8 clients. Numbers are calls/s and P95 ms. Source revisions
refer to the ledger used with the same driver. Results include all measured variants.

| Revision | Independent | Duplicate | Mixed | Sharded |
| --- | ---: | ---: | ---: | ---: |
| 0be4328 baseline | 89.9 / 113.5 | 155.7 / 62.0 | 67.7 / 141.8 | 221.4 / 45.2 |
| 7da857c shared project and source lock | 193.0 / 52.9 | 179.6 / 54.7 | 79.1 / 175.8 | 173.0 / 60.0 |
| 12f6ee6 combined identity lookup | 206.8 / 48.5 | 189.0 / 48.7 | 87.3 / 129.6 | 195.7 / 57.1 |
| 714728a remove redundant fact lock | 215.3 / 47.0 | 225.9 / 38.7 | 91.4 / 160.7 | 218.8 / 52.5 |
| c9ece44 read and lock approval source with candidate | 199.3 / 49.2 | 205.9 / 43.7 | 92.7 / 120.0 | 202.9 / 65.5 |

The first implementation added a round trip per proposal. Combining the
identity lookups compensates for that cost. The sharded control also
varied across runs. We used a fresh paired comparison to check the final
implementation, without selecting another variant on those results.

## Paired confirmation

Windows client, Ryzen 9 7945HX, Python 3.12.0, SQLAlchemy 2.0.57,
psycopg 3.3.8, PostgreSQL 17.6 in Docker on WSL2 via localhost, READ
COMMITTED, fsync and synchronous_commit on. Each cell pools 192 calls
for nearest-rank percentiles. TPS is the median of three runs. Waiters
are mean sampled ungranted advisory locks. They include both project
and source locks after the change. Duplicate calls include idempotent
returns. These rates describe short ledger requests on one host.

Each cell shows baseline → combined. Latencies are in milliseconds.

| Workload | Clients | TPS | P50 | P95 | P99 | Waiters |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| duplicate | 1 | 126.5 → 123.6 | 7.7 → 7.9 | 9.2 → 9.5 | 14.3 → 14.0 | 0 → 0 |
| duplicate | 4 | 151.0 → 222.3 | 25.5 → 17.3 | 35.6 → 21.3 | 49.3 → 62.5 | 2.67 → 2.09 |
| duplicate | 8 | 133.5 → 180.4 | 58.0 → 41.2 | 78.4 → 52.1 | 86.5 → 75.8 | 6.41 → 5.66 |
| independent | 1 | 84.8 → 78.4 | 11.4 → 12.9 | 13.7 → 16.0 | 18.0 → 19.0 | 0 → 0 |
| independent | 4 | 89.9 → 191.6 | 43.8 → 19.9 | 52.4 → 25.8 | 58.3 → 29.4 | 2.75 → 0 |
| independent | 8 | 74.9 → 184.5 | 104.9 → 41.5 | 142.7 → 53.6 | 154.1 → 61.2 | 6.48 → 0 |
| mixed | 1 | 63.4 → 66.7 | 13.0 → 12.8 | 30.1 → 26.5 | 35.6 → 34.9 | 0 → 0 |
| mixed | 4 | 61.5 → 93.1 | 62.1 → 39.6 | 82.3 → 74.4 | 99.1 → 90.2 | 2.83 → 1.76 |
| mixed | 8 | 63.8 → 89.4 | 122.8 → 82.9 | 174.0 → 138.0 | 187.0 → 168.5 | 6.55 → 4.96 |
| sharded | 1 | 72.9 → 77.2 | 13.4 → 12.6 | 15.5 → 14.6 | 18.3 → 20.0 | 0 → 0 |
| sharded | 4 | 186.5 → 190.7 | 21.0 → 20.4 | 28.2 → 27.3 | 31.5 → 30.4 | 0 → 0 |
| sharded | 8 | 187.3 → 185.5 | 41.1 → 39.9 | 54.5 → 58.3 | 61.1 → 69.9 | 0 → 0 |

With eight clients, independent throughput reached 2.46 times baseline
and approached the sharded control. Sampled waits disappeared on this
path. Mixed writes still queued behind exclusive approvals. Four clients
already saturated independent throughput on this setup.

There is a cost at low contention. Single-client independent throughput
fell 7.5%. P99 rose on four-client duplicates and eight-client sharded
writes. Each P99 depends on the two slowest samples. The results support
narrowing single-proposal locks for concurrent agents, with no claim of
faster sequential imports or parallel approvals.

## Reproduction

Use a disposable PostgreSQL database via GM_EVAL_DATABASE_URL, the locked
development environment and the repository root. The benchmark creates
and drops only its own schemas. The paired runner alternates fresh
processes and checks the imported ledger path. Use an empty output path.
The metrics command reads the archived JSONL without connecting to SQL.

```sh
python -m eval.write_lock_metrics
python -m eval.write_locks current.jsonl
mkdir -p .local/locks-base
git archive 0be4328 src | tar -x -C .local/locks-base
python -m eval.write_lock_pair .local/locks-base/src src .local/paired
python -c "from pathlib import Path; from eval.write_lock_metrics import summarize; print(list(summarize(Path('.local/paired/after.jsonl'))))"
```

Set GM_TEST_DATABASE_URL to run the concurrency tests with PostgreSQL.

```sh
python -m pytest -q tests/test_writer_locks.py tests/test_transaction_boundaries.py -k postgres
```
