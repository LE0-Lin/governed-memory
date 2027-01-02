# Evaluation and Scope

This page summarizes the recorded benchmark runs, their denominators, and the
conditions under which they were collected.

The [short-fact gate study](../eval/RESULTS-gate-transfer.md) pairs paraphrases
with missing attributes, unknown subjects and removed evidence. Run
`python -m eval.gate_audit` to inspect per-query rejection reasons and
negative counterexamples from the stored scores.

The [extractive reader study](../eval/RESULTS-reader.md) checks a separate
answerability signal after v2 abstains. The reader recovered two targets
on 40 new positives. Two earlier negative queries also received wrong
answers. The reader remains opt-in.

The [attribute competition study](../eval/COMPETITION.md) tests filtering
nonempty v2 results. It includes questions requiring two facts so a filter
cannot improve precision by silently dropping the second answer.

## Recorded measurements

[Graph reconciliation](../eval/RESULTS-audit.md) compares selective repair
and full rebuilds after data loss, property corruption and a graph restore.

[Projection retries](../eval/RESULTS-retry.md) compare immediate polling,
fixed waits and jittered backoff with one and four workers.

[Neo4j insert batches](../eval/RESULTS-batch.md) compare transaction widths,
sustained receipt rates, failed deliveries and withdrawal latency.

[Continuous projection traffic](../eval/RESULTS-stream.md) measures
commit-to-observation latency, rollback recovery and producer waiting.

[Concurrent projection drains](../eval/RESULTS-drain.md) compare PostgreSQL
claims and Neo4j deletion batches with the previous polling loop.

[The approval write study](../eval/RESULTS-commit.md) covers complete
commits with existing and missing graph jobs, project lock duration,
audit and lineage writes, and PostgreSQL WAL.

[Candidate reverse lookups](../eval/RESULTS-reverse.md) compare three
access paths, WAL, storage and upgrade costs.

[Prepared correction plans](../eval/RESULTS-history.md) isolate history
depth, batch size and skew at fixed closure size.

[Dependency traversal](../eval/RESULTS-dag.md) compares reverse indexes,
level queries and two recursive plans against full recomputation at 10K
and 1M edges.

The [approval study](../eval/RESULTS-approval.md) separates project lock
wait, history replacement, dependency invalidation and commit. In bursts
of eight corrections with 32 direct descendants each, median lock hold
fell from 373 to 62 ms. Corrections without descendants were slower.

The [PostgreSQL writer study](../eval/RESULTS-write-locks.md) compares
independent proposals, duplicate submissions and mixed approvals. At
eight clients, independent proposals in one project reached 184.5 calls/s
versus 74.9 before the lock change. Single-client throughput fell from
84.8 to 78.4 calls/s.

The [PostgreSQL read study](../eval/RESULTS-temporal-reads.md) times the
authoritative ledger only. With 1,048,576 historical snapshots and 512 visible
facts, the final median was 35.93 ms and P95 was 59.11 ms across 36 nonempty
reads. The [transaction tests](../eval/TRANSACTION_BOUNDARIES.md) cover
concurrent approvals, withdrawals and delayed projection acknowledgements.
The [ranking comparison](../eval/RANKING_KERNEL.md) includes the Python/Rust
conversion costs.

The [split-timeline regression check](../eval/SNAPSHOT_CORRECTIONS.md)
compares 15 correction ranges on SQLite and PostgreSQL. The revised ledger
retained both descendants on 40/40 unaffected month branches, up from 20/40.
Both versions removed both descendants on all 35 affected branches. These
correctness checks are separate from the retrieval measurements below.

