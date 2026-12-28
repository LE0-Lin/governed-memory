# Correction plans with long histories

With 100,000 edges and 272 affected candidates, PostgreSQL 17.6 could
read the entire dependency table 18 times during one correction. This
happened even when each of the last 16 steps reached just one child.

## Matched measurements

Median milliseconds for seven warm executions under automatic plan
selection. Each cell shows c4d15fc → batch traversal. These timings cover
prepared statement execution through Python set materialization inside
the discovery benchmark. They exclude approval writes and commit.

| Closed snapshots | Assignment | 1 version | 10 versions | 100 versions |
|---:|---|---:|---:|---:|
| 1 | All on one | 2.55 → 2.47 | 8.02 → 7.00 | 74.02 → 66.28 |
| 16 | Round robin | 122.06 → 3.16 | 127.48 → 8.23 | 125.49 → 61.35 |
| 16 | Hot | 122.46 → 6.57 | 136.93 → 12.07 | 146.65 → 62.07 |
| 256 | Round robin | 370.02 → 8.48 | 373.07 → 14.15 | 429.79 → 62.33 |
| 256 | Hot | 364.07 → 8.51 | 365.90 → 13.28 | 427.00 → 64.64 |

Each of the 256 direct children has one open version and 0, 9 or 99
older versions. Adding history grows the version table while keeping
edge count and output fixed. The hot case places 230 children on the
first closed snapshot. With 256 roots this leaves some roots unused.
A chain of 16 hangs off the same child throughout.

History still matters. Even one root at 100 versions requires probing
25,600 direct-child versions for downstream references. Skew had a
smaller and less consistent effect. In the 16-root, one-version case
the hot result took twice as long as round robin. These are synthetic
lookup workloads. Use the ledger tests for interval semantics.

## What changed in the plan

In the baseline, one root and one version took 2.31 ms with a custom
plan and 101.27 ms with a generic plan. The generic plan joined the
recursive work table to a sequential scan of all edges in each round.
With 16 roots even a custom plan chose repeated scans.

I tried correlated lookups while retaining candidate/version pairs,
then recursion over child IDs with the direct matches as seeds. In the
exploratory comparison with 256 evenly distributed roots and one version,
both still incurred JIT compilation under forced custom plans. With
automatic selection the pair and child walks took 68.85 and 54.87 ms.
The exploratory trials overlapped, so the table above uses a separate
isolated run of the original and selected queries.

The selected query starts with one NULL row for the batch. Only this row
matches against the closed ID array. Each candidate reached enters the
recursive union once, even if it has no versions. For subsequent steps
a lateral lookup with `OFFSET 0` keeps the edge probe correlated with a
version on PostgreSQL 17.6. No server setting or index change is required.
The final EXPLAIN samples showed 1.8 million sequential edge rows for
the original in all 12 multi-root cases and zero for the new query in
all 15 cases. These separate plan samples describe the execution after
the timing series. A prepared statement can change plans within a series.

## Verification and reproduction

All 1,995 timed calls across the four trials matched a forward pass
over all 100,000 stored edges in parent-before-child order. The ledger
test `test_recompute_split_descendants_across_knowledge_times` separately
replays approvals across five valid months before and after a partial
correction. It checks current revocations at earlier knowledge times,
independent replacements and a descendant of a previously closed version.

See the [protocol](HISTORY_PROTOCOL.md) and [samples and plans](results/history).
Ryzen 9 7945HX, PostgreSQL 17.6 in WSL, Windows Python 3.12 over localhost.
Run `python -m eval.history_metrics` to read the stored trials. To regenerate
them, set `GM_EVAL_DATABASE_URL` to a disposable PostgreSQL database with
schema creation privileges and use fresh output paths.

```sh
for trial in base compare anchor final
do
    python -m eval.history_plans "$trial" "$trial.jsonl"
done
```

The earlier [single-root study](RESULTS-dag.md) retains its original SQL.
PostgreSQL documents [plan selection](https://www.postgresql.org/docs/17/sql-prepare.html),
[recursive duplicate elimination](https://www.postgresql.org/docs/17/queries-with.html)
and [lateral joins](https://www.postgresql.org/docs/17/queries-table-expressions.html#QUERIES-LATERAL).
