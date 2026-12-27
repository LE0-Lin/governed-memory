# When 3,072 facts are visible at once

The first bottleneck was repeated document encoding. With 2,048 cache slots,
each local request after the first encoded 1,024 documents again. Graphiti
often returned all 50 candidates the cross-encoder could use, yet the
retriever still ranked thousands of other documents and discarded them.

## Matched MCP calls

Each row covers 14 questions replayed twice with a fresh server per row.
Times are seconds from the stdio client through response decoding.
RSS is the sampled peak of the MCP process in MiB. The two pass columns
are medians. The first request includes document encoding. P95 is the
second slowest of 28 calls. All rows use 2,048 vector slots.

| Visible | Path | Build | Pass 1 | Pass 2 | Median | P95 | Max | RSS | Docs encoded |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 256 | Local | Before | .589 | .278 | .505 | .736 | 1.614 | 754 | 256 |
| 256 | Local | After | .487 | .196 | .403 | .760 | 1.287 | 751 | 256 |
| 256 | Graph | Before | .766 | .395 | .607 | 1.017 | 2.234 | 760 | 256 |
| 256 | Graph | After | .544 | .259 | .443 | .769 | 1.323 | 750 | 256 |
| 3,072 | Local | Before | 5.250 | 4.829 | 5.073 | 5.657 | 11.969 | 963 | 30,720 |
| 3,072 | Local | After | 4.743 | 4.279 | 4.500 | 5.196 | 11.125 | 858 | 30,720 |
| 3,072 | Graph | Before | 5.839 | 5.389 | 5.594 | 6.180 | 13.348 | 969 | 30,410 |
| 3,072 | Graph | After | 1.463 | .963 | 1.206 | 4.912 | 11.321 | 849 | 4,094 |

All 112 paired calls preserved ordered evidence IDs and response reasons.
Both paths recovered the same **8/12** positive targets on each pass at
both sizes. Both negatives returned empty. Each target has one gold snapshot.
The questions recur, so the second pass measures reuse. At 256 visible facts
local P95 rose by 25 ms. One paired run cannot establish a consistent
small-pool latency improvement.

## Where recall was lost

In a separate [untimed replay](results/visible-pool-2026-12-27/diagnosis.json)
on the large fixture, both candidate generators ranked all 12 targets first.
Scoring each gold triple and its parts in isolation reproduced the four
empty positive responses. Glacier and Lumen fell below the full-score
floor of −1.2. Ember and Juniper scored 1.23 and 3.44 on the complete
triple, but neither their subjects nor their predicate/value pairs reached
the −3.0 anchor floor. These are diagnostic scores from separate batches.
The v2 thresholds were unchanged. A gate revision needs independent
paraphrases and hard negatives, especially same-subject wrong predicates.

## What the graph buys

At 3,072 facts the revised graph path saved 3.29 s at the median and
0.28 s at P95 against the revised local path. Six of 14 lists changed,
with zero gains and zero losses in target recall. At 256 facts all lists
matched and local was faster. The graph uses Graphiti edge hybrid search
with RRF. This workload does not exercise multi-hop traversal.

A full shortlist let 26 of 28 large graph calls skip local ranking. Both
Northwind queries yielded one graph hit. Filling the remaining slots
took 11.32 s and 4.91 s end to end. The first expensive encode moved to
question 14. The graph also needs a separate service. Docker reported
about 1.08–1.13 GiB for Neo4j in spot samples, outside MCP RSS. Projection
writes and index construction were outside timing.

The local path keeps NumPy vectors through ranking and copies individual
rows into the LRU so one retained row cannot keep an evicted batch alive.
It checks the scoring window against current ledger state after encoding.
A missing candidate triggers a wider read for replacements. Both backends
still enumerate the initial pool and recheck returned evidence. Neither
uses a cached permission decision.

## Fitting the working set

The original run exposed cache churn. A separate matched comparison on
the same 3,072 facts changed only the vector limit to 4,096. It ran after
a break of roughly 12 hours on the same host. Compare the two builds
within this block. Differences across blocks can also reflect host load.

| Path | Build | Pass 1 | Pass 2 | Median | P95 | Max | RSS | Docs encoded |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Local | Before | 2.361 | 2.332 | 2.354 | 3.150 | 14.953 | 968 | 3,072 |
| Graph | Before | 3.192 | 2.363 | 2.769 | 3.589 | 18.721 | 970 | 3,072 |
| Local | After | 1.859 | 1.267 | 1.643 | 2.362 | 14.993 | 848 | 3,072 |
| Graph | After | 1.946 | 1.272 | 1.604 | 2.233 | 14.226 | 847 | 3,071 |

The revised local and graph medians differ by 39 ms and P95 by 129 ms.
For this working set, start with local ranking and a cache that fits.
The graph can avoid cold document inference if its shortlist is full.
A single sparse query can still pay the entire cost. The 4,096-slot limit
remains opt-in. A server handling multiple projects shares the capacity.

## Refused connection

A managed Neo4j profile lookup delayed ledger fallback. The original
256-fact arm took 60.171 s on the first timed call. We stopped it there
and resumed the healthy large arms separately. There is no original
outage P95. With an implicit session read for that lookup the matching
first call took 2.134 s. This checks an immediate loopback connection
refusal. A stall during subsequent graph search can still incur retries.

All 56 revised fallback calls matched the corresponding local lists
and reasons. P95 was 0.941 s at 256 and 7.810 s at 3,072. Peak RSS was
752 and 863 MiB. These calls used 2,048 slots and ran in the later
session. The difference from the earlier local timing includes host
variation. The large fallback still encoded 30,720 documents.

## Reproduction and records

[Protocol and commands](VISIBLE_POOL_PROTOCOL.md) ·
[Per-call traces and build manifests](results/visible-pool-2026-12-27/) ·
[Computed metrics](results/visible-pool-2026-12-27/summary.json)

One AMD Ryzen 9 7945HX host, WSL Linux containers, PostgreSQL 17.6,
Neo4j 5.26.12, OpenFGA, OPA 1.22.2 and the pinned CPU MiniLM pair
with two inference threads. The server used Python ranking, the v2
gate, k=5 and 1,024 evidence tokens. OPA ran during setup. OpenFGA
and PostgreSQL ran during reads. No generated answers were timed.

The baseline includes the prior temporal read changes. Its runtime matches
`f25cc6f` and the revised code matches `43f9517` except for the package
version in `__init__.py` (0.9.0 during measurement, 0.9.1 in this history). The runner gained
group selection after the interrupted outage and an explicit cache size
for the follow-up. The original refusal overlapped the start of the
large local baseline in a separate server. Each arm had one caller.
The 393 recorded requests include that single original refusal. No
returned ID fell outside the authorized fixture set. The graph retained
one private and one withdrawn edge during the experiment.
