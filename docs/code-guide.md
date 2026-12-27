# Reading the implementation

Start with `examples/demo.py` to see approval, two-time queries and withdrawal in
one process. The package is one service; there are no separate governance workers
or model orchestration layers to learn.

| Question | Read | Useful regression |
| --- | --- | --- |
| Who can propose or approve? | `identity.py`, then `policy.py` and `policies/governance.rego` | `test_identity.py`, `test_policy.py`, `policy/governance_test.rego` |
| What happens when one imported record fails? | `ingest.import_file`, `Ledger.propose_many`, `_stage_proposal` | `test_ingest_mcp.py` |
| How does an approval change history? | `Ledger.decide`, `_advance_head`, `_set_state`, `_activate` in `ledger.py` | `test_ledger.py`, `test_history_constraints.py` |
| How can a second source preserve a fact? | `Ledger.approve_support`, `evidence.approved_source_map`, `Ledger.withdraw_source` | `test_source_support.py` |
| Can a stale graph expose withdrawn evidence? | `Ledger.visible`, `Retriever.search`, then `GraphProjection` | `test_retrieval.py`, `test_graph_integration.py` |
| What really invokes the models? | `local_models.py`, `embedding.py`, `Settings.retriever` | `test_local_models.py` |
| When does retrieval reject unrelated evidence? | `relevance.py`, `Retriever.search`, `data/minilm-relevance-v1.json` | `test_relevance_cache.py`, `test_retrieval_evidence.py` |
| What can the document cache reuse? | `embedding_cache.py`, `hybrid_rank` | `test_relevance_cache.py` |
| What can repeated reranking reuse? | `rerank_cache.py`, `Retriever.search` | `test_rerank_cache.py`, `test_local_models.py` |
| Why does the final authority read use fewer IDs? | `Ledger.visible(memory_ids=...)`, final refresh in `Retriever.search` | `test_targeted_refresh.py`, `test_reference_v07.py` |
| How are answers constrained and rechecked? | `AnswerService.answer`, `generate_answer`, `parse_answer` in `answering.py`, then `generation.py` | `test_answering.py`, `test_answer_format.py` |
| What fits in a response? | `budget.py`, then `tokenizer.py` | `test_retrieval.py` |
| How does an agent use it? | `mcp_server.py`; operator commands are in `cli.py` | `test_ingest_mcp.py` |
| Does command JSON survive a legacy Windows pipe? | UTF-8 stream setup in `cli.main` | `test_cli.py` |
| What code is actually Rust? | `native/src/lib.rs`, `native.py`, `hybrid_rank` | `test_native.py`, Cargo tests |
| How does raw text become a proposal? | `chunking.py`, `semantic_ingest.py`, `operators.py` | `test_semantic_memory.py` |
| How are aliases and contradictions reviewed? | `semantic_review.py`, `Ledger.review_context`, `resolve_entity` | `test_semantic_memory.py` |
| How does an upstream change invalidate descendants? | `dependencies.py`, `Ledger._activate`, `Ledger._invalidate_dependents` | `test_snapshot_corrections.py`, `test_dependencies.py`, `test_support_dependencies.py` |
| How does an operator repair old corroboration cascades? | `Ledger.reconcile_support_dependencies`, CLI `upgrade` | `test_support_upgrade.py` runs the installed old/new images |
| Does external authorization affect private source access? | `authorization.py`, `identity.authenticate` | `test_external_governance.py` |
| How does lineage survive collector outage? | `lineage.py`, `LineageEvent`, `LineageDelivery` | `test_external_governance.py` |

The approval transaction takes the project lock, checks the writer's current
grant, locks the fact and checks revisions and policy before updating history
and queuing projection. See [transaction interleavings](../eval/TRANSACTION_BOUNDARIES.md).
The small private methods name those steps; they do not commit
independently. `models.py` declares stored records, while `constraints.py` and
`db.py` install database protections.

File imports parse the records, then stage the entire group in one transaction.
Single proposals use the same staging function. A failure in any record rolls
back the group's new sources, candidates and audit events.

`SourceSupport` links one reviewed source candidate to a root assertion. It does
not duplicate `FactVersion`. `approved_source_map` applies each source's current
permissions and known-time rules in two queries per batch. The
[PostgreSQL read study](../eval/RESULTS-temporal-reads.md) shows the query
plans and the cost of fetching the original documents on this path.

The graph adapter returns IDs, not trusted text. `Retriever.search` joins those
IDs back to ledger evidence, checks authority before reranking and serialization,
then packs whole evidence items. Graph failures are visible in the response's
`backend` field. `budget.py` owns the one evidence serializer/token counter.

When reranking selects fewer snapshots than the eligible pool, the last live
read restricts SQL to those exact `FactVersion` IDs. It still authenticates and
checks current grants, time, sources and dependency availability. An empty
filtered result triggers a full fresh read to preserve the existing reason
codes. Earlier reads remain full so withdrawals can admit valid lower-ranked
survivors. This is a query restriction, with no new cache or authority layer.
The [v0.8 report](../eval/RESULTS-v0.8.md) compares the exact old Git classes
against this path and retains the unsuccessful first attempt.

By default (`MEMORY_RELEVANCE_FILTER=auto`), `Settings` attaches the decomposed
`minilm-relevance-v2` relevance gate when the pinned MiniLM reranker is active
(`1` selects the scalar `v1` cutoff, `0` disables filtering); stopword-free
content overlap also filters unrelated queries in the lexical hash fallback. Empty filtered contexts carry `no_relevant_evidence` into
the answer service, which returns before generation. The document cache stores
only bounded vectors keyed by project, model profile and exact text. It receives
the already authorized candidate set, and does not replace any ledger recheck.

`generation.py` wraps the standard Transformers chat/generation API. It loads one
pinned model lazily and serializes calls. The format library's tokenizer data is
cached, while each request gets a fresh schema parser. `answering.py` handles
evidence aliases, parsing and the authority checks around generation. Generated
text never enters the approval path.

For the validated `standard` profile, `answer_schema` selects disjoint text-with-
citations and null branches. `parse_answer` normalizes them to the existing
public response. `AnswerService` selects the profile default; `Settings` carries
the optional operator override. The bare `generate_answer` helper defaults to
legacy format so old frozen runners retain their behavior. Read
`test_conditional_answers.py` for parser/configuration contracts and the
[v0.6 report](../eval/RESULTS-v0.6.md) for quality limitations and individual regressions.

For evaluation, read `eval/README.md` before the runners. The synthetic suite
tests governance with structured fixtures. The original LongMemEval comparison
tests retrieval only. `eval/full_run.py` adds resumable answers for all 500
questions; `eval/full_score.py` opens reference answers only after predictions
are finalized. The local model judge is an estimate, distinct from the official
GPT evaluator. See [the full protocol](../eval/FULL_PROTOCOL.md).
