# Checking whether a fact answers the requested attribute

A cross-encoder can rank an on-topic fact highly even when it answers the
wrong question. On earlier cases [changing its cutoffs alone](RESULTS-gate-transfer.md)
could recover at most one of 16 misses without breaking a correct abstention.
We tested an independent extractive QA model on 20 new subjects.

**Keep v2 as the default.** The optional reader recovered two more targets
without opening a negative on the new split. It also required about 511 MiB
more peak process memory and produced two new false returns on earlier
hard-negative sets. See [configuration](../docs/usage.md#optional-extractive-reader).

## What changes a decision

The [protocol](READER_PROTOCOL.md) and [test inputs](gate-reader-test.json)
were committed at `745ddd9` before inference. [Development selection](results/answerability/selection.json)
was committed at `8251ed0` before testing. The developer split used 12
different subjects. Each project contains a related attribute and a
sandbox variant with another value. A second project omits the target.
The corpus is synthetic and was written by the implementer.

The reader uses [deepset/roberta-base-squad2](https://huggingface.co/deepset/roberta-base-squad2)
at revision `adc3b06f79f797d1c575d5479d6f5efe54a9e3b4`. The model has
its own tokenizer, weights and no-answer decision. It scores the question
and a sentence rendered from a short fact. The best ordered context span
must fall within the value. Its start and end logits must beat the no-answer
pair by at least 6. Replace the predicate with “setting” and repeat.
If the best span still lies in the value and beats no answer, veto recovery.
A missing margin in the traces means the top answer was outside the value
or no valid span existed. The reader never supplies the text returned to
the caller.

For “What is the target RPO for Puffin?” the recovery point objective
scored +7.46, falling to −1.85 without the predicate. The recovery time
objective scored +5.83. The other recovery was the team maintaining
Granite packages (+7.55 and −4.86). The control also has a cost. It
vetoed a correct encoding answer for Thistle along with an incorrect
answer about byte order. The [individual traces](results/answerability/reader-test-contrast.jsonl)
contain both scores.

## Single-process search on the held-out split

Each arm used its own process and two passes over the same 140 questions.
The table counts each question once. Every pass returned identical ordered
IDs within each arm. A hit means the target was present in the packed list.
A negative passes only if the response is empty. Wrong items include
extra results on positive questions. No time or quality denominators
include generated answers.

| Method | Hits@5 | Empty negatives | Wrong items | Empty adjacent / removed / absent subject |
| --- | ---: | ---: | ---: | --- |
| v2 | 16/40 | 60/100 | 96 | 21/40 · 26/40 · 13/20 |
| Reader alone, margin 12 | 16/40 | 60/100 | 96 | 21/40 · 26/40 · 13/20 |
| Reader with control, margin 6 | 18/40 | 60/100 | 96 | 21/40 · 26/40 · 13/20 |

The reader-alone arm had no safe gain on development and used the
prespecified diagnostic cutoff. For a matched-margin comparison, replaying
its saved scores at 6 after selection would recover five targets and open
two negatives (indices 45 and 73). No cutoff was reselected. The controlled
reader met the predeclared minimum of two newly hit subjects. These are
two observations, not evidence of a stable five-point improvement.

| Method | Load s | First median / P95 ms | Repeat median / P95 ms | Mean CPU ms first / repeat | Peak MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| v2 | 4.98 | 64 / 90 | 20 / 23 | 230 / 99 | 776 |
| Reader alone | 5.73 | 94 / 172 | 49 / 129 | 382 / 315 | 1,327 |
| Reader with control | 5.47 | 120 / 229 | 61 / 202 | 431 / 336 | 1,287 |
| With control and shared cache | 5.05 | 97 / 200 | 18 / 19 | 408 / 70 | 1,295 |

The last row is a separate [cache follow-up](results/answerability/followup.json).
It matched all 280 uncached outputs. The repeated pass required zero
reader batches, down from 70. The warm result depends on identical queries
and a working set that fits. First-pass differences include host variation.
CPU time sums process threads. On Windows the process timer is coarse,
so only means are reported. Peak working set includes imports and models.
The extra safetensors file occupies 496,254,442 bytes on disk.

Measurements used Windows, Ryzen 9 7945HX, Python 3.12.0, PyTorch 2.15.0+cpu,
Transformers 5.22.2, psutil 7.2.2, two Torch inference threads, SQLite
and Python ranking. Each project had two or three eligible rows. Timings
cover Retriever.search through packing and authorization. They do not
measure MCP, Neo4j, model downloads or large-pool costs.

## Historical regressions

These are comparisons with [archived v2 lists](results/gate-transfer/)
after selection, with the same question and evidence aliases. No historical
examples were used to adjust the policy.

| Earlier set | Hits before → after | Empty negatives before → after |
| --- | ---: | ---: |
| Gate development | 11 → 12 / 24 | 35 → 35 / 60 |
| Gate test | 16 → 17 / 32 | 43 → 42 / 80 |
| Named-field study | 28 → 29 / 48 | 47 → 46 / 120 |
| Published relevance | 47 → 47 / 48 | 27 → 27 / 32 |
| Engineering corpus | 14 → 14 / 14 | 4 → 4 / 6 |

Cedar returned an authorization engine for an authentication library.
Foxtrot supplied a backoff strategy when asked about the retry count
after that fact had been removed. This is why the reader is opt-in.
The v2 false returns that were already nonempty are untouched by design.

## Reproduction

Use the models extra and psutil. Set MEMORY_MODEL_CACHE to a writable
model directory and leave GM_EVAL_DATABASE_URL unset. Use fresh output
paths for each command. The benchmark bypasses reader cache reuse except
in the cached arm. The CLI below prints the stored comparisons without
loading model weights.

```sh
python -m eval.reader_metrics
python -m eval.reader_study reader-dev v2 dev-v2.jsonl
python -m eval.reader_study reader-dev reader dev-reader.jsonl
python -m eval.reader_study reader-dev contrast dev-contrast.jsonl
python -m eval.reader_study reader-test v2 v2.jsonl
python -m eval.reader_study reader-test reader reader.jsonl --margin 12
python -m eval.reader_study reader-test contrast contrast.jsonl --margin 6
python -m eval.reader_study reader-test cached cached.jsonl --margin 6
GM_TEST_REAL_READER=1 python -m pytest -q tests/test_answerability.py
```

For historical checks substitute dev, test, keys, heldout or engineering
for reader-test in the contrast command. See the [raw calls](results/answerability/),
[summary](results/answerability/summary.json) and [model implementation](../src/governed_memory/reader.py).
