# Approval write profile

PostgreSQL 17.6 with pg_stat_statements, dedicated instance. Use the 100K
edge history fixture on 2f20e9d. Close 16 slices with 256 immediate and 16
transitive descendants. Run five independent committed approvals per cell
on fresh schemas. Use 1, 10 and 100 versions per immediate child with
completed projection jobs. Repeat 100 with missing history jobs as in
the reverse index replay. Rotate cell order per repetition.

Time decide through commit, approximate project lock hold from advisory
lock return through driver commit, capture client queue and cascade
intervals, WAL position deltas, statement calls, rows, execution times
and WAL by target. Do not add overlapping measures. Compare revoked IDs
to full recomputation, closed IDs, audit and lineage records, and every
job generation against its pre-commit state. Keep retries safe under stale
acknowledgement, rollback and graph worker failure. Compare the same cells
after changes. Report medians and retain raw values.
