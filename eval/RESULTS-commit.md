# What holds the project lock during a correction?

The previous [reverse index replay](RESULTS-reverse.md) left old versions
without projection jobs. That matters. A full-history correction on
2f20e9d took 952 ms with existing jobs and 3,587 ms when the worker queue
needed repair. Both runs targeted the same 25,633 distinct snapshots.

## Through commit

PostgreSQL 17.6, 100,000 edges, 16 closed slices and 272 descendants.
Medians of five calls per cell in ms. Each pair shows 2f20e9d → updated.
The [protocol](COMMIT_PROTOCOL.md) uses fresh schemas and rotates cases.

| Versions per direct child | Prior jobs | Approval | Project lock | Driver commit |
|---:|---|---:|---:|---:|
| 1 | Present | 277.45 → 205.50 | 275.50 → 204.08 | 5.10 → 6.41 |
| 10 | Present | 351.06 → 226.83 | 349.10 → 225.15 | 5.04 → 5.67 |
| 100 | Present | 951.68 → 616.77 | 949.76 → 615.28 | 9.57 → 9.24 |
| 100 | Gaps | 3587.34 → 645.71 | 3585.33 → 644.40 | 3.00 → 4.59 |

Approval starts at `decide` and ends after SQL commit. It excludes
proposal staging and asynchronous graph and lineage delivery. The lock
interval starts when the advisory lock call returns and ends when the
driver returns from commit. This single-writer test measures occupancy.
The individual intervals overlap. The client queue timer excludes ORM
inserts deferred until a later flush in the original path.

## Where the writes went

The old code loaded version IDs into Python, sent them back to PostgreSQL
and created ORM objects for missing rows. The new path updates jobs by
joining versions and repairs missing jobs with INSERT SELECT under the
same project lock. It batches the 16 direct slice closures and loads
lineage inputs together. Each closure retains a separate event.

| 100 versions | Rows | Calls before → after | Server ms before → after | WAL bytes before → after |
|---|---:|---:|---:|---:|
| Graph jobs, present | 25,633 | 19 → 5 | 135.89 → 131.99 | 7,431,541 → 7,411,090 |
| Graph jobs, gaps | 25,633 | 25,379 → 21 | 709.92 → 184.14 | 7,231,224 → 7,227,144 |
| Audit, present | 274 | 274 → 274 | 7.40 → 7.23 | 149,434 → 149,434 |
| Lineage events, present | 291 | 291 → 291 | 71.94 → 69.50 | 1,417,347 → 1,417,332 |
| Lineage deliveries, present | 291 | 291 → 291 | 5.75 → 5.07 | 77,752 → 77,752 |

Server calls include repeated executions in a driver batch. They cannot
be interpreted as network round trips. Total WAL position deltas for
100 versions were 11,336,352 → 9,444,688 bytes with existing jobs and
9,337,728 → 9,333,552 with gaps. Checkpoints were uncontrolled, so
full-page images can change the totals. The job WAL figures show little
change. The main gain is less client work and fewer SQL executions.
With one version the graph writes themselves took 4.44 ms versus 2.39 ms
before, even though total approval time fell.

## Did the same version get projected twice?

The 40 approvals each advanced every existing target once and inserted
each absent target at generation zero. The 100-version case includes
25,600 versions of direct children, 16 more descendants, 16 closed roots
and a replacement. Old versions can still have graph edges requiring
deletion. The fixture checks every job against its prior state, revoked
IDs against a full forward pass, closed roots, audit IDs and both sides
of the lineage outbox.

A separate replay did expose redundant work. After a deletion succeeded,
a late receipt from an older generation or a failed duplicate of the
successful generation reopened the job. Receipts now count attempts
without undoing completion. A new generation still reopens the job.
The recovery tests cover rollback, competing corrections, graph commit
before acknowledgement, and retry after delivery failure. Delivery
remains at least once.

## Reproduction

Ryzen 9 7945HX, Windows Python 3.12, psycopg 3.3.8 over localhost to WSL.
Use a dedicated PostgreSQL 17.6 database. Preload `pg_stat_statements`,
create the extension and set `GM_EVAL_DATABASE_URL` with permission to
create schemas. The observer reads statement counters without resetting
them. Avoid other traffic while collecting WAL deltas.

```sh
python -m eval.commit_metrics
mkdir -p .local/commit-base
git archive 2f20e9d src | tar -x -C .local/commit-base
PYTHONPATH=.local/commit-base/src python -m eval.commit_profile before.jsonl
python -m eval.commit_profile after.jsonl
```

Inspect the [baseline](results/commit-base.jsonl) and
[updated samples](results/commit-indexed.jsonl). The counter definitions
are in [pg_stat_statements](https://www.postgresql.org/docs/17/pgstatstatements.html).
