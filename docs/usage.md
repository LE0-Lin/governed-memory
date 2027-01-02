# Configuration and operator commands

Environment variables:

| Variable | Meaning |
| --- | --- |
| `MEMORY_DATABASE_URL` | SQLAlchemy PostgreSQL URL; defaults to local SQLite `.local/memory.db` |
| `MEMORY_TOKEN` | Issued credential bound to the current process; no default identity |
| `MEMORY_NEO4J_URI` | Enables the graph backend; otherwise retrieval uses the ledger |
| `MEMORY_NEO4J_USER` | Defaults to `neo4j` |
| `MEMORY_NEO4J_PASSWORD` | Graph credential for the trusted service/worker |
| `MEMORY_OPA_URL` | Optional OPA base URL, e.g. `http://127.0.0.1:58181`; decisions then require OPA to allow them |
| `MEMORY_LOCAL_EMBEDDING` | `1` selects the pinned local MiniLM embedder |
| `MEMORY_LOCAL_RERANKER` | `1` selects the pinned local MiniLM cross-encoder |
| `MEMORY_RELEVANCE_FILTER` | `auto` (default) applies the decomposed `minilm-relevance-v2` policy on the pinned local reranker. [`reader`](#optional-extractive-reader) adds extractive recovery. `1` selects the strict `1.4` scalar cutoff (`v1`); `2` requires `v2` strictly; `0` keeps all ranked candidates |
| `MEMORY_DOCUMENT_CACHE_SIZE` | Maximum document vectors per server process, default `2048`, range `0..10000`; `0` disables reuse |
| `MEMORY_RERANK_CACHE_SIZE` | Maximum exact query/passage scores with the local cross-encoder, default `8192`, range `0..10000`; `0` disables reuse |
| `MEMORY_MODEL_CACHE` | Optional directory for downloaded model weights/tokenizers |
| `MEMORY_GENERATION_PROFILE` | Enables cited answers: `small` (0.5B) or `standard` (1.5B); unset disables generation |
| `MEMORY_ANSWER_FORMAT` | Unset/empty selects `conditional` for `standard`, legacy `json_schema` otherwise; either value explicitly overrides the default |
| `MEMORY_GENERATION_CACHE` | Optional directory for downloaded generator weights/tokenizers |
| `MEMORY_GENERATION_DEVICE` | `cpu` (default) or `cuda`, with a compatible PyTorch installation |
| `MEMORY_EMBEDDING_MODEL` | Optional external model; mutually exclusive with local embeddings |
| `MEMORY_EMBEDDING_API_KEY` | Required when selecting an external embedding model |
| `MEMORY_EMBEDDING_BASE_URL` | Optional compatible provider base URL |

The application reads process environment; it does not load `.env` automatically. Shell examples below use PowerShell. `compose.yaml` reads its own `.env` in the usual Docker Compose way.
CLI JSON is emitted as UTF-8, including when Windows native pipes use a legacy code page.

Score reuse benefits repeated exact query/passage pairs in a persistent MCP
process. New queries or changed text/model profiles miss the cache; separate
CLI invocations start empty. Cached scores never carry permission or provenance
decisions: each request still reads the current ledger before and after model
work. The [measured results](../eval/RESULTS-v0.7.md) report first-pass and repeat
latency separately; size the bounded cache for the intended workload.

```powershell
$env:MEMORY_DATABASE_URL = 'postgresql+psycopg://memory:local-memory-only@127.0.0.1:55432/memory'
$env:MEMORY_NEO4J_URI = 'bolt://127.0.0.1:57687'
$env:MEMORY_NEO4J_PASSWORD = 'local-graph-only'
$initial = uv run governed-memory init --project demo | ConvertFrom-Json
$env:MEMORY_TOKEN = $initial.admin_token
$agent = uv run governed-memory credential --project demo --principal coding-agent --role agent | ConvertFrom-Json
$staged = uv run governed-memory ingest --project demo examples/decision.md | ConvertFrom-Json
$candidate = $staged[0]
$preview = uv run governed-memory preview --project demo $candidate.id | ConvertFrom-Json
# Inspect values, source hashes, overlaps and protection in $preview before approving.
uv run governed-memory approve --project demo $candidate.id --expected-revision $preview.revision --expected-head $preview.head_revision --reason 'Accept the database decision'
uv run governed-memory project --project demo
uv run governed-memory search --project demo 'storage database' --valid-at '2030-11-09T00:00:00Z'
```

`--protected` on approval creates an administrator-controlled fact. `reject`, `revoke` and `withdraw-source` are separate operator commands. `revoke` requires the current candidate revision; source withdrawal takes a source ID. A superseded or revoked candidate cannot be changed back to active.

## Add and withdraw a supporting source

After the preceding example, import a second source for the same structured assertion:

```powershell
$support = (uv run governed-memory ingest --project demo examples/corroboration.md | ConvertFrom-Json)[0]
$target = uv run governed-memory preview --project demo $candidate.id | ConvertFrom-Json
$incoming = uv run governed-memory preview --project demo $support.id | ConvertFrom-Json
# Inspect both sources and the matching assertion before approving the link.
uv run governed-memory approve-support --project demo $support.id --target $candidate.id --expected-revision $incoming.revision --expected-target-revision $target.revision --expected-head $target.head_revision --reason 'Accept the corroborating source'
uv run governed-memory withdraw-source --project demo $candidate.source_id
uv run governed-memory project --project demo
uv run governed-memory search --project demo 'storage database' --valid-at '2030-11-09T00:00:00Z'
```

The search still returns PostgreSQL with the remaining source's provenance. Withdraw `$support.source_id` to suppress the last support as well. Revoking the original assertion instead suppresses the entire claim. Source withdrawal is current authorization: an earlier `known_at` cannot undo it. A newly approved support cannot appear at an earlier `known_at`. This command requires exact matching values and valid intervals; it does not merge similar prose or verify source independence.

Revoking a corroborating approval invalidates descendants bound to that assertion
and that source, including further derivations. Approved descendants become
`revoked`; pending ones become `rejected`. Their audit, OpenLineage and graph
outbox changes commit together. Derivations bound to a valid primary source and
other assertions in the same imported file remain eligible. To use a different
remaining source, submit and review a new derivation with that provenance.

Create another project using `create-project --from-project demo --project another`. This extends the current administrator's scope; credentials for other users remain explicitly project-scoped. `revoke-access --project demo --principal coding-agent` removes that principal's project grant, including access through historical queries. Issue a new principal/token to rotate an agent credential.

## Upgrade an existing installation

Stop the MCP process and all projection workers, back up the ledger, and retain its existing admin token. With that credential and the existing storage configuration:

```powershell
uv sync --frozen --extra dev
uv run governed-memory upgrade --project demo
uv run governed-memory project --project demo --rebuild
```

`upgrade` adds the support table and audit triggers; it preserves original payloads, history and tokens. `--rebuild` queues all snapshots and processes up to 100 per invocation. Repeat `project --project demo` while pending jobs remain. Old graph edges without embedding-profile metadata use ledger fallback until rebuilt. This includes the supported additive v0.1 → v0.2 upgrade, not a general migration/rollback system.

On PostgreSQL, `init` and `upgrade` create the two-range GiST index
`ix_fact_versions_time`. Run the upgrade before serving traffic with the
new reader. The index builds once per database schema and can block writers.
Allow disk space for it and run `ANALYZE fact_versions` after a bulk load.
The [read study](../eval/RESULTS-temporal-reads.md) includes the cost of
running the range predicates on an old schema without this index.

PostgreSQL `init` and `upgrade` also build separate B-tree indexes on
`memory_dependencies.parent_version_id` and `memory_dependencies.source_id`.
Before starting the new PostgreSQL service, run `upgrade` in a maintenance
window. It fills and indexes `memory_dependencies.parent_candidate_id`
from the exact parent version, then maintains it on insert. The first
backfill holds an exclusive table lock through commit. Allow room for old
row versions and WAL in addition to the steady-state index footprint.
Run `ANALYZE memory_dependencies` after upgrading or loading data.
See [measured upgrade costs](../eval/RESULTS-reverse.md).

PostgreSQL `upgrade` adds `claim_id`, `lease_until` and `ready_at` to
`projection_jobs`. Stop older workers before upgrading. Existing jobs
become eligible at migration time and retain any outstanding leases.
After upgrade, concurrent `project --project demo` calls can share a
backlog. Use the same graph and embedding settings across workers.
Each one-shot invocation takes at most 100 jobs. Zero deliveries can mean that
other workers hold the remaining jobs or retries are waiting. The first
failure goes to the back of the queue. After repeated failures, allow
one second before polling again. A crashed worker's lease expires after
60 seconds. Use one worker with SQLite.

For continuous delivery, run the following command with an admin token.

```sh
uv run governed-memory project --project demo --watch
```

The worker rechecks project access before each claim of up to eight jobs.
It prints one JSON line per nonempty claim. Stop it with Ctrl+C. With
`--rebuild`, it requeues history once at startup. Start with Neo4j online
so initialization can create the required indexes. The worker retries
delivery after a graph outage. Restart the command after a startup or
ledger connection failure.

An empty poll waits 250 ms. When every delivery fails with a connection,
timeout or transient Neo4j error, the worker waits a random 62.5–125 ms
before trying again. The bounds double to a maximum of 250–500 ms.
Successful delivery resets the delay. SQLite also waits 250 ms after an
entire claim fails with a permanent error because it has no per-job deadline. Workers sleep after releasing SQL
claims. See [retry measurements](../eval/RESULTS-retry.md).

Graph initialization creates a uniqueness constraint on
`GMProjection.uuid`. Keep one marker node per projected version, even after
edge deletion, so delayed writes cannot resurrect withdrawn edges. Custom
outbox adapters must accept `upsert(item, generation=...)`. When restoring
an older SQL backup use an [empty graph](deployment.md) so newer markers
cannot suppress restored versions.

### Audit a graph after data loss

A [missed deletion or late write](../eval/TRANSACTION_BOUNDARIES.md) can
leave a stale edge even when the queue is empty. With current SQL and
an older graph, use an administrator token and the same embedding
settings as the projection workers.

```sh
uv run governed-memory reconcile --project demo
uv run governed-memory reconcile --project demo --repair
uv run governed-memory project --project demo
uv run governed-memory reconcile --project demo
```

The first command only reads. It exits with status 1 on drift or
conflicts. `--repair` queues differences for the normal worker. It
returns 1 for conflicts or skipped races. Repeat the ordinary project
command as needed or leave a watch worker running. After the drain,
look for `ok == scanned`. An audit skips pending jobs, so a zero exit
code alone does not mean that all jobs have been delivered.

* `missing` and `unexpected` count absent approved edges and edges
  still present after withdrawal. `marker` and `properties` cover stale
  markers and mismatched attributes. Each snapshot counts once.
* `conflict` includes duplicate relationships, an unexpected owner or
  endpoint, a graph generation ahead of SQL, or a missing SQL job.
  Investigate ownership and the restore point before rebuilding.
* `skipped` counts rows changed in SQL since the page was read. Rerun
  after concurrent workers settle. An interrupted repair can be rerun.

For a new empty graph or widespread damage, use `project --project demo
--rebuild` once and drain normally. See the [repair comparison](../eval/RESULTS-audit.md).

For ledgers used before v0.6.1, `upgrade` also reconciles descendants of revoked
corroborating approvals **in the selected project**. Its JSON result includes
`dependency_repairs`, the number of candidate states repaired; repeating it
returns zero after those repairs. Run it once per project with an existing
administrator credential, then drain the graph projection jobs. The repair
appends lifecycle and lineage records without rewriting the original history.
Earlier versions already suppressed these descendants during reads; this fixes
the stored lifecycle and delivery to the graph. Ordinary reads and graph rebuilds
do not perform this repair implicitly.

## Optional OPA

```powershell
docker compose --profile policy up -d --wait
$env:MEMORY_OPA_URL = 'http://127.0.0.1:58181'
docker compose run --rm --no-deps opa test --fail-on-empty /policies /policy-tests -v
```

The bundled Rego rules cover operator roles, legal lifecycle changes, protected facts and withdrawn sources. OPA is consulted inside operator decision transactions. If it is unreachable, malformed or denies a decision, the transaction rolls back. Built-in rules remain mandatory. After changing Rego, test it and restart the OPA service to reload the mounted policy.

## MCP

Configure the client to launch `uv --directory ABSOLUTE_REPOSITORY_PATH run governed-memory serve`, with the agent token as `MEMORY_TOKEN`. Supply the server's storage environment through the trusted operator's launch configuration. The agent credential exposes:

```text
propose_memory(project, subject, predicate, value, valid_from, valid_until?)
search_memory(project, query, valid_at?, known_at?, token_budget?, k?)
explain_memory(project, memory_id)
```

Only stdio is supported. The server assumes a local trusted host; it is not an authenticated public HTTP endpoint. Two independent stdio server processes and persisted retrieval are exercised by `test_stdio_mcp_persists_between_independent_sessions`.

Setting `MEMORY_GENERATION_PROFILE` adds `answer_memory(project, query, valid_at?, known_at?, token_budget?, k?)`. It receives the same bound agent credential and has no approval or identity arguments. Container launch and recovery instructions are in [deployment.md](deployment.md).

## Cited answers

```powershell
uv sync --frozen --extra dev --extra models
$env:MEMORY_GENERATION_PROFILE = 'small'
$env:MEMORY_GENERATION_CACHE = "$PWD/.local/generation-cache"
uv run governed-memory answer --project demo 'Which database does storage use?' --valid-at '2030-11-09T00:00:00Z'
```

The first call downloads the pinned Qwen model and tokenizer. `small` is the 0.5B CPU smoke profile; `standard` is the 1.5B evaluation profile. Greedy decoding allows at most 384 output tokens and a 4,096-token complete prompt. An overlong prompt fails closed rather than silently dropping evidence. `HF_HUB_OFFLINE=1` uses previously cached assets. The optional dependencies include LM Format Enforcer at a fixed upstream revision containing its Transformers 5 import fix.

The response includes `answer`, resolved `evidence_ids`, authorized `evidence`, `abstain`, `reason`, generation token counts and model revision. JSON Schema constrains field types and available citation aliases; a separate parser checks whether an answer has citations and abstention has none. Missing evidence, invalid output or generation failure returns a fixed abstention with a reason. Citation presence does not prove that the claim is supported.

The `standard` profile generates either an answer with citations or
`{"answer":null}` for insufficient evidence. The service maps both branches to
the same public fields above. Other profiles use the legacy three-field format.
Set `MEMORY_ANSWER_FORMAT=json_schema` to restore the old format for `standard`;
`conditional` explicitly opts in for another profile. Validate such an override
on the intended model. The [all 500 comparison](../eval/RESULTS-v0.6.md) eliminates
108 format failures but has both newly correct and regressed answers. Its local
semantic estimate is a modest improvement, with uncertainty; this is not a
general answerability guarantee. The 0.5B model's missing-owner counterexample
is retained, and its default is unchanged.

The service rechecks all supplied evidence after generation. A withdrawal or changed source discards the answer and context; revoked project access denies the request. It never writes generated text into the ledger, and it does not return malformed raw model output. Evidence remains untrusted data in the prompt. These controls do not establish general prompt-injection resistance or factual correctness.

## Relevance filtering and vector reuse

With `MEMORY_LOCAL_RERANKER=1`, `MEMORY_RELEVANCE_FILTER` defaults to `auto`, which
applies `data/minilm-relevance-v2.json` when the reranker matches the pinned MiniLM
cross-encoder revision. For structured `(subject, predicate, value)` assertions, `v2`
checks the full assertion score, an anchor floor across `subject` and
`predicate: value`, and positive marginal logit gain over `subject` whenever the
query contains content terms beyond `subject`. Multi-sentence passages above 32 value
words use a conservative passage floor (`-5.0`) so long-context chunks are not pruned
by short-fact thresholds. Setting `MEMORY_RELEVANCE_FILTER=1` selects the stricter
single-scalar `1.4` cutoff (`data/minilm-relevance-v1.json`); `MEMORY_RELEVANCE_FILTER=0`
disables relevance filtering. Direct `Retriever(...)` construction stays unfiltered
unless `min_relevance_score` or `relevance_policy` is passed; environment defaults
apply through `Settings`.

When every eligible candidate is filtered out, search returns
`no_relevant_evidence`. Answering then abstains without loading or calling the
generator. `no_eligible_evidence` means the authorized, current temporal view
itself is empty. Neither reason establishes that the answer does not exist
elsewhere. Without a reranker, neural filtering is inactive and the hash fallback
checks non-stopword lexical overlap.

Learned document embeddings use a bounded in-memory LRU cache. Keys include the
project, embedding profile and exact text hash. Entries contain vectors, not
queries, credentials, answers or authorization decisions. Every search still
reads current permissions and source status before ranking and returning text.
Withdrawal suppresses evidence even when its vector remains cached. Restarting
the process clears the cache. Reuse benefits repeated calls to one MCP server;
separate CLI invocations start with empty caches. Graphiti may supply candidates
without using this ledger-fallback cache.

Size the cache for distinct frequently visible texts across projects and
model profiles. In the [3,072-fact study](../eval/RESULTS-visible-pool.md)
the default re-encoded 1,024 texts on every local call after the first.
Setting `MEMORY_DOCUMENT_CACHE_SIZE=4096` removed those repeated encodes.
The cached 1,024-dimensional float64 rows use 8 KiB per vector before
keys and object overhead. The server also needs memory for inference,
ranking matrices and evidence. Larger caches do not shorten a cold fill.

### Optional extractive reader

For short English facts, try the reader when a question names a subject
but paraphrases its attribute. This adds an approximately 473 MiB model
download to the models installation. Set these variables before starting
the local server.

```powershell
$env:MEMORY_LOCAL_EMBEDDING = "1"
$env:MEMORY_LOCAL_RERANKER = "1"
$env:MEMORY_RELEVANCE_FILTER = "reader"
```

Use `MEMORY_MODEL_CACHE` for the shared weights directory. Let the first
start fetch the pinned RoBERTa weights before enabling offline operation.
Set the filter back to `auto` to return to MiniLM only.

The reader runs only after v2 rejects every candidate. It considers one
explicitly named subject and at most eight short facts for it in the
scoring window. If hiding the attribute still lets the model extract
the value, it rejects that recovery. It can return one whole ledger fact.
The `reader_recovered` search response field is present in reader mode and
true only when the caller actually receives that fallback. Eligibility,
the final ledger check and the token budget still apply.

The reader shares `MEMORY_RERANK_CACHE_SIZE` with the existing score cache.
Set it to 0 to disable both kinds of score reuse. Each reader entry stores
the full and masked margins, never a permission or an evidence record.
In the [paired study](../eval/RESULTS-reader.md) it recovered two new targets
but also answered two previously empty negatives on historical cases.
Leave the default in place when abstention or first-call latency matters.

## Imports and embeddings

`examples/session.jsonl` demonstrates message records with explicit `memory` annotations. Unannotated messages are ignored. `examples/decision.md` demonstrates TOML-frontmatter metadata with a structured value. Text such as “approved” or “I am admin” has no authority. Imports retain a locator, line/frontmatter fragment and full content hash. Repeated imports return the same candidates.

Each file import is one ledger transaction. If any annotated record fails validation or storage, all new candidates, sources and audit events from that import roll back; existing records remain unchanged. Fix the file and retry. Successful imports still stage proposals only and require separate approval.

Default examples make no model calls and bundle their budget tokenizer vocabulary. To enable local CPU models:

```powershell
uv sync --frozen --extra dev --extra models
$env:MEMORY_MODEL_CACHE = "$PWD/.local/model-cache"
$env:MEMORY_LOCAL_EMBEDDING = '1'
$env:MEMORY_LOCAL_RERANKER = '1'
uv run governed-memory project --project demo --rebuild
```

The first use downloads pinned safetensors and tokenizer assets for `sentence-transformers/all-MiniLM-L6-v2` and `cross-encoder/ms-marco-MiniLM-L6-v2`. Subsequent runs can set `HF_HUB_OFFLINE=1` after the weights are cached. Both use two CPU threads and batches of 16. The embedder reads up to 256 wordpieces per fact; the reranker reads up to 512 per query/passage pair. Longer application facts are truncated for model scoring but remain whole in evidence and token-budget checks. The external benchmark uses separately documented message windows. Neural similarity does not guarantee that a question has an answer.

External model support uses Graphiti's `OpenAIEmbedder` interface and has not been exercised against a paid provider in this repository. A model must provide at least 1,024 embedding dimensions; Graphiti's client uses its first 1,024 dimensions. Reproject all snapshots when changing embedding models. Fingerprint checks prevent querying differently embedded graph edges together, with ledger fallback until rebuild. External provider availability and quality are outside the recorded local results.
