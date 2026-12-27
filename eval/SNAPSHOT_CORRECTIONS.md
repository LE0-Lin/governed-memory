# Correction scope in a split timeline

## What changed

Previously, correcting one snapshot invalidated every plan derived from the
same approval. If an earlier exception had split that approval into several
snapshots, a January correction could also cancel a May deployment. The ledger
now starts with dependencies on the closed snapshot IDs, then follows the full
chain of dependent approvals. Source withdrawal and whole-assertion revocation
retain their broader scope.

## Results

| Check per database | Original | With snapshot-scoped corrections |
| --- | ---: | ---: |
| Unaffected month branches retaining both build and deployment | 20/40 | 40/40 |
| Affected month branches removing both build and deployment | 35/35 | 35/35 |
| Correction ranges satisfying both requirements | 3/15 | 15/15 |

SQLite and PostgreSQL produced the same counts, including on historical reads.
The [per-range observations](results/snapshot-corrections-2026-12-26/observations.csv)
retain both implementations and both views. For example, the January-only case
called for `02222`. The original returned `02020`, losing March and May.
The revised ledger returned `02222`.

The [tests](../tests/test_snapshot_corrections.py) also cover partial replacement,
pending proposals, lineage outputs, source withdrawal and whole-assertion
revocation. The integration case uses PostgreSQL, Graphiti/Neo4j, OpenFGA and
OPA together. After the January correction, both build edges were still present
in Neo4j. An in-process MCP search omitted January and returned May. Delivering
the projection jobs removed the January build edge and preserved May.

These checks cover synthetic timelines and explicit dependencies. They do
not measure end-to-end latency, semantic quality or behavior on other datasets.

## Protocol

Use the same test code on the original ledger at
`513932fdc054622622e196ad70ca1d685946cd4f` and the proposed revision.
The same ledger files are available at `9d09f4e` and `39e63d4`, respectively.
Run on SQLite in memory and PostgreSQL in separate test schemas. This is a
deterministic regression check, with no ranking, model inference or timing claim.

1. Approve one runtime for January through May. Replace February and April
   separately. January, March and May now have different snapshot IDs but share
   one approval and source.
2. After the split, approve a build plan per month, bound to that month's
   snapshot. Approve a deployment per month, bound to its plan.
3. On a new ledger for each case, correct each of the 15 nonempty contiguous
   month ranges. Check each month's reader view at the start of the month,
   both now and as known immediately before this correction.
4. The oracle uses only calendar membership. Inside the range both descendants
   must be absent, including on historical reads. Outside it both must remain.
   A historical read must retain the old parent snapshot. A current read must
   reflect the correction and keep every untouched parent ID.

Count affected and unaffected month branches separately. A branch includes both
descendants. Do not count historical reads, backend repetitions or individual
descendants as independent cases. Keep failures. A passing result does not
measure general retrieval recall or behavior on arbitrary dependency graphs.

## Replay

From a checkout with its development dependencies, run the following command.
Set `GM_TEST_DATABASE_URL` to a disposable PostgreSQL database for both backends.
Omitting it skips the PostgreSQL cases. Use a new file name for each run.

```sh
python -m pytest tests/test_snapshot_corrections.py -k correction_matrix -q -o junit_family=legacy --junitxml=corrections.xml
```

For the baseline, use the same test file in a separate checkout of the commit
above. JUnit properties record five positions per view in January to May order.
Each position counts visible descendants (0, 1 or 2).

To include the integration case, configure `GM_TEST_NEO4J_URI`,
`GM_TEST_NEO4J_PASSWORD`, `GM_TEST_FGA_URL` and `GM_TEST_OPA_URL` alongside
`GM_TEST_DATABASE_URL` on isolated test services, then omit `-k correction_matrix`.
The integration case creates a dedicated OpenFGA store. The SQLite parameter
skips that PostgreSQL-specific case.

### Run identity

The paired run used Python 3.12.0, SQLAlchemy 2.0.57 and SQLite 3.42.0 on
Windows with PostgreSQL 17.6 in a local WSL2 container. The integration case
used Neo4j 5.26.12, OPA 1.22.2 and OpenFGA 1.10.3 with in-memory storage. Only
`src/governed_memory/ledger.py` changed in the runtime. File SHA-256 values use
LF line endings.

| File | SHA-256 |
| --- | --- |
| Original ledger | `4121e8e02d7761c34aabbb6d5af4b9c3322831bfd19bc688a8bcfcc36d205dff` |
| Revised ledger | `c2d9a617c85bb10960f9a06daeda9ce9dafb18f92cb2ca8b052d7d76ba73bc2a` |
| Test file for both runs | `ee19af14ed0a7d6f3ce85db2f875930bace45501e95d6dd54d5595e0d96ffe96` |
