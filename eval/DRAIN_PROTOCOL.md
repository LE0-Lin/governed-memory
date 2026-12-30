# Concurrent projection drains

On da267c6 use PostgreSQL 17.6, Neo4j 5.26.12 Community and the default
hash embedder over local Bolt. In each fresh schema and graph group approve
32 distinct subjects from a shared source. Drain the insertions, withdraw
the source in one transaction and drain deletions. Run 1, 2 and 4 independent
worker threads, each with a separate asyncio loop and graph connection.
Synchronize after driver warm-up. Use eight jobs per call until empty.
Measure from barrier release through the last worker's empty poll. Count
reported deliveries, failures, excess attempts and effective unique jobs/s.
Check job completion, exact edge IDs and marker generations at both barriers.
Keep a warm-up and five rotating repetitions per worker count. Retain
failures and repeat the same protocol after changes. This measures
ready-to-drained latency, excluding worker startup and producer writes.

Test abandoned work, late acknowledgements, generation replacement,
graph rollback and graph commit before SQL acknowledgement independently.
Do not hold a ledger transaction across network work.
