# History and plan sensitivity

Use the PostgreSQL 17.6 ledger schema at c4d15fc with 100,000 edges.
Keep 256 direct children and a 16-step downstream chain. Vary versions
per direct child (1, 10, 100 including the open version), closed roots
(1, 16, 256 out of the same 256 slices) and assignment (round robin or
230 children on the first root with the remainder spread across others).
One root has only one distribution. Some closed roots can have no children.
This synthetic traversal fixture isolates cardinality. Check real validity
and knowledge times separately via ledger approvals.

Compare forced custom and generic prepared plans to isolate sensitivity.
Use one warm-up then seven alternating timed calls per method through
fetching all IDs, excluding preparation and EXPLAIN. Record plans with
buffers separately. Compare ID sets on every call to a forward pass over
all stored edges. Retain baseline and alternatives. Require improvements
on large batches without a substantial single-root regression. Keep exact
closed roots and all downstream versions, including historical references.

After the baseline, compare the original with correlated pair and child
walks, rotating all three methods. Also test automatic plans with the
same preparation and call counts. Compare the pair walk with a single
synthetic batch seed in a second trial. Exploratory trials may overlap.
Finally run the original and selected batch SQL alone in automatic mode
on a fresh fixture, alternating method order. Use this last trial for
latency comparisons. Leave JIT and cost settings at their defaults.
