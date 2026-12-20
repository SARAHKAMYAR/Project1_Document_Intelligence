"""Shared scoring of parsed whole-document answers (used from Step 6 on).

score_docs() turns parsed answers into span / value / presence counts, overall and per contract,
and paired_bootstrap() compares two configurations on the same contracts.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from ..categories import BY_KEY
from ..data.gold_values import gold_value
from ..prompts import FIELDS, VALUE_FIELDS, Parsed, as_prediction
from ..schema import Status
from .spans import Counts, question_counts
from .values import value_counts

PRESENT = (Status.FOUND, Status.AMBIGUOUS, Status.CONFLICTING)
SCORED_VALUES = tuple(k for k in VALUE_FIELDS if BY_KEY[k].has_cuad_value_gold)


@dataclass
class DocScore:
    span: Counts = field(default_factory=Counts)
    value: Counts = field(default_factory=Counts)
    presence_ok: int = 0
    presence_n: int = 0


def score_doc(contract, parsed: dict[str, Parsed], fields=FIELDS) -> tuple[DocScore, dict, dict]:
    ds = DocScore()
    span_f, val_f = {}, {}
    for k in fields:
        p = parsed[k]
        preds = p.quotes if p.status in PRESENT else []
        c = question_counts([x.text for x in contract.spans.get(k, [])], preds, BY_KEY[k].cuad_name)
        ds.span += c
        span_f[k] = c
        ds.presence_n += 1
        ds.presence_ok += (p.status in PRESENT) == contract.has_clause(k)
    for k in SCORED_VALUES:
        if k in fields:
            c = value_counts(k, gold_value(contract, k), as_prediction(parsed[k]))
            if c is not None:
                ds.value += c
                val_f[k] = c
    return ds, span_f, val_f


def _r(x):
    return round(x, 4) if x is not None else None


def score_docs(C, parsed_by_title: dict[str, dict[str, Parsed]], fields=FIELDS) -> tuple[dict, dict[str, DocScore]]:
    per_doc: dict[str, DocScore] = {}
    span, val, ok, n = Counts(), Counts(), 0, 0
    span_f = {k: Counts() for k in fields}
    val_f = {k: Counts() for k in SCORED_VALUES if k in fields}
    for t, parsed in parsed_by_title.items():
        ds, sf, vf = score_doc(C[t], parsed, fields)
        per_doc[t] = ds
        span += ds.span; val += ds.value; ok += ds.presence_ok; n += ds.presence_n
        for k, c in sf.items():
            span_f[k] += c
        for k, c in vf.items():
            val_f[k] += c
    summary = {
        "span": {"p": _r(span.precision), "r": _r(span.recall), "f1": _r(span.f1), "tp": span.tp, "fp": span.fp, "fn": span.fn},
        "value": {"p": _r(val.precision), "r": _r(val.recall), "f1": _r(val.f1), "tp": val.tp, "fp": val.fp, "fn": val.fn},
        "presence_accuracy": _r(ok / n) if n else None,
        "span_f1_by_field": {k: _r(c.f1) for k, c in span_f.items()},
        "span_recall_by_field": {k: _r(c.recall) for k, c in span_f.items()},
        "value_f1_by_field": {k: _r(c.f1) for k, c in val_f.items()},
    }
    return summary, per_doc


def paired_bootstrap(a: dict[str, DocScore], b: dict[str, DocScore], level: str, n: int = 2000, seed: int = 0) -> dict:
    """95 % interval of F1(a) - F1(b), resampling contracts."""
    rng = random.Random(seed)
    titles = sorted(set(a) & set(b))
    diffs = []
    for _ in range(n):
        s = [rng.choice(titles) for _ in titles]
        ca, cb = Counts(), Counts()
        for t in s:
            ca += getattr(a[t], level); cb += getattr(b[t], level)
        diffs.append((ca.f1 or 0) - (cb.f1 or 0))
    diffs.sort()
    return {"low": round(diffs[int(0.025 * n)], 3), "high": round(diffs[int(0.975 * n) - 1], 3),
            "share_better": round(sum(d > 0 for d in diffs) / n, 3)}


def from_field_results(fields: dict) -> dict[str, Parsed]:
    """FieldResults (Step 7 output) -> the Parsed view used by score_docs.
    Quotes = evidence texts (candidates' evidence for conflicting fields)."""
    out = {}
    for k, fr in fields.items():
        ev = list(fr.evidence) + [e for c in fr.candidates for e in c.evidence]
        out[k] = Parsed(fr.status, [e.text for e in ev], fr.value if fr.status is Status.FOUND else None)
    return out
