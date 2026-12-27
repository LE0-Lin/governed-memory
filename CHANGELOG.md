# Changelog

## Unreleased

- Add an optional [extractive reader](docs/usage.md#optional-extractive-reader)
  for short facts after v2 abstains. Reuse its scores within the existing
  cache limit. [Measurements and regressions](eval/RESULTS-reader.md)

- Explain short-fact rejections with `RelevanceGate.rejection_reason` and
  [replay hard negatives](eval/RESULTS-gate-transfer.md) offline. No changes
  to the default gate, model weights or MCP responses.

- Skip local ranking when 50 current graph hits fill the reranker. Store
  cached vectors as NumPy rows and recheck shortlists before scoring.
  Fall back sooner on refused Bolt connections. [Measurements](eval/RESULTS-visible-pool.md)

- Stream temporal reads in batches and avoid transferring source documents.
  Run `upgrade` on existing PostgreSQL ledgers to add the GiST index on
  valid and system time. [Results](eval/RESULTS-temporal-reads.md)
- Keep visibility checks and review previews internally consistent on
  PostgreSQL. Check queued writers' grants after acquiring the project lock.
- Reject corrections that would invalidate their own evidence. Prevent an old
  graph acknowledgement from hiding a new deletion. [Replays](eval/TRANSACTION_BOUNDARIES.md)

- Fix corrections to split timelines revoking plans that depend on another
  still-current snapshot of the same approval. Dependencies on closed snapshots
  still invalidate transitively. Existing revocations remain in force and require
  a fresh proposal and review. No schema change is required.
  [Regression cases](eval/SNAPSHOT_CORRECTIONS.md)

## 0.9.1

- Enable the decomposed `minilm-relevance-v2` gate by default when the local
  reranker is active (`MEMORY_RELEVANCE_FILTER=auto`), cutting unrelated negative
  items from `324` to `15` across three replays on the 80-query blind heldout set
  while retaining `47/48` (97.92%) positive recall.
- Add a 16-record non-template engineering ADR and coding-session evaluation
  corpus (`14/14` positive recall, `0/54` stale/unsafe items vs. `63/180` on the
  session baseline).
- Update GitHub Actions workflows to current Node 24 action releases.

## 0.9.0

- Add an installed `governed-memory demo` command and `--version`. The demo
  ignores live service configuration and uses an isolated in-memory ledger.
- Verify built wheels outside the source checkout, including core installation
  without PyTorch, offline demo, persistent MCP proposal/approval, denied agent
  self-approval, fresh-process retrieval and warm-process source withdrawal.
- Provide English/Chinese repository guides, visual overview, a first-use ADR,
  release installation constraints and a measurement summary with finite denominators.

See [installation verification](docs/verification-v0.9.0.md) and the
[latest release](https://github.com/LE0-Lin/governed-memory/releases/latest).

## 0.8.1

- Establish full same-host retrieval timing through PostgreSQL, Neo4j, OpenFGA
  and MCP stdio. Preserve independent rescores and live-authority probes.
- Revert a pooling candidate after its prespecified latency gate failed;
  retain both complete studies. Production source stays identical to 0.8.0.

## 0.8.0

- Narrow the last fresh evidence read to selected snapshot IDs while preserving
  source/ACL/dependency checks and empty-result reasons. Retain both experimental
  attempts and [paired results](eval/RESULTS-v0.8.md).

## Earlier releases

- **0.7.0:** bounded exact reranker-score reuse, with live authority checks.
- **0.6.1:** corroboration-revocation dependency/outbox repair and upgrade checks.
- **0.6.0:** conditional cited answers and preserved 500-question comparison.
- **0.5.0:** document-vector cache and opt-in relevance filter with transfer limits.
- **0.4.0:** native Rust kernels, semantic review, OpenFGA/OpenLineage and dependencies.

See [evaluation records](eval/README.md) and [evaluation scope](docs/evaluation.md)
for protocols, test evidence and retained negative results.
