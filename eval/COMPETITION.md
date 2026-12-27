# Attribute competition on nonempty returns

Freeze before running. Use every row of competition.tsv once as a subject.
In the full project ask for each of the first two attributes separately,
both together and two unsupported nearby attributes. In separate projects
remove the requested first or second fact and repeat its single question.
No sandbox or unknown subject. This isolates same-subject confusions.
All 112 synthetic English questions are test only. No parameter search.

Run v2 first. Compare the following fixed postfilters on exactly its packed
IDs, preserving order. Empty outputs stay empty.

* First keeps the first result. This measures how much a trivial truncation buys.
* Span retains every fact whose best RoBERTa SQuAD2 answer is within the
  value and beats no answer (strictly positive logit difference).
* Winner retains just the highest such difference, breaking ties by v2 order.

Use the pinned models from READER_PROTOCOL.md, two CPU threads, SQLite,
k=5, 1024 tokens, fresh process per arm and two identical passes with
shared score caching within each process. Measure search including packing
and serialization plus local selection, excluding setup, logging and
generation. Record P95 by nearest rank, mean process CPU, load and peak
working set. Check paired IDs across arms and repeats. Count first pass only
for quality. Report single target hits, complete pair hits, empty negatives
by type, wrong items including positive extras and exact sets. Require no
individual lost complete hit or lost gold item, more correct abstentions
and fewer wrong items before considering integration. Otherwise keep
experiments offline. Do not tune on this or prior test data.

[Pairwise ranking](https://aclanthology.org/2024.findings-naacl.97/)
motivates comparing candidates. We compare independent margins, without
an LLM judge. [Selective QA](https://aclanthology.org/2020.acl-main.503/)
motivates measuring the cost of abstention alongside error reduction.
## Findings

Keep v2 unchanged. The span filter removed 58 of 83 wrong items and kept
all 28 previously correct single-attribute hits. It also discarded five
correct facts across four two-attribute questions. No arm passed the
prespecified retention check. We kept all three selectors in evaluation
code only. The optional reader for empty results is unchanged.

| Selector | Single /32 | Both /16 | Gold items /64 | Empty /64 | Wrong items | Exact sets /112 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| v2 | 28 | 15 | 58 | 30 | 83 | 51 |
| First | 27 | 0 | 42 | 30 | 35 | 57 |
| Span | 28 | 11 | 53 | 48 | 25 | 79 |
| Winner | 27 | 0 | 41 | 48 | 17 | 75 |

Of the 16 absent combinations, 16 related questions and 32 removals,
v2 abstained on 7, 8 and 15. Span abstained on 12, 11 and 25.
Winner cannot improve abstention over Span because both require at
least one positive margin. Truncation by itself cannot turn a nonempty
list into an empty one.

For Loquat, the question asks for both the archive and restore buckets.
v2 returned both. Scoring each fact in isolation gave margins of −3.87
and −1.19. Neither passage answers the whole question. For Vireo, the
reader accepted a header size as a header count (+4.40). A positive
margin does not establish that the answer has the requested unit.
See rows 9 and 4 by zero-based index in the [span trace](results/competition/span.jsonl).

| Selector | Load s | First / repeat P95 ms | Mean CPU ms first / repeat | Peak MiB |
| --- | ---: | ---: | ---: | ---: |
| v2 | 4.79 | 74 / 22 | 167 / 50 | 754 |
| First | 4.76 | 75 / 21 | 174 / 55 | 744 |
| Span | 5.01 | 190 / 23 | 416 / 77 | 1,305 |
| Winner | 5.30 | 176 / 50 | 325 / 63 | 1,268 |

One sequential run per selector on Windows, Ryzen 9 7945HX, Python 3.12,
Torch 2.15.0+cpu, Transformers 5.22.2, sentence-transformers 5.7.0,
psutil 7.2.2. CPU sums process threads. Peak includes model loading.
Span and Winner do identical inference work. Timing differences between
them can include host variation. Repeats fit in cache. The synthetic
fixture lookup reconstructs only IDs already returned by search for
offline scoring. No filtered response is served to a client.

## Reproduction

Inputs and protocol were frozen at 75dd273 and the baseline at 3108532.
Use the models extra with psutil, set MEMORY_MODEL_CACHE and leave
GM_EVAL_DATABASE_URL unset. Use a fresh directory for traces. The
[recorded observations](results/competition/) can also be checked with
just Python via `python -m eval.competition_metrics`. The checker verifies
identical ordered v2 inputs across all arms and repeats, then reconstructs
every selection from the recorded margins.

```sh
mkdir run
python -m eval.competition v2 run/v2.jsonl
python -m eval.competition first run/first.jsonl
python -m eval.competition span run/span.jsonl
python -m eval.competition winner run/winner.jsonl
python -c "from pathlib import Path; from eval.competition_metrics import summarize; print(list(summarize(Path('run'))))"
```
