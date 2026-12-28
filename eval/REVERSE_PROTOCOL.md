# Candidate reverse access paths

On 5841686 use the history fixture with 100,000 edges, 16 round-robin
roots and 272 affected candidates. Compare snapshot expansion, a parent
candidate on every edge with a B-tree, and a transactionally maintained
table of distinct parent/child pairs. Derive ownership inside PostgreSQL
for every writer. Preserve exact version lookup for the first hop.

Use three logged copies with the same primary, reverse and foreign keys.
Rotate design order. Measure five consecutive 20,000-row INSERT SELECT
commits, per-batch WAL insert position deltas on an idle disposable server,
total relation bytes including indexes, and small writes via rolled-back
single inserts. Check rollback and compare complete derived sets in both
directions to the version join. At 1, 10 and 100 versions per direct
child compare seven timed executions after warm-up against full forward
recomputation. Keep all samples and plans. Check sibling and historical
slices separately with ledger transactions. Prefer the cheaper design
that eliminates version-driven probes without slowing short histories
materially. Include upgrade cost and recovery in the decision.
