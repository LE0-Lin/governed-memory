"""Optional extractive QA over already eligible short facts."""

import asyncio
import re

import numpy as np

from governed_memory.local_models import runtime

MODEL = "deepset/roberta-base-squad2"
REVISION = "adc3b06f79f797d1c575d5479d6f5efe54a9e3b4"


def named_facts(query, items, policy):
    matches = {}
    query = query.casefold()
    for item in items:
        if policy.is_structured_fact(item):
            matches.setdefault(item.subject.casefold(), []).append(item)
    # Match longer subjects first so "api staging" does not select "api".
    if not matches:
        return []
    pattern = (
        r"(?<!\w)(?:"
        + "|".join(re.escape(s) for s in sorted(matches, key=len, reverse=True))
        + r")(?!\w)"
    )
    names = set(re.findall(pattern, query))
    if len(names) != 1:
        return []
    name = names.pop()
    if len(matches[name]) > 8:
        return []
    return matches[name]


def span_margin(start, end, offsets, context, lo, hi):
    """Score the best ordered context span against CLS, without forcing a value answer."""
    idx = np.flatnonzero(context)
    if not len(idx):
        return None
    # For each possible end use the highest start logit up to that position.
    right = int(np.argmax(np.maximum.accumulate(start[idx]) + end[idx]))
    left = int(np.argmax(start[idx[: right + 1]]))
    a, b = idx[left], idx[right]
    if not lo <= offsets[a][0] < offsets[b][1] <= hi:
        return None
    return float(start[a] + end[b] - start[0] - end[0])


class AnswerabilityReader:
    def __init__(self, cache_dir, *, margin=6, contrast=True):
        from transformers import AutoModelForQuestionAnswering, AutoTokenizer

        self.torch, _ = runtime()
        config = dict(revision=REVISION, cache_dir=cache_dir, trust_remote_code=False, token=False)
        self.tokenizer = AutoTokenizer.from_pretrained(MODEL, **config)
        self.model = AutoModelForQuestionAnswering.from_pretrained(
            MODEL, use_safetensors=True, **config
        ).eval()
        self.margin = margin
        self.contrast = contrast
        self.profile = (MODEL, REVISION, contrast)

    def _predict(self, query, items):
        texts, bounds = [], []
        for item in items:
            for predicate in [item.predicate, "setting"] if self.contrast else [item.predicate]:
                prefix = f"The {predicate} of {item.subject} is "
                texts.append(prefix + item.value + ".")
                bounds.append((len(prefix), len(prefix) + len(item.value)))
        tokens = self.tokenizer(
            [query] * len(texts),
            texts,
            padding=True,
            return_offsets_mapping=True,
            truncation=False,
            return_tensors="pt",
        )
        if tokens["input_ids"].shape[1] > 512:
            # A long neighbor must not poison the cached score of a short fact.
            if len(items) == 1:
                return [(items[0], None, None)]
            return [self._predict(query, [item])[0] for item in items]
        offsets = tokens.pop("offset_mapping").numpy()
        with self.torch.inference_mode():
            outputs = self.model(**tokens)
        if not (
            self.torch.isfinite(outputs.start_logits).all()
            and self.torch.isfinite(outputs.end_logits).all()
        ):
            raise RuntimeError("reader returned non-finite span logits")
        scores = []
        for i, (lo, hi) in enumerate(bounds):
            context = np.array(tokens.sequence_ids(i)) == 1
            if not context.any() or offsets[i, context, -1].max() < hi:
                scores.append(None)
                continue
            scores.append(
                span_margin(
                    outputs.start_logits[i].numpy(),
                    outputs.end_logits[i].numpy(),
                    offsets[i],
                    context,
                    lo,
                    hi,
                )
            )
        if self.contrast:
            return list(zip(items, scores[::2], scores[1::2], strict=True))
        return [(item, value, None) for item, value in zip(items, scores, strict=True)]

    async def margins(self, query, items):
        return await asyncio.to_thread(self._predict, query, items)

    async def recover(self, query, items, policy, *, cache=None, project=None):
        facts = named_facts(query, items, policy)
        if not facts:
            return []
        scores = (
            await cache.reader_margins(self, project, query, facts)
            if cache is not None
            else await self.margins(query, facts)
        )
        accepted = [
            (score, item)
            for item, score, control in scores
            if score is not None and score >= self.margin and (control is None or control <= 0)
        ]
        if not accepted:
            return []
        return [min(accepted, key=lambda pair: (-pair[0], pair[1].id))[1]]
