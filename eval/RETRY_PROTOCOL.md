# Projection polling during failure

Use the [stream workload](STREAM_PROTOCOL.md) and services from
[the batch study](BATCH_PROTOCOL.md). One project, 80 inserts/s for
ten seconds, eight jobs per claim, 16 visible edges withdrawn at second
3. Roll back real graph writes at transaction exit from second 2 to 5.
One or four independent consumers each use a driver and thread. Compare
immediate polling, a 250 ms pause after zero successes in a nonempty
call, and a worker-local exponential pause with equal jitter. Initial
ceiling 125 ms, double to 500 ms, sample uniformly from half to full
ceiling. Reset on productive delivery. No pause inside a transaction.
Run all six cells twice, reversing order. Keep the 10 ms empty poll.

Count rolled-back transactions separately from failed jobs. Record
worker ID and transaction timing for peak rollback count in a sliding
100 ms window. Report nearest-rank SQL commit to observed graph insert
and withdrawal p50/p95/p99, time after second 5 to see all earlier
work, and final graph validation. Favor fewer rollback attempts and
bounded withdrawal delays. Compare against both controls. Do not
select a new delay from these runs.

Separately verify one invalid record, lost receipts and restart of a
disposable Neo4j container while PostgreSQL stays online. Check pending
jobs, marker generations and exact edge membership after recovery.

## Mixed-claim follow-up

The first four-worker fixed pause run saw 51 rollbacks for 228 failed
jobs. A claim containing both deletes and writes used up to eight
transactions before the consumer could pause. Repeat the full matrix
with deletes grouped first and inserts grouped separately in a claim.
Keep separate commits and per-item receipts. Preserve both matrices.
Some producers fell behind, so also report time from scheduled withdrawal
(second 3) to observed deletion, the actual SQL commit and final input
time. Do not infer a 10-second delivered rate from scheduled demand.

## Production poller check

Repeat the same rollback workload twice with one and four consumers
using ProjectionPoller directly. Include its 250 ms idle pause and
unseeded random waits. Exclude CLI authentication and output. These
separate samples check the actual polling code without changing the
three original comparisons.
