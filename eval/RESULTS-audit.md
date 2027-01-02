# Repairing an acknowledged graph

I removed one relationship after all eight jobs had completed. The next
worker call reported zero successes and zero failures. Seven edges
remained and the marker still had the expected generation. A rebuild
reopened eight jobs. Reconciliation reopened one.

The audit rereads acknowledged snapshots in pages of 256 and queues
only mismatches. The worker applies the same generation checks used
during ordinary delivery. On the test graph `EXPLAIN` showed
`NodeUniqueIndexSeek` on markers and `DirectedRelationshipIndexSeek`
on relationships. Each lookup starts with a ledger UUID. The number
of snapshots examined still grows with project history.

## Cost

[Protocol and hardware](AUDIT_PROTOCOL.md) · [Loss and drift samples](results/audit.jsonl) · [Restore samples](results/audit-restore.jsonl)

Times in seconds are arithmetic means of two runs in opposite order
for each loss case. The restore used one project per method. Enqueue
includes the scan for selective repair. Drain includes the final empty
poll. Initialization, damage injection, independent verification and
the second clean audit are outside both timings. Each claim holds up
to 100 jobs, with up to 16 inserts per graph transaction.

| Situation | Method | Enqueue | Drain | Total | Jobs | Graph writes¹ | SQL WAL bytes |
|---|---|---:|---:|---:|---:|---:|---:|
| 12 of 256 | Full | 0.014 | 2.341 | 2.355 | 256 | 18 | 123600 |
| 12 of 256 | Selective | 0.163 | 0.120 | 0.284 | 12 | 1 | 5020 |
| 12 of 2048 | Full | 0.034 | 17.154 | 17.189 | 2048 | 143 | 1442460 |
| 12 of 2048 | Selective | 0.901 | 0.118 | 1.019 | 12 | 1 | 5004 |
| All 256 | Full | 0.012 | 2.383 | 2.395 | 256 | 18 | 119004 |
| All 256 | Selective | 0.158 | 2.367 | 2.525 | 256 | 18 | 337956 |
| Restore, 32 of 272 | Full | 0.012 | 5.503 | 5.515 | 272 | 20 | 117696 |
| Restore, 32 of 272 | Selective | 0.173 | 0.314 | 0.487 | 32 | 2 | 13536 |

¹ Graph writes count write transactions. WAL is the cluster-wide insert
LSN delta on the dedicated instance and can include checkpoint effects.

With 12 damaged snapshots, growing the project eightfold kept selective
drain time near 120 ms. Scanning and enqueueing took 901 ms at 2048.
The complete repair was about 16.9 times faster than replaying the
project at that size. A second clean scan after selective repair still
took 923 ms on average. A full rebuild is a better starting point for
an empty graph or widespread damage. When every edge was corrupted
both methods rewrote everything and the scan added work.

## Restoring an old graph

I stopped Neo4j cleanly, copied its data volume, and started the original
again. Each of two projects had 256 visible edges. After the copy,
PostgreSQL accepted 16 withdrawals from one source and 16 new inserts
per project. The original graph caught up. I stopped it and served the
saved volume from another container on the same Bolt port.

The queue was empty and the edge count was still 256. Comparing IDs
confirmed the graph held the earlier set. Selective repair identified
16 unexpected edges and 16 missing ones. Both methods ended with
256 correct edges and 272 matching generation markers. The full rebuild
ran first on the restored instance, so startup and cache effects may
favor the second method. The job counts give the clearest comparison.

## Correctness and scope

The independent check reads SQL job generations and fact versions,
then enumerates graph relationships and markers by project. It compares
exact membership, endpoints, fact text, sources, profile and timestamps
against the synthetic fixture. Every post-repair audit was clean.
[Regression tests](../tests/test_reconcile.py) also cover closed historical
intervals, deleted markers after withdrawal, permissions, active leases,
a concurrent completed withdrawal and ambiguous ownership.

Only known ledger UUIDs participate. The audit checks vector presence
and profile, without recomputing embeddings. A graph ahead of SQL
requires investigation. See [operator guidance](../docs/usage.md#audit-a-graph-after-data-loss).

## Reproduction

Run `python -m eval.audit_metrics` to summarize the saved files offline.
For new trials use disposable services with the [stream setup](RESULTS-stream.md)
and fresh paths. The restore script prompts for the two offline volume
operations. Keep PostgreSQL online and preserve the original Bolt port.

```sh
python -m eval.audit loss.jsonl
python -m eval.audit_restore restore.jsonl
```

Design references include [Cassandra repair coverage](https://cassandra.apache.org/doc/latest/cassandra/managing/operating/repair.html)
and the [Kubernetes reconciliation loop](https://kubernetes.io/docs/concepts/architecture/controller/).
