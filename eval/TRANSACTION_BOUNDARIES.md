# When two ledger operations overlap

These checks force specific interleavings on independent PostgreSQL connections.
The [tests](../tests/test_transaction_boundaries.py) use transaction locks and
statement callbacks instead of sleeps. Each case below failed on the original path. The
correction case also failed on SQLite.

| Operation | Observed before | Required after |
| --- | --- | --- |
| Revoke an approver's grant while its approval waits for the project lock | The approval committed | Deny the queued approval. Leave the proposal and outbox untouched. |
| Withdraw A, then withdraw the input of B, between the snapshot and provenance queries | The caller got A alone. The only committed sets were A+B, B and empty. | Return A+B for the in-flight snapshot and empty for the next read. |
| Approve a proposal between reading its audit log and reading the head for preview | A proposed candidate appeared with the new head and its own approved overlap | Both parts of preview agree on the same revision. |
| Replace a database decision using a driver plan derived from that decision | Approval returned `revoked`. Both the database and driver disappeared. | Raise `Conflict` and roll back history, head, audit and delivery changes. |
| Acknowledge the old graph write just before withdrawal updates its job | The job looked complete and a stale edge survived the drain | Keep one pending deletion at generation 1. A successful retry clears it. |

A complementary grant-lock test probes the reverse order. Once the writer
has entered the policy check, a second connection cannot take a conflicting
lock on the grant. Revocation succeeds after the approved write commits.

## The missing deletion

The worker had saved generation 0 to Neo4j. The withdrawal transaction read
`completed=false`. While it was preparing generation 1, the worker committed
`completed=true`. Assigning false again to an ORM object already holding false
did not mark that column dirty. The flush changed only the generation. A check
of the generation at acknowledgement time could not prevent this ordering.

The writer now increments the generation and resets completion in one SQL
UPDATE. If the worker gets there first, that UPDATE reopens the row. If the
writer goes first, the worker sees the new generation and cannot complete it.
No graph call runs inside the withdrawal transaction.

For the [original](results/transaction-boundaries-2026-12-26/old-graph.json)
and [revised](results/transaction-boundaries-2026-12-26/new-graph.json)
runs, one worker saved a real edge, then completed its pending acknowledgement
on a separate connection immediately before the SQL job update. Both runs
used PostgreSQL 17.6, Neo4j 5.26.12 via Graphiti, OpenFGA 1.10.3, OPA 1.22.2
and an in-process MCP tool call. Each used a new project and schema.

| After withdrawal | Original | Revised |
| --- | ---: | ---: |
| MCP hits before graph catch-up | 0 | 0 |
| Pending deletion jobs | 0 | 1 |
| Edges after one drain | 1 | 0 |
| Work on a second drain | 0 | 0 |
| Edges after an explicit rebuild | 0 | 0 |

This was a projection recovery failure. Ledger authorization still kept the
withdrawn text out of the MCP response. An existing missed job needs a
[rebuild](../docs/usage.md#upgrade-an-existing-installation).

## Replay

Set `GM_TEST_DATABASE_URL` to a disposable PostgreSQL database. The first
command exercises the commit orders. The second runs a small SQLite example
showing the failed correction and a subsequent independent decision.

```sh
python -m pytest -q tests/test_transaction_boundaries.py tests/test_projection.py
python examples/decision_feedback.py
```

To repeat the graph observation, use the worker-ack test's schedule with
`await graph.upsert(item)` before withdrawal. After withdrawal, call MCP
`search_memory`, run `project_pending` twice and inspect the edge UUID after
each drain. Requeue the project and drain again. The
[connected correction test](../tests/test_snapshot_corrections.py) shows the
isolated project, policy, graph and MCP setup.
