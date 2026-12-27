# Approval and cascade protocol

Freeze before measurement. Run the driver against 87c70a0 and each proposed
revision on PostgreSQL 17.6, READ COMMITTED, fsync and synchronous_commit on.
Use 1, 4 and 8 closed-loop clients with pre-opened connections. Each cell
approves 8 full replacements of distinct roots in one project, each with
zero, 8 or 32 direct active dependents, or an 8-deep chain. Three shuffled
passes, seed 23, separate schemas, actor credentials and independent graphs.
Seed synthetic approved rows, heads, exact dependencies and completed graph
jobs directly before timing. No prior audit history or external services.
Warm up on a separate root. Use normal Ledger.decide for every timed call.

Record per-call elapsed time, project lock statement including round trip,
lock-return to commit-return (client estimate of hold), driver commit,
dependency invalidation, remaining activation, checks and other work.
Within invalidation classify SQL cursor calls and elapsed time by operation.
Those timings include network and driver costs, overlap the phase times and
exclude ORM result processing. Record outliers. Report median throughput
across runs, medians of phase times and nearest-rank P95 latency pooled
over 24 calls per cell. No stable extreme-tail estimates from 24 calls.

Check exact candidate states and revisions, head revisions, open and closed
snapshots, each graph job generation, audit and lineage identities, parent
and dropped snapshot IDs and delivery state after every cell. Keep the
project lock, all-or-nothing transaction and exact snapshot/source rules.
Require fewer SQL calls and lower median lock hold for both fan-outs at
all client counts. Check the zero-child path and chain separately. Add
tests for shared descendants, overlap, support and rollback as needed.
Repeat baseline and final in adjacent pairs alternating order with the
same schedule to confirm any gains. Save each run separately.