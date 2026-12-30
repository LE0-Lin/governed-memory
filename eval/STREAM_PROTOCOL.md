# Sustained projection protocol

Freeze on df59887. PostgreSQL 17.6 with track_commit_timestamp and Neo4j
5.26.12 Community, hash embeddings, one projector taking eight jobs per
call, 10 ms idle poll. Warm both services first. Use a fresh schema and
graph group per case. Feed four new independent approved snapshots per
transaction on a fixed schedule for 10 s at 12, 28, 48 and 80 jobs/s.
Write ledger rows and jobs together directly to isolate consumer capacity.
Run each rate twice in opposite orders. Also test 28 and 80 with a
three-second outage from second 2 to 5. Inject failure after real graph
writes but before commit, forcing rollback. During this window withdraw
the shared source of 16 previously visible edges through Ledger at second
3. Count actual failed attempts, including how many deletions were tried.

Read edge UUIDs independently over Bolt throughout. Timestamp first
observed presence or absence with the PostgreSQL clock after each read.
Subtract the inserting transaction commit timestamp, or the source
withdrawal commit timestamp for deletions. Record polling gaps, nearest
rank p50/p95/p99, unfinished work at second 10, excess waits for withdrawals,
and time after recovery until the outage cohort is visible. End only
after exact edge, generation and completed job verification. Keep all
samples. A tested rate is caught up if both healthy runs have at most
eight unseen jobs at second 10 and at least 95% on-time production.
This short sweep brackets capacity on this host. No extrapolation to
production. Compare the same protocol after any queue change.

The initial healthy baseline cleared 28/s but accumulated work at 48/s.
Refine that bracket for the selected consumer at 36 and 40/s, twice
in reverse order, with the same acceptance criterion. Keep this separate
from the before/after comparison.

Check the refined boundary over 60 seconds each at 36 and 40/s, one
additional healthy run per rate. Report the committed but unseen count
at ten-second intervals, delivery percentiles and drain time separately.
Use the same observer and producer. Inspect the trend before treating a
short-run rate as sustainable.

Both 36 and 40/s accumulated work over a minute. Repeat at 28 and 32/s
with unchanged polling and duration. Report the observer's sampling
intervals as the graph grows. Keep the minute runs separate from
the two-repetition ten-second trials.

Observer control. Repeat 36 and 40/s for 60 seconds without live edge
polling. Read PostgreSQL job acknowledgement commit timestamps after the
drain and validate the final graph once. Acknowledgement follows graph
commit and includes batch waiting. Keep these results separate from
first-observed visibility.

At 28/s there were 14 unseen inserts at second 60. Run a final 24/s
minute with the same live polling to check a lower operating point.
