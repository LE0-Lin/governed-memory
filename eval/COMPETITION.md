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