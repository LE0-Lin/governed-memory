# Short fact paraphrases and near misses

Freeze both input files and this protocol before inference. These are
handwritten synthetic cases by the implementing assistant. The test
subjects and target predicates are separate from development. This is
a held-out split, not an externally blinded study.

Each project contains the target, another attribute of the same subject
and the target predicate on a sandbox variant with a different value.
Ask both positive questions and both missing-attribute questions. Replace
the named subject in the first positive with an absent subject ("Rook").
Repeat both positives in a second project without the gold document.
Only an exact subject and attribute answer counts. The sandbox is a
different deployment. This yields 24 positive and 60 negative questions
on dev, 32 positive and 80 negative on test. Count related questions
within each project as a cluster.

Use approved SQLite snapshots, pinned CPU MiniLM embeddings and cross-encoder,
Python RRF, k=5, 1,024 evidence tokens, 2,048 document and 8,192 score slots.
Use Retriever.search including live ledger rechecks and packing. Compare
v2 with no gate and a candidate on the same evidence. Keep raw ranked IDs
as aliases, latency and score cache misses. Measure target recall, empty
negative responses by type, wrong extra items and per-query changes.
No generation. Timing here is diagnostic.

Select on development only. Keep v2 results when present. Investigate
whether explicitly matching the subject and scoring the remaining question
against the attribute can recover empty responses. Avoid relaxing all
thresholds globally. Freeze a single candidate before scoring test.
Require at least two new test hits across distinct subjects, no lost hits,
no newly answered negative, and no extra wrong items. Otherwise keep the
candidate out of production. Run published relevance and engineering
questions only as post-selection regressions. No threshold changes based
on test or historical data. Leave v2 reproducible. No change to passages.

## Candidate selected on dev

Use only empty v2 relevance results. Consider short facts with an explicit
subject span, at least the existing v1 logit floor (1.4), and one to six
non-stopword tokens outside that span. Take the highest full score and
keep the v2 gain requirement of 0.8 over subject alone. Drop each remaining
token separately. Reject if any deletion improves the full logit by more
than 0.8. The hypothesis is that a mismatched modifier can suppress the
score, even when the rest of the query matches. Recheck the ledger and
pack at most one additional result.

The candidate is a shadow evaluation after Retriever.search on fixed
projects fitting the 50-slot window. It reuses cached scores. It does
not add another retrieval source. This implementation includes the cost
of extra ledger reads. Alternate method order per question.

Dev probes for v2 empty responses record full, subject, predicate/value,
subject-deleted query against predicate/value, and subject-deleted query
against predicate logits. The initial raw/v2 baseline used service latency.
The paired runs use elapsed time including any shadow evaluation.
