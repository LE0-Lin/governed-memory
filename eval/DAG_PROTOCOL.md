# Reverse dependency lookup protocol

Freeze this driver and protocol before inference about performance on 342eed0.
Use PostgreSQL 17.6 and the real ledger schema. For 10,000 and 1,000,000
edges, keep the same foreground graphs. Vary background size by adding
independent assertions with up to 16 parents. No background assertion
uses a foreground input. Generate a topological order and check each
child against all its inputs in that order, reading every stored edge.
Compare exact ID sets, including zero results, with both incremental
implementations. Never use the incremental query to build the oracle.

Test snapshot loss at zero, 16 and 256 direct children, a 16-deep chain,
a diamond with a shared descendant, and source loss with 16 children.
Compare the current SQLAlchemy level walk with a recursive UNION of
candidate IDs. Test the existing primary key, an extra parent_version_id
B-tree, separate parent_version_id and source_id B-trees, and both
including candidate_id. Use the same heap, vacuum and analyze before
the comparison, and build each index set afresh. Alternate methods
within each case. One warm-up and five recorded calls per cell. Time
discovery through Python ID materialization, excluding session setup
and EXPLAIN. Report medians, retain outliers. Capture EXPLAIN ANALYZE
with BUFFERS separately, including recursive plan shape, block counts
and temp use. Measure index build, total added bytes and three inserts
of 8,192 edges into empty LIKE tables with indexes and no foreign keys
to isolate index maintenance. Do not extrapolate these to ingestion TPS.

Select the least complex design that removes size-driven scans on both
loss keys and improves the million-edge cases. Adopt a new traversal
only if it beats indexed levels across shapes without a substantial
regression on direct fan-out. Check the selected path inside real ledger
transactions against full recomputation, including unaffected siblings,
and test upgrade of an existing schema. Retain prior trials.