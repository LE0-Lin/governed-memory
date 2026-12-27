# Finding dependents after a correction

A correction closes specific versions. The primary key of
`memory_dependencies` starts with the child, but the lookup starts with
a parent version or a source. I tested separate B-trees for these keys
and two ways to express recursion in PostgreSQL 17.6.

## Holding the affected set fixed

The [first experiment](DAG_PROTOCOL.md) keeps the same foreground graph
and adds unrelated edges. Each entry is the median of five warm calls in
milliseconds, including materializing IDs in Python. All columns below
use the same level-by-level traversal.

| Loss | 10K original | 1M original | 10K both indexes | 1M both indexes |
|---|---:|---:|---:|---:|
| No children | 1.70 | 63.53 | 1.41 | 1.27 |
| 16 direct | 3.89 | 144.32 | 4.24 | 3.40 |
| 256 direct | 6.85 | 150.91 | 6.89 | 41.89 |
| 16 deep | 30.56 | 1284.07 | 16.25 | 18.06 |
| Diamond | 5.53 | 231.34 | 4.62 | 3.42 |
| Source, 16 direct | 4.77 | 145.80 | 4.54 | 2.71 |

At 1M edges and 16 direct children, shared block references fell from
33,036 to 98. With only the parent index, source loss still took 65.48 ms.
The wide case remained sensitive to table size even with both indexes.

| Extra indexes at 1M | Added MiB | Build seconds | Insert ms |
|---|---:|---:|---:|
| None | 0 | 0 | 21.22 |
| Parent version | 9.88 | 1.39 | 37.99 |
| Parent version and source | 19.77 | 2.96 | 47.76 |
| Both including child ID | 181.55 | 4.52 | 61.65 |

Insert times are medians of three 8,192-edge batches in empty table
copies with indexes and no foreign keys. They isolate maintenance cost.
Covering indexes helped the 256-child level walk (8.90 ms), but used
over nine times the space of two narrow indexes. I chose the narrow pair.

## Varying depth and width

Candidate-seeded recursion took 58.37 ms for 256 direct children at 1M
in the first experiment. The [follow-up](DAG_FOLLOWUP.md) used a fresh
fixture, both narrow indexes and nine rotating measurements per method.
Compare methods within this table. Times are median discovery ms.

| Edges | Shape | Levels | Candidate CTE | Closed snapshot CTE |
|---:|---|---:|---:|---:|
| 10K | Empty | 1.081 | 1.169 | 1.929 |
| 10K | 16 direct | 3.342 | 1.372 | 2.932 |
| 10K | 256 direct | 6.133 | 3.598 | 4.202 |
| 10K | 16 deep | 18.147 | 3.586 | 15.423 |
| 10K | Diamond | 3.948 | 1.568 | 4.061 |
| 1M | Empty | 1.002 | 1.236 | 1.165 |
| 1M | 16 direct | 2.516 | 1.301 | 1.328 |
| 1M | 256 direct | 38.746 | 53.864 | 4.911 |
| 1M | 16 deep | 18.578 | 1.554 | 1.500 |
| 1M | Diamond | 3.720 | 1.272 | 1.277 |

At 1M and 256 children, the candidate CTE estimated 2,000 work table
rows and hashed 125,260 fact versions. Starting with the closed version
gave an estimate of 10 and indexed nested loops. Shared block references
fell from 3,833 to 1,801. Both estimates missed the actual fan-out.
No planner settings were forced. At 10K the new query lost to candidate
recursion on the chain and to levels on empty lookups. I kept one query
for PostgreSQL snapshot corrections. Source and support losses still use
levels, as does SQLite.

## Checking committed state

The fixture has one version per assertion and independent background
assertions with up to 16 inputs. A separate forward pass over every
stored edge computes availability in topological order for six losses.
All 750 timed lookups matched its exact ID sets. The replay combines
independent losses and checks revoked IDs, audit IDs, head revisions
and projection generations after every commit. A separate integration
test exercises split histories, a proposal without a version, converging
paths and an unaffected sibling.

| 1M edges, in order | Cumulative revoked | 342eed0 ms | Updated ms |
|---|---:|---:|---:|
| Empty | 0 | 150.891 | 50.130 |
| 256 direct | 256 | 447.026 | 247.331 |
| Diamond | 259 | 309.324 | 55.404 |
| 16 deep | 275 | 1366.227 | 59.120 |
| Source, 16 direct | 291 | 217.004 | 77.871 |

One call per row per revision, timed through commit. These are diagnostic
samples. At 10K the 256-child replay took 199.07 and 201.49 ms respectively.
This fixture does not measure concurrent writers or graph delivery.

## Reproduce

Ryzen 9 7945HX, PostgreSQL 17.6 under WSL, 128 MiB shared buffers,
4 MiB work memory, Windows Python 3.12.0 over localhost, SQLAlchemy 2.0.57
and psycopg 3.3.8. Run `python -m eval.dependency_metrics` offline to inspect
[stored measurements and plans](results/dag). For fresh runs, set
`GM_EVAL_DATABASE_URL` to a disposable PostgreSQL database with schema
creation privileges. Use new output paths. From the checkout in Bash run

```sh
python -m eval.dependency_graph matrix.jsonl
python -m eval.snapshot_walk snapshot.jsonl
python -m eval.dependency_replay commits.jsonl
mkdir -p .local/dag-base
git archive 342eed0 src | tar -x -C .local/dag-base
PYTHONPATH=.local/dag-base/src python -m eval.dependency_replay legacy-commits.jsonl
```

PostgreSQL references include [recursive UNION](https://www.postgresql.org/docs/17/queries-with.html),
[multicolumn indexes](https://www.postgresql.org/docs/17/indexes-multicolumn.html),
[covering indexes](https://www.postgresql.org/docs/17/indexes-index-only-scans.html)
and [reading plans](https://www.postgresql.org/docs/17/using-explain.html).
