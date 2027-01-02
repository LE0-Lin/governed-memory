# Ledger, time and trust

## Data flow

```mermaid
flowchart LR
  A[Annotated session / ADR / MCP proposal] --> S[Staging candidate]
  S --> P[Operator previews fact and change set]
  P --> T[PostgreSQL transaction]
  T --> L[Versioned facts and audit events]
  T --> Q[Durable projection jobs]
  Q --> G[Graphiti direct node and edge APIs]
  G --> N[Neo4j projection]
  L --> F[Current ACL + withdrawal + two-time eligibility]
  F --> R[Hybrid retrieval constrained to eligible IDs]
  N --> R
  R --> V[Recheck authority, fill missing projection hits, pack evidence]
```

`Source` records a locator, fragment, SHA-256 digest, receipt time and optional audience. Stable candidate IDs make repeated imports idempotent. A candidate has a stable logical fact ID derived from project, subject and predicate. Import does not extract arbitrary facts from prose: JSONL messages carry explicit `memory` annotations; Markdown ADRs use TOML metadata. These are structural formats, not semantic chunking.

## Two time axes

Every approved fact snapshot has UTC half-open intervals `[valid_from, valid_until)` and `[system_from, system_until)`. `valid_at` asks when the fact was effective; `known_at` asks what the service had recorded as approved by that time. Both default to one captured request time. Naive timestamps are rejected.

On an overlapping approval, the transaction closes the previous system-time snapshot, preserves any left/right valid-time slices, and inserts the newly approved snapshot. A correction received on November 12 but effective on November 10 therefore cannot change a query with `known_at=November 11`. Finite corrections restore the previous value outside the corrected interval. Original payloads and historical snapshots cannot be silently rewritten through normal SQL updates; database triggers also preserve the audit log and legal state transitions.

Search metadata follows the same knowledge boundary: a snapshot closure recorded after `known_at` is returned as unknown (`system_until: null`), rather than exposing the date of a later correction. `explain_memory` is a separate current-audit view; it is not an as-of query.

Candidate states are `proposed → active/rejected`, `active → superseded/revoked`, and `superseded → revoked`. Superseded candidates can support historical or retained interval slices. Retrieval uses the two interval predicates rather than current `state == active`. Re-enabling a rejected or revoked assertion requires a distinct candidate/version; reimporting the same source does not resurrect it.

Current source withdrawal, credential/project access and source audiences override historical visibility. An old `known_at` cannot restore access. This intentionally means that an audit view reconstructed today can omit evidence that has since been withdrawn; it is not an immutable snapshot of a past user's authorization.

### Correcting one slice of a decision

Suppose a team approves Python 3.12 for January through May. An exception in
February splits that approval into January and March–May snapshots. A build
plan approved **after** the split depends on the ID of its particular snapshot.
Correcting January closes only the January snapshot. Its build plan and any
deployments derived from that plan lose their evidence. The March–May plan
keeps its original snapshot, provenance and approval.

The ledger finds direct dependencies on the closed snapshot IDs, then walks
the downstream candidates in the same transaction. It revokes approved
descendants, rejects pending proposals and queues graph and lineage updates.
A partial replacement still closes the entire input snapshot. A newly created
slice with identical text cannot take its place without review. Revoking a
whole assertion or withdrawing a bound source still reaches every affected
slice. The change does not reactivate previously revoked plans.

PostgreSQL corrections use one recursive seed for the batch. It matches
only the exact closed snapshots. Each reached candidate enters the result
before expansion, including proposals with no versions. The recursive
`UNION` visits each candidate once. For downstream hops a B-tree on
`memory_dependencies.parent_candidate_id` finds children across all
versions. A PostgreSQL insert trigger copies the immutable owner of
`parent_version_id` onto each edge. Closing a version never changes that
owner. Starting the walk at the owner would incorrectly invalidate siblings.
See the [write and storage comparison](../eval/RESULTS-reverse.md).
Other loss types and SQLite still walk one level at a time. See the [index comparison](../eval/RESULTS-dag.md)
and [prepared plan study](../eval/RESULTS-history.md).