| Task | Observation | Denominator and scope | Source |
| --- | --- | --- | --- |
| Temporal evidence selection | 60/60 positive queries recovered all gold evidence in each workload | 84 queries (60 positive, 24 negative); synthetic fixtures at 72 and 1,152 assertions | [Full-path v0.8.1](../eval/RESULTS-v0.8.1.md) |
| Stale evidence returned | 0/792 returned items in the largest governed case | Includes three replays of the same 84 queries (not 792 independent trials) | [Saved observations](../eval/results/system-baseline-v081-2026-11-16/observations.jsonl) |
| Stale reduction vs. session control | 498/816 -> 0/789 stale returned items | Separate v0.7 session-baseline comparison (synthetic workload) | [v0.7 study](../eval/RESULTS-v0.7.md) |
| Relevance heldout (unfiltered / default `v2`) | **47/48** positive recall (97.92%) in both; negative queries emptied: `0/32` -> **27/32 (84.4%)** (`324 -> 15` items across 3 replays) | 80 previously published synthetic queries (48 positive, 32 negative) | [v0.9.1 study](../eval/RESULTS-v0.9.1.md) |
| Non-template engineering ADR + session corpus | **14/14** positive recall (100%), **0/54** stale/unsafe items, **4/6** negative queries emptied (`54 -> 9` items across 3 replays) | 16 ADR/JSONL records, 20 queries vs. session baseline (`92.9%` recall, `63/180` stale/unsafe) | [v0.9.1 study](../eval/RESULTS-v0.9.1.md) |
| Full retrieval latency | P95 0.762 s (first-pass 0.806 s, repeat 0.516 s) | Single CPU host, 2 inference threads, one caller, warmed models, PostgreSQL + Neo4j + OpenFGA + MCP stdio, k=5, 1024 tokens (`v0.8.1` unfiltered baseline) | [Protocol and hardware](../eval/RESULTS-v0.8.1.md#final-baseline-and-source-identity) |
| Optional long-conversation answers | 181/500 accepted by local judge (36.2%) | 500-question answer task graded by a local model | [v0.6 answer evaluation](../eval/RESULTS-v0.6.md) |

The [visible pool study](../eval/RESULTS-visible-pool.md) measures MCP
search with the v2 gate and 256 or 3,072 simultaneously eligible facts.
It compares Graphiti with local ranking on identical questions. The
v0.8.1 number above remains specific to its original temporal workload.

## Interpreting the synthetic results

- **Controlled fixtures:** The temporal corpus supplies explicit approval,
  validity, withdrawal, and dependency transitions. Achieving 60/60 Recall@5
  confirms rule adherence on these fixtures; the 1,152 assertions expand known
  scenario templates across cohorts rather than 1,152 independent questions, and
  three replays measure cache/timing behavior rather than independent samples.
- **Relevance split:** The v2 thresholds were calibrated on the development
  set. The same 80 heldout questions had already appeared in the
  [v0.5](../eval/RESULTS-v0.5.md) and [v0.7](../eval/RESULTS-v0.7.md) studies.
  Their published results are useful for tracking regressions. A fresh
  generalization estimate needs unseen questions.
- **Known quality limits:** With the default decomposed `minilm-relevance-v2`
  gate (`MEMORY_RELEVANCE_FILTER=auto`), heldout negative queries empty
  at 27/32 (84.4%) while preserving 47/48 (97.92%) positive recall, and
  `timelines_16` empties 24/24 negative queries with 60/60 positive recall (`59/60`
  in the smaller `timelines_1` pool). Five of 32 heldout negative queries still
  return partial entity/attribute matches, and raw 200-token chat transcripts
  retain higher session recall with `MEMORY_RELEVANCE_FILTER=0` (`83.3%` vs.
  `68.7%`; see [RESULTS-v0.9.1.md](../eval/RESULTS-v0.9.1.md)). Answer
  generation correctness (181/500 local judge) remains much lower than retrieval
  recall.
- **Timing boundaries:** The 0.762 s P95 excludes process and model startup
  (4.95–5.53 s), downloads, ingestion, graph projection, and answer generation.
  Services ran on a single host with one caller; WAN latency and multi-caller
  concurrency are not measured. Earlier v0.8 latency (0.408 s) excluded Neo4j,
  OpenFGA HTTP, and MCP transport and is not directly comparable.
- **Reverted experiments:** A connection-pooling candidate regressed
  largest-case P95 by 8.8% and was reverted; its
  [negative results](../eval/results/system-transport-v1-2026-11-16/summary.json)
  remain in the repository alongside the baseline.
