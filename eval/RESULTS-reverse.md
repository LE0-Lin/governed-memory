# Indexing downstream dependencies by candidate

A correction can close one slice of an assertion while leaving siblings
intact. The first hop must still match the closed snapshot IDs. Once an
assertion loses an input, all its downstream dependents lose that assertion.
At this point the old query looked up every version, even if almost none
had dependents.

## Three access paths

PostgreSQL 17.6, 100,000 edges, 16 closed roots, 256 direct children
and 16 further descendants. The [protocol](REVERSE_PROTOCOL.md) varies
versions per direct child. Read times are median ms over seven calls
after warm-up through fetching all candidate IDs.

| Design | 1 version | 10 versions | 100 versions | Edge storage MiB |
|---|---:|---:|---:|---:|
| Traverse snapshots | 2.710 | 6.782 | 56.328 | 24.33 |
| Parent ID on each edge | 2.056 | 2.261 | 2.310 | 29.47 |
| Distinct candidate pairs | 2.127 | 2.270 | 2.423 | 45.21 |

The inline design derives the owner in a BEFORE INSERT trigger. The
summary uses an AFTER INSERT transition table, joins inserted edges
to versions and inserts unique parent/child pairs with ON CONFLICT.
Neither needs updates on version closure because edges are append-only
and snapshot ownership is immutable. The summary has a second relation
to backfill and reconcile. This fixture gives it little opportunity to
compress duplicate pairs. I chose the inline index.

The [first trial](results/reverse-unindexed.jsonl) accidentally omitted
the inline B-tree. It took 1,410 ms at 100 versions. The table above
uses the [complete rerun](results/reverse.jsonl). Its plans show the
version index on the first hop and the owner index on downstream hops.

## Write cost

Median over five 20,000-edge INSERT SELECT commits and eleven single-row
inserts rolled back per design. Timings include BEGIN and transaction end.
WAL bytes use insert LSN differences on a dedicated server, including
any concurrent background WAL. Relation sizes include indexes, and the
summary includes both tables. All copies have the same foreign keys.

| Design | Batch ms | Batch WAL bytes | Single rollback ms | Single WAL bytes |
|---|---:|---:|---:|---:|
| Snapshots | 427.065 | 11,338,160 | 1.423 | 688 |
| Inline | 507.625 | 13,947,696 | 1.490 | 816 |
| Pairs | 583.611 | 18,535,912 | 1.476 | 992 |

The inline design added 19% to bulk write time, 23% to WAL and 21% to
edge storage. These are isolated dependency writes. Single-row rollback
samples include client round trips and do not measure proposal throughput.

## Upgrade and committed state

The [100K-edge upgrade](results/reverse-upgrade.json) took 1.91 s and
generated 61.5 MiB of WAL. The existing relation grew from 27.53 to
49.52 MiB immediately after backfill, including space from old tuples.
Budget an exclusive lock and extra disk during upgrade. An interrupted
migration rolls back the column, backfill and trigger changes together.
The new lookup took 2.25 ms versus 62.51 ms on the upgraded ledger
with 100 versions per direct child.

All 63 timed comparison calls and 14 upgrade calls matched a full
forward pass. The benchmark also checked rolled-back inserts and compared
the derived relations to the original join in both directions.
The [commit replay](results/reverse-commit.jsonl) closed the exact 16
snapshots and matched all 272 revoked candidates and audit IDs using
both queries. One approval per method on fresh histories took 3.34 s
and 2.94 s respectively. These single samples are diagnostic. This
synthetic fixture has old versions without pre-existing projection jobs.
The large discovery gain does not establish comparable end-to-end gains.

The integration tests cover migration failure, repeated initialization,
incorrect supplied ownership, append-only enforcement and rollback.
The split history tests separately replay approvals across valid and
knowledge times, including dependents of older slices.

## Reproduce

Ryzen 9 7945HX, Windows Python 3.12 and psycopg 3.3.8 over localhost
to PostgreSQL 17.6 under WSL. Run `python -m eval.reverse_metrics` offline.
For fresh outputs set `GM_EVAL_DATABASE_URL` to a disposable PostgreSQL
database with schema creation privileges. Run one command at a time.

```sh
python -m eval.reverse_paths reverse.jsonl
python -m eval.reverse_upgrade upgrade.json
python -m eval.reverse_commit commit.jsonl
```

See PostgreSQL's [trigger examples](https://www.postgresql.org/docs/17/plpgsql-trigger.html)
and [transition table rules](https://www.postgresql.org/docs/17/sql-createtrigger.html).
