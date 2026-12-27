# PostgreSQL temporal read protocol

Measure a single call to `Ledger.visible`, including local credential checks,
provenance, dependencies and evidence construction. No models, graph, ranking,
transport or answer generation. This is a storage experiment.

Use a disposable PostgreSQL database, one client, the same host, driver,
interpreter and fixture generator for each variant. Compare the working tree
with the snapshot-correction fix already applied against the revised reader.
Use fresh schemas and deterministic IDs. Keep an intermediate run without
the new index to separate query changes from index effects.

* Load 512 facts, 32 disjoint effective days per fact and eight successive
  system versions per day (131,072 rows). Each group of 16 facts shares a
  32 KiB document, as in annotated session ingestion. Bulk-load the read tables
  directly, with no ingestion or projection timings. Analyze before reading.
* Probe the first day/first revision, middle day/middle revision and last
  day/latest revision at their exact inclusive boundaries. Also probe just
  beyond the valid horizon and five IDs on the middle slice. Warm all five
  once, then rotate their order for 12 rounds. Record every wall time. Report
  median and nearest-rank P95 across the 36 full nonempty calls, and control
  medians separately. Keep the same fixture and queries even if slower.
* Check IDs against calendar arithmetic on every call. Compare digests of
  complete evidence sorted by snapshot ID across variants. Record a separate
  Python allocation peak using tracemalloc for the middle slice and an
  EXPLAIN (ANALYZE, BUFFERS) for the main statement outside timing.
  Record index build time and size. Allocation peaks exclude driver and server
  memory. Include a separate 65,536-ID probe of the same middle slice to
  expose parameter limits, with errors retained outside the latency sample.
* Prefer a production index only if it improves the full-read median over the
  unindexed revised reader, with identical evidence. Inspect plans and report
  regressions in the controls. Do not force planner settings.

Approval races, concurrent withdrawals, dependency feedback and access control
belong in regression tests on real transactions. A bulk read fixture with no
dependency edges cannot validate those properties.

## History-depth follow-up

The first indexed run improved the standalone SELECT plan but missed the
unindexed scalar reader's median at 32 days. Keep those observations.
Repeat the five probes with 256 effective days (1,048,576 rows). Keep 512
visible facts, body size, system revisions, warm-up, repetitions and metrics
unchanged. Scale the middle and final dates with the horizon. Start the large
ID filter at the middle slice. Capture EXPLAIN for DECLARE CURSOR when the
driver streams rows. Compare the original reader, scalar streaming reader
and range reader with and without GiST. Repeat at 32 days with cursor plans.
Select GiST only for a clear gain on deep histories over both unindexed
variants. Report both scales and space cost even if only one benefits.
