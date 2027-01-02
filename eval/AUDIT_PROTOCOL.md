# Audit and repair protocol

PostgreSQL 17.6, Neo4j 5.26.12 Community, Graphiti 0.31.2, hash embeddings,
one worker, 100 jobs per claim. Windows Python 3.12 on Ryzen 9 7945HX,
both databases in WSL Docker. Use isolated schemas and synthetic projects.

* Seed 256 and 2048 independent projected snapshots. Lose four edges,
  remove four markers and corrupt fact, source, support, profile and
  time properties on four more edges. Also corrupt every edge at 256.
  Run both approaches twice, reversing order. Use the same damage
  positions in each fresh project. Keep all trials.
* Compare Ledger.requeue plus full drain with a bounded ledger scan plus
  selective requeue and drain. Include detection in selective time.
  Report enqueue and drain separately, jobs, graph write transactions
  and PostgreSQL WAL insert LSN distance during repair. WAL is cluster
  wide on an otherwise dedicated instance. Time a second clean audit
  separately. Verify all marker generations, exact edge IDs, endpoints,
  payload and timestamps independently, outside timed repair.
* For a stale restore, seed two projects with 240 retained and 16
  subsequently withdrawn edges each. Copy the stopped Neo4j data volume.
  Resume the original graph, withdraw the shared source, add 16 new
  snapshots and drain both projects. Start the old volume in its own
  container while preserving current SQL. Verify the restored counts
  and compare one full and one selective repair.
* Check concurrent withdrawal, lease protection, stale generations,
  ownership conflicts and authorization separately. Preserve pending
  work and never hold a SQL transaction over a graph round trip.
