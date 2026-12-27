# PostgreSQL writer contention protocol

Freeze this file and write_locks.py by SHA-256 before running on 0be4328.
Use a disposable PostgreSQL 17.6 instance with fsync and synchronous_commit on.
Run each implementation in three passes of the same seeded shuffled cells,
with 1, 4 and 8 closed-loop threads. Use 64 timed ledger calls per cell.
Pre-open one connection per thread, warm each connection with a proposal,
and use a separate observer connection. Use one fresh schema per cell.

* independent: distinct subjects and sources in one project.
* sharded: the same writes, one project per client.
* duplicate: all clients propose one identical new assertion repeatedly.
  Only one candidate and one proposed event should exist for the timed calls.
* mixed: one project, 48 distinct proposals and 16 approvals of separate
  pre-staged facts, with expected head 0. No overlapping corrections.

Measure from simultaneous release until the last commit returns. Report the
median of three throughputs, pooled request P50/P95/P99 and advisory wait
samples per observation. Poll pg_locks about every 10 ms for ungranted
advisory locks in this run's sessions. This is sampled queue depth, not
elapsed wait per request. Record operation type and raw timings including
outliers. Require successful calls and verify committed row counts after
every cell. Use a separate hot-fact race test for expected conflicts.

A shared-project bottleneck should show both a queue and more throughput
when the same clients write to distinct projects. Only consider changing
the contended paths. Require a throughput gain and lower P95 on independent
writes at both 4 and 8 clients, check the duplicate and mixed workloads
for regressions, and verify exclusion against decisions and withdrawal.
Keep all trials including unsuccessful variants. No external policies,
model calls, graph drains or HTTP transport are timed.

## Paired confirmation

The sharded control varied across sequential runs. Before shipping, repeat
the baseline and combined revision in adjacent pairs with the same cells,
seed and three passes. Alternate which revision runs first on every pair.
Use a fresh Python process and schema for each cell. Report these new runs
separately, with the same acceptance checks, without further selection.
The combined revision joins source and candidate lookups on both staging
and approval and retains exclusive project locking for all decisions.
