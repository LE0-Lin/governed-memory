# Can an extractive reader recover rejected short facts?

## Design before inference

[Relation detection](https://aclanthology.org/P17-1053/) separates the
requested relation from entity linking. We use the literal subject to
narrow the task, without training a relation classifier on our schema.
[SQuAD 2.0](https://aclanthology.org/P18-2124/) motivates a separate
unanswerable decision. [Out-of-domain errors](https://aclanthology.org/2021.findings-emnlp.385/)
motivate competing values of the right type. The
[deepset reader](https://huggingface.co/deepset/roberta-base-squad2)
is an English RoBERTa model trained on that task, separate from both
MiniLM models. It takes a question directly. Our NLI model expects a
declarative hypothesis, which would require another conversion step.

After v2 rejects every scored candidate, consider only short structured
facts with a named subject in the question. Keep the longest explicit
subject and abstain on ambiguity. Limit the check to eight facts for
that subject. Never reopen a nonempty v2 response, a budget failure or
an unauthorized fact. Score each as “The {predicate} of {subject} is
{value}.” Compare the strongest context span with the no-answer logits
at the first token, following the [BERT QA approach](https://arxiv.org/abs/1810.04805).
Require the answer to lie within the value. Only return the ledger fact,
never reader-generated text. For the contrast arm replace the predicate
with “setting” and require the reader to prefer no answer over extracting
that value. This control tests shortcuts based on subject and value type.
No model training. No use of previous evaluation questions for selection.

Use [fresh development](gate-reader-dev.json) and [test](gate-reader-test.json)
subjects with the existing seven-query generator. Each project has a
target, another property of that entity, and the same property of a
sandbox deployment. Two positive questions, two missing attributes, one
absent subject and the two positives repeated with the gold fact removed.
The 12 development and 20 test subjects are synthetic, written by the
implementer. Treat each subject as a cluster. Freeze inputs before inference.

On dev, compare additive reader and additive reader with the predicate
control. Select a minimum span margin from 0, 2, 4, 6, 8, 10, 12 per arm.
Use one winner per question, the highest eligible margin. Require no new
wrong evidence and no reopened negatives. Maximize gained targets, then
prefer higher margin, then fewer reader calls. Freeze both choices before
scoring test. If an arm cannot recover a target safely use its strictest
cutoff as a diagnostic only. Report the other arm as an ablation. Only
the preselected winner may ship, opt-in, with at least two newly hit
test subjects, no lost gold, new wrong evidence or newly answered negative.
Check prior splits after selection as regressions. Keep auto and v2 unchanged.

## Measurement

Compare v2, reader and contrast on the same inputs using isolated processes,
SQLite, pinned CPU models with two Torch threads, Python RRF, k=5, budget
1,024, document and score capacities 2,048 and 8,192. Time Retriever.search
including authority reads and packing. No MCP transport, answer generation
or graph. Record model load separately. Run two sequential passes per arm
on test, including first inference. Keep every observation. Report target
Recall@5, empty negatives by type, wrong items, median, nearest-rank P95,
process CPU time per call and peak RSS. Measure the model file separately.
Do not count repeats as independent questions. No cross-request reader
cache. No general latency claims from this small single-host run.

## Performance follow-up

Uncached contrast repeated P95 exceeded 200 ms. Repeat the same two passes
with a shared 8,192-entry budget for existing score pairs and new reader
margin pairs. Keep the frozen selection. Reuse only raw margin pairs keyed
by project, model, query and full field tuple. Check every ordered output
against uncached contrast. Accept caching only with identical lists and
lower repeat P95. Report first-pass and repeat costs separately. This does
not add an independent quality sample.