On PostgreSQL the project lock covers discovery, the state update and
both outboxes. Invalidation uses the updated revisions to write one audit
record and one lineage event per changed candidate. Multiple paths to the
same candidate trigger one transition. Distinct historical candidates of
one fact can each advance the head. See the [calendar cases](../eval/SNAPSHOT_CORRECTIONS.md)
and [approval measurements](../eval/RESULTS-approval.md).

A replacement can indirectly depend on what it retires. For example, a
driver plan cites the approved database, then a proposal cites the driver
plan to change that database. The ledger checks whether the proposed
replacement lies in the invalidation set. If so the entire approval rolls
back. Try the [offline example](../examples/decision_feedback.py).

### Reading a consistent snapshot

PostgreSQL uses a GiST expression index on the two timestamp ranges. Both
containment predicates must match the same row. A null upper bound leaves a
range open. SQLite uses equivalent comparisons. The reader fetches up to
1,024 snapshots at a time, then loads provenance without source bodies and
checks the dependency closure. Large ID sets travel in one PostgreSQL array
or through SQLite's `json_each`. The returned evidence list still grows with
the number of eligible facts.

Each PostgreSQL visibility check runs in a separate repeatable-read
transaction. Its local grants, facts, supporting sources and dependencies
come from one committed snapshot, including across fetch batches. A concurrent
withdrawal can commit while this read finishes. The next check observes
that change. No read transaction spans a graph lookup or model inference.
Preview also reads the candidate history and fact head together.

## Approval boundary

The MCP process's credential is bound by server environment. Tool arguments cannot claim a different identity, role, approval or protection status. The CLI checks the same credential store; knowing a candidate UUID does not grant access. Tokens are random and only SHA-256 token hashes are stored.

An approver sees structured values and overlapping versions with their sources.
Approval requires both the candidate revision and logical fact-head revision
returned by `preview`. PostgreSQL serializes writes to decisions within a
project, including writes to different facts. A queued writer checks its role
after acquiring the project lock and holds a shared row lock on its local
grant until commit. Revocation can
finish first and deny the write, or wait for an authorized write to finish.
OpenFGA checks still run separately. The exclusive project lock and head
check protect the reviewed change set. A slow external policy check adds to the time other
writers in that project wait. Protected fact changes and protected-source
withdrawal require an administrator.

On PostgreSQL a single proposal takes the same project key in shared
mode. It locks the writer grant, then takes one exclusive advisory lock
on the source identity before looking up the source and candidate. Even a
missing source has a lock key. The two-integer source keys occupy a separate
namespace from bigint project keys. Hash collisions can serialize unrelated
requests but never determine row identity. Under READ COMMITTED the next
statement sees the preceding writer's commit. Multi-item imports take the
exclusive project lock, so opposite input orders cannot deadlock on source
keys. See the [writer experiment](../eval/RESULTS-write-locks.md).

The built-in policy is always enforced. When `MEMORY_OPA_URL` is configured, the service also asks the bundled Rego policy to allow the decision. The server constructs policy input from authenticated roles and stored state. An unavailable OPA service or a response other than boolean `true` prevents the transaction from committing; there is no permissive fallback. OPA can restrict the built-in rules, but cannot relax them.

Candidates never call Graphiti `add_episode` or `add_triplet`: extraction, resolution and contradiction handling could otherwise alter trusted relationships before review. Only committed approved snapshots are projected, using stable snapshot UUIDs and explicit node/edge saves. Graphiti does not decide approval or authoritative temporal history. Nodes have no synthesized cross-source summaries, and retrieval returns ledger text rather than graph text.

## Corroborating sources

`approve-support` links a staged candidate to an already approved assertion. Subject, predicate, value and the entire original valid interval must match exactly. The operator supplies both candidate revisions and the shared fact-head revision. Approval appends an immutable support link and audit events without creating a second timeline. It does not infer that two documents are independent or that a claim is true. Support chains are rejected.

Every returned source must independently satisfy current withdrawal and audience restrictions. Its receipt and support approval must also be no later than `known_at`. Sources are loaded in batches. A withdrawn or inaccessible primary source is replaced in response provenance by an eligible supporting source; the excluded source's locator, hash and fragment are not returned. Later support cannot make an assertion visible in an earlier knowledge view.

