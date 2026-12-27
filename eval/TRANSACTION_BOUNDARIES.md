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


## A late write after the deletion was acknowledged

[Issue #1](https://github.com/LE0-Lin/governed-memory/issues/1) exercises a
different commit order. Worker A reads generation 0. Worker B applies it,
then applies and acknowledges generation 1 after source withdrawal.
A resumes with its in-memory batch. Simulate a crash by omitting A's SQL
acknowledgement after its graph call. A fresh drain has no work to do.

| Observation | Before (589b623) | With graph generation check |
| --- | ---: | ---: |
| Edges after initial delivery | 1 | 1 |
| Edges after withdrawal delivery | 0 | 0 |
| Jobs processed on restart | 0 | 0 |
| Visible ledger facts | 0 | 0 |
| Edges after restart | 1 | 0 |

PostgreSQL serializes ledger decisions, but its locks end before delivery.
Checking a generation at acknowledgement cannot help if the worker never
acknowledges. In Neo4j a unique GMProjection node stores the highest
generation for each version UUID, including deletions. A temporary property
[locks the marker before reading it](https://neo4j.com/docs/operations-manual/current/database-internals/concurrent-data-access/).
Graphiti saves both nodes and the relationship in the same transaction as
the marker. Equal generations can replay, lower generations do nothing.
This preserves at-least-once delivery. The graph can still lag the ledger.

The [recovery tests](../tests/test_graph_recovery.py) also interrupt a write
after the edge statement but before commit. No marker, entity or edge survives.
Two concurrent retries without acknowledgements and a final drain leave one
edge. In a separate test two writers approve different corrections against
the same head. One conflicts. Replaying the old version cannot clear its
expiration or displace the winner.

All three schedules passed in five successive runs against PostgreSQL 17.6
and Neo4j 5.26.12 with Graphiti 0.31.2. Each used a fresh SQL schema and
isolated graph group. Set GM_TEST_DATABASE_URL, GM_TEST_NEO4J_URI and
GM_TEST_NEO4J_PASSWORD and run the following command.

```sh
python -m pytest -q tests/test_graph_recovery.py -k postgres
```

## Progress with a bounded outbox

[Issue #3](https://github.com/LE0-Lin/governed-memory/issues/3) covers a
worker that stays alive but never reaches a deliverable job. Both drains
used to sort by UUID and take a fixed prefix. We used a batch of one to
reproduce the case where failures fill every slot.

| Schedule | UUID order (7fa58b7) | Retry order |
| --- | ---: | ---: |
| Two graph writes, withdraw the second after requeue, fail embeddings for three drains | 2 edges remain | 1 edge remains |
| Four lineage events, HTTP 503 on four drains | 1 distinct run ID sent | 4 distinct run IDs sent |

Tests use SQLite and PostgreSQL 17.6, Neo4j 5.26.12 and a local HTTP
collector. The graph test injects an embedding failure before graph I/O.
Deletion still reaches Neo4j. After recovery the outstanding write succeeds
and all four lineage events are delivered under their original IDs.

The graph drain first considers jobs without a current error, then failed
jobs by lifetime attempt count. A new generation clears the error. Lineage
events are immutable so their attempt count alone suffices. UUID breaks
ties. This gives progress for a finite backlog with repeated drains and
recorded failures. A continuous stream of new jobs can still delay retries.
The batch limit and at-least-once semantics are unchanged.

```sh
python -m pytest -q tests/test_graph_recovery.py tests/test_external_governance.py tests/test_projection.py -k "failed_embedding or bounded_lineage or retry_priority"
```
