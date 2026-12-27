# When relevance filtering discards the right fact

A rate limit answers “How fast can I call Marlin before being throttled?”
It does not specify how many simultaneous requests the service can handle.
The same rate-limit fact scored higher on the second question on **all three**
signals used by v2. Lowering the cutoffs to admit the first would also admit
the second.

We kept the deployed policy unchanged. Two experiments failed the
[predeclared criteria](GATE_TRANSFER.md). The new diagnostic reports the
first failed check and identifies cases where changing cutoffs cannot
separate an answer from an unrelated fact.

## Paired retrieval

Each positive has one gold ID. A hit means it was returned within five items
and 1,024 tokens. A negative passes only if no evidence is returned.
Both runs used the same approved rows within each comparison. Each
new project had only two or three eligible facts so all candidates fit.
The ungated path recovered every new positive and answered every negative.

| Split | v2 hits | Term deletion hits | v2 empty negatives | Term deletion empty | Wrong items before → after |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Development](gate-dev.json) | 11/24 | 13/24 | 35/60 | 35/60 | 49 → 49 |
| [New subjects](gate-test.json) | 16/32 | 19/32 | 43/80 | 41/80 | 85 → 87 |
| Published relevance | 47/48 | 47/48 | 27/32 | 27/32 | 22 → 22 |
| Engineering corpus | 14/14 | 14/14 | 4/6 | 4/6 | 4 → 4 |

The development sweep considered empty results with an explicit subject,
a full score of at least 1.4 and a gain of at least 0.8 over the subject.
Taking the highest score recovered three targets and opened seven negatives.
Requiring a subject-stripped query to score at least −3 against predicate
and value recovered two and opened three. These counts come from the
[development probes](results/gate-transfer/baseline.jsonl).

The selected candidate checked how much the score rose after deleting each
content word. On new subjects it recovered the country, maintenance duration
and reset-link lifetime (indices 7, 22 and 71). It also offered a country
when asked for a city and a log path when asked for the database product
(indices 10 and 59). Correct empty responses for adjacent attributes fell
from 19/32 to 17/32. Removed facts stayed at 16/32 and unknown subjects at
8/16. The score cache recorded 681 pairs against 642 for v2. Median call
time was 71.0 vs 67.4 ms in this single diagnostic pass.

The [second study](gate-keys.json) restricted recovery to explicit field
names. The original gate already hit **24/24** named fields and only
**4/24** free paraphrases. The new rule changed no output, including
47/120 empty negatives. We removed the runtime branch and kept its
[patch](results/gate-transfer/keys.patch). This separate task was designed
after the first failure. Its scores should not be pooled with the first test.

## Why three thresholds cannot resolve these misses

For a short fact with query terms beyond the subject, let F be the full
logit, S the subject logit and P the predicate/value logit. The gate checks
lower bounds on the vector (F, max(S, P), F − S). For Marlin the vectors were

| Question | Full | Anchor | Gain |
| --- | ---: | ---: | ---: |
| Rate before throttling (gold) | −1.54 | −5.26 | 3.72 |
| Simultaneous requests (negative) | 5.55 | −3.61 | 9.16 |

Every lower-bound rule accepting the first vector also accepts the second.
The audit finds such a witness in a previously empty negative for each
miss it can rule out. All three inequalities must hold on **one** candidate.
Each candidate fits the evidence budget. Only global, monotone decisions
on these three features are covered. The bound does not assume a particular
threshold grid.

| Split | Misses | First failed full / anchor | With witness | At most recoverable without breaking any empty negative |
| --- | ---: | ---: | ---: | ---: |
| Development | 13 | 7 / 6 | 12 | 1 |
| New subjects | 16 | 8 / 8 | 15 | 1 |
| Named-field study | 20 | 14 / 6 | 20 | 0 |

The audit rescored all 988 pairs in separate batches, including fields
normally skipped by the prefilter. The resulting v2 lists matched the
original ordered IDs on all 364 questions. One missed positive (Nimbus)
returned a wrong fact instead of an empty list. The bound uses the saved
scores, not rounded table entries. Questions sharing a subject are correlated.
This test measures short-fact retrieval, not generated answers or large-pool
ranking.

## Reproduce

The [input protocol](GATE_TRANSFER.md) was committed at `2d553f7` and the
first candidate at `fea5b65` before scoring new subjects. The second
protocol was committed at `2ae696c`. Windows, Ryzen 9 7945HX, Python
3.12.0, SQLAlchemy 2.0.57, PyTorch 2.15.0+cpu, sentence-transformers 5.7.0,
NumPy 2.5.4. Models and revisions are pinned in
[local_models.py](../src/governed_memory/local_models.py). The first pass
includes cold caches, with one request at a time. No model training.

With development dependencies, verify the [stored measurements](results/gate-transfer/)
and print one JSON record per missed target, including negative indices
and document aliases. No weights or live services are needed.

```sh
python -m eval.check_gate_transfer
python -m eval.gate_audit
```

For fresh scores install the models extra, point MEMORY_MODEL_CACHE to the
pinned weights, leave GM_EVAL_DATABASE_URL unset and use new output paths.

```sh
python -m eval.gate_transfer dev dev.jsonl
python -m eval.gate_transfer test test.jsonl
python -m eval.gate_transfer heldout heldout.jsonl
python -m eval.gate_transfer engineering engineering.jsonl
python -m eval.gate_transfer keys baseline.jsonl --method baseline
python -m eval.gate_audit --rescore fresh-audit
```

To reproduce the discarded named-field variant, apply
`git apply eval/results/gate-transfer/keys.patch` in a separate clean checkout
and run `python -m eval.gate_transfer keys trial.jsonl --method keys`.
Repeat with dev, test, heldout and engineering for the regressions.
The patch is only needed for that experiment. Neither fallback is available
through the deployed MCP server.