Withdrawing one source suppresses only that source. The assertion remains visible while another approved source passes the caller's checks. Revoking the root assertion suppresses the assertion and all its support; revoking a supporting candidate removes only that support. These actions queue affected historical snapshots for reprojection. When the last usable source disappears, projection processing removes the edge. Authoritative reads enforce withdrawal before the worker catches up.

## Projection and retrieval

Approval and outbox jobs commit in one SQL transaction. Jobs keep attempts,
generation and completion state. Failed graph operations retain pending work.
Requeueing increments the generation and clears completion in the same
SQL update. Direct acknowledgements count as attempts. They cannot change a newer
generation or reopen a successful delivery of the same generation.

A withdrawn assertion can have edges for closed historical versions.
PostgreSQL uses the project writer lock to serialize creation and repair,
updates jobs directly from matching versions, then inserts missing jobs
at generation zero. Worker acknowledgements can still race the update.
Each superseded slice keeps its own lineage event and delivery record.
See the [approval write profile](../eval/RESULTS-commit.md) and the
[concurrent withdrawal replay](../eval/TRANSACTION_BOUNDARIES.md). Replays upsert
the same edge UUID. Use `--rebuild` to repopulate a fresh graph.

PostgreSQL workers claim rows with `FOR UPDATE SKIP LOCKED` and commit
a batch UUID and a 60-second lease before loading evidence. The read
uses a repeatable snapshot and filters by claim UUID. No SQL transaction
spans graph I/O. Receipts must match both the UUID and the generation.
Requeueing clears the lease immediately. If a worker stops, another can
reclaim the batch after expiry. A slow worker can outlive the lease, so
delivery remains at least once. Superseded claim receipts are ignored.

PostgreSQL schedules claims by `ready_at` with a UUID tie breaker.
The timestamp is assigned by the database when work is queued. A failure
moves that job behind already waiting work. Further consecutive failures
make it eligible one second later. New arrivals cannot continually jump
ahead of an eligible retry. A generation change clears both the lease
and any delay. Workers can still finish out of order. The [stream study](../eval/RESULTS-stream.md)
measures this policy under continuous traffic and forced graph rollbacks.

For a PostgreSQL claim the built-in adapter handles withdrawals first.
It locks markers in UUID order and checks each generation before deleting
edges in one transaction. Inserts and updates use separate transactions.
The adapter prepares at most 16 snapshots before opening each transaction. It locks the markers in UUID order and passes only accepted
generations to Graphiti's node and edge `UNWIND` queries in that transaction.
Shared subjects use one node per UUID. A failed embedding leaves that
item pending. A graph outage leaves its entire chunk pending. For an explicit
Cypher type or constraint error, the worker retries each prepared row
individually to isolate the rejected input. Other chunks can commit. SQL receipts follow the whole claim, so a crash may
replay multiple committed chunks. See the [transaction measurements](../eval/RESULTS-batch.md).

Custom upsert adapters keep individual writes. The [drain study](../eval/RESULTS-drain.md)
measures concurrent deletion workers. The [retry study](../eval/RESULTS-retry.md)
covers mixed claims and backoff. Ordering applies inside a claim. It does
not grant newer withdrawals global priority over earlier queued work.

Reconciliation walks project snapshot IDs in pages of 256. Each page
uses the same source and dependency resolution as delivery, including
withdrawal and closed historical intervals. A completed receipt cannot
prove that the edge still exists. A matching marker cannot prove that
the edge properties survived. The audit reads both over Bolt after
closing the SQL session. For repair, a new transaction checks admin
access, locks the candidate jobs and reopens only matching completed
generations. The normal worker writes the graph. Pages commit independently.
Concurrent inserts behind the cursor require another pass.

The scan covers ledger-known relationship UUIDs, marker generations,
endpoints, names, evidence metadata, bitemporal fields, embedding profile
and vector presence. It does not compare vector values, enumerate graph-only
UUIDs or remove unused nodes. The [audit experiment](../eval/RESULTS-audit.md)
compares full rebuilds with these selective writes.

