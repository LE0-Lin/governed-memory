# Insert transaction width

Use the stream fixture, local PostgreSQL 17.6 with commit timestamps,
Neo4j Community 5.26.12, Graphiti 0.31.2, hash embeddings and one worker
on a Ryzen 9 7945HX (Windows Python, WSL Docker). Use fresh schemas
and project IDs. Retain all trials, including warmup.

1. Drain 128 independent inserts in four SQL claims of 32. Compare
   singleton writes with widths 2, 4, 8, 16 and 32. Run four rounds,
   reversing the order every round. Record elapsed seconds for claim,
   entity preparation, graph transaction entry, query calls, exit,
   acknowledgement and total. Include driver buffering in the phase
   where it completes. Check committed IDs and transaction counts.
   Prefer a small width near the throughput plateau to bound replay cost.
2. Compare ea01a62 and the selected implementation via eval.stream.run
   with its unchanged claim limit of eight. Run 48/s for 60 s with SQL
   receipt tracking, then 80/s for 10 s with live reads and the standard
   three-second rollback and concurrent withdrawal, repeated twice.
   Probe 120/s for 60 s with receipts on the updated worker only.
   Report backlog every ten seconds, nearest-rank latency and time for
   the pre-recovery cohort to drain. Validate graph IDs and generations.
   Use the same services sequentially. No restart between variants.
3. Test partial stale generations, duplicate delivery, shared subjects,
   rollback, failed preparation and lost acknowledgements independently.

## Follow-up on failed withdrawals

The unpaced bulk worker attempted all 16 withdrawals twice during
rollback in both runs. Withdrawal p95 rose from 2.619 to 4.020 s.
Repeat the same two 80/s rollback runs with a fixed 250 ms pause after
a nonempty call with zero successful receipts. This caps a continuously
failing worker at four calls/s without delaying productive calls.
Compare failed jobs, recovery, insert and withdrawal tails. Keep the
one-shot CLI unchanged. Do not search over delays.

## Loaded worker

The 120/s probe left 368 committed jobs outstanding. Repeat at 96/s
with the same eight-job claim. Separately repeat 120/s with claims
of 16 to check whether the larger graph transaction reduces backlog.
Keep arrivals and receipt measurement unchanged. Count a minute as
keeping up when all arrivals commit and at most one claim remains
unacknowledged at second 60 without sustained backlog growth.
