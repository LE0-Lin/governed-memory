# Visible pool experiment

Use one PostgreSQL fixture, one Neo4j projection and one OpenFGA store for
all arms. Approve the targets through OPA. Bulk load distractors outside
timing. Change the effective date to expose 256 or 3,072 eligible facts at
a fixed knowledge time. Keep one private and one withdrawn edge in the graph.
Use the fixed questions and answers in visible_pool.py. Never tune the model
or change the questions after seeing retrieval results.

For each size, compare ledger only, Graphiti and a refused Bolt connection.
Use a fresh MCP stdio server per arm. Run the original runtime first, then
the revised runtime in reverse arm order. Use the pinned CPU MiniLM pair,
Python ranking, v2 relevance gate, 2,048 document vectors, 8,192 scores,
k=5, 1,024 evidence tokens. Use one caller. Warm models on a disjoint
single-record date. Run the identical sequence twice, with no cache reset.
Keep the first call including document encoding. Exclude server startup,
data loading, projection and answer generation.

Record all client wall times through decoded MCP responses, actual backends,
graph candidates, visibility results per read and embedding misses. Use
nearest-rank overall P95, first and repeat medians, per-pass positive
Recall@5 by snapshot ID, negative empty counts and unauthorized IDs. Compare
ordered outputs within each arm. Measure MCP server RSS after warm-up,
sample during calls and record process lifetime high-water mark separately.
Exclude database and client memory from process RSS. Measure the cost of the
Neo4j service separately when interpreting graph utility.

Require no unauthorized returns, no errors, identical ordered IDs and reasons
within each arm, and a lower large-pool P95 before accepting an optimization
for that arm. Preserve failures and slowdowns. Graph lift is the matched
difference from ledger only. The same questions recur and are not independent
trials.


## Cache sensitivity follow-up

The original 3,072-row ledger pass re-encoded 1,024 documents after each
initial fill. Repeat both healthy large-pool arms on both builds with
4,096 slots. Keep all other settings, order reversal and identity checks.
Report this separately from the fixed 2,048-slot comparison. It tests the
effect of fitting the working set in the existing bounded cache.

## Reproduction

Use Linux with Python 3.12, the project's models extra, psutil and the
pinned weights in MEMORY_MODEL_CACHE. Set OMP_NUM_THREADS=2,
OPENBLAS_NUM_THREADS=1 and GRAPHITI_TELEMETRY_ENABLED=false. Set
GM_TEST_DATABASE_URL to an empty disposable PostgreSQL database,
GM_TEST_NEO4J_URI and GM_TEST_NEO4J_PASSWORD for a fresh Neo4j service,
GM_TEST_OPA_URL for OPA with the repository policy and GM_TEST_FGA_URL
for OpenFGA. Leave loopback port 1 closed. The server uses /proc for
high-water marks. State contains a live test credential. Keep it private.

Run from the source root with the same interpreter throughout. Use the
runtime from the measured revision for src. Prepare a copy for the baseline
with the [reverse patch](results/visible-pool-2026-12-27/restore-baseline.patch).
Keep both builds on one fixture because snapshot UUIDs break score ties.

```sh
work=$(mktemp -d)
cp -R src "$work/src"
patch -d "$work" -p1 < eval/results/visible-pool-2026-12-27/restore-baseline.patch
export PYTHONPATH="$work/src"
python -m eval.visible_pool setup "$work/state.json"
python -m eval.visible_pool run "$work/state.json" "$work/before" --group healthy
export PYTHONPATH="$PWD/src"
python -m eval.visible_pool run "$work/state.json" "$work/after" --group healthy --reverse
PYTHONPATH="$work/src" python -m eval.visible_pool run "$work/state.json" "$work/capacity-before" --group capacity
python -m eval.visible_pool run "$work/state.json" "$work/capacity-after" --group capacity --reverse
python -m eval.visible_pool run "$work/state.json" "$work/outage" --group outage --reverse
python -m eval.visible_pool_diagnosis "$work/state.json" "$work/diagnosis.json"
python -m eval.check_visible_pool "$work"
```

The archived baseline has two parts because the initial run included a
refused connection between the two healthy sizes. The commands above skip
that long wait. To measure it separately, use the baseline with
`--group outage` in another output directory. To verify the archived calls
without starting services, run
`python -m eval.check_visible_pool eval/results/visible-pool-2026-12-27`.