The ledger checks project access, audience, withdrawal, approval and both
time intervals before candidate generation. Graphiti searches the eligible
edge UUIDs for the project and embedding profile. A refused Bolt connection
during the profile check falls back to local ranking. Later Graphiti calls
can still retry.

Graph hits precede local fill. With a cross-encoder, 50 distinct graph hits
that pass a fresh ledger check occupy every scoring slot. The retriever
can skip local ranking in this case. Otherwise it refreshes the eligible
set and ranks missing hits locally. After encoding, it rechecks the scoring
window and expands the read if a withdrawal opened a slot. Without a
reranker the tail stays available for token packing. A final read supplies
current evidence and provenance before serialization on every path.

Offline retrieval combines BM25 (`rank-bm25`) and cosine similarity by
reciprocal rank fusion. The 1,024-dimensional lexical hash fallback can
abstain without lexical overlap. Optional MiniLM embeddings have 384
dimensions. Zero padding preserves cosine similarity at the graph's existing
width. With the pinned MiniLM reranker, the default relevance gate scores
a structured assertion and its parts separately. Longer passages use a
different floor. The [recorded tradeoffs](../eval/RESULTS-v0.9.1.md) include
a loss in passage recall. External embeddings can be injected separately. These options do not establish general relevance or prompt-injection defense.

Each graph edge records an embedding-profile fingerprint. Before vector search, an explicit query restricts eligible UUIDs to the configured profile. An older or differently embedded edge is filled from the ledger instead of compared in the wrong vector space. Rebuild the projection after switching models. Model revisions and inference limits are in `local_models.py`; downloads are optional and remote model code is disabled.

The budget covers the complete serialized `evidence` array, including IDs, text and source metadata, using the vendored `cl100k_base` vocabulary. Facts are included whole or omitted; text and provenance are not truncated apart. Response envelope, MCP framing, the query and any downstream answer are outside that evidence budget. Special-token spellings in source text are counted as ordinary untrusted text.

## Answer generation

```mermaid
flowchart LR
  R[Retrieve authorized evidence] --> C[Recheck complete prompt context]
  C --> M[Pinned local model with JSON Schema constraints]
  M --> P[Parse answer and resolve citation aliases]
  P --> A[Recheck all prompt evidence and current access]
  A --> O[Return answer and evidence]
  A --> D[Discard changed evidence and answer]
```

The optional answer path shares retrieval eligibility and evidence budgeting.
The complete chat prompt also has a separate model-token limit; an overlong
prompt fails closed. Only question/date and evidence text/dates enter generation.
Short aliases map back to returned snapshot IDs. The schema constrains structure
and possible aliases, and the parser requires citations for an answer and none
for abstention. These checks do not establish citation entailment or truth.

Before returning text, the service compares the complete supplied context with
current ledger visibility, including uncited evidence. A source or metadata
change discards the answer and evidence; revoked project access denies the
request. Missing evidence, generation exceptions and malformed output produce a
fixed abstention with a reason. Application responses omit raw model text; the
public-data benchmark explicitly retains it. Generated answers never
write candidates, facts or approval events.

## Operational limits

- PostgreSQL is the persistent/concurrent backend. SQLite is for single-writer demos and deterministic checks.
- Project filtering currently loads eligible evidence before ranking; this is not a large-scale retrieval architecture.
- Stdio is a local transport. An agent with access to the server's host, SQL credentials or operator token is outside the credential-bound tool threat model. Operator credentials must not be put in agent configuration.
- Withdrawal is logical suppression. Audit rows and stale graph copies may remain until the controlled worker runs; physical/backup erasure is not implemented.
- External embedding models can receive approved text through an explicitly configured provider. No paid-provider quality or latency result is supplied. Local model inference stays on the host after downloading weights.
- `upgrade` adds the v0.2 support table and triggers while preserving v0.1 rows. Recovery uses PostgreSQL's dump/restore tools and graph reconstruction; [the local container path](deployment.md) is tested. General schema migration, rollback and distributed failover are outside this version's scope.
