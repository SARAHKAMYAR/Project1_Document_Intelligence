"""Clause (span) evaluation — a faithful port of CUAD's official matcher.

Source: The-Atticus-Project/cuad, evaluate.py @ 67faa0e (get_jaccard,
compute_precision_recall). We copy its behaviour *including quirks* so our
numbers are comparable with the CUAD paper:

* text cleanup: remove . , ; :  -> lowercase -> '/' becomes ' ' -> split on ' ' ONLY
  (newlines/tabs are not separators; repeated spaces create an empty token '').
* match if word-set Jaccard >= 0.5; for Parties also if gold is a raw substring of pred.
* not one-to-one: a gold span is TP if ANY prediction matches it; a prediction is FP
  only if it matches NO gold span; every prediction for a question with no gold is FP.

Differences (deliberate, verified to change nothing on CUAD, see tests):
* the official code picks the category and the Parties rule with a substring test on
  the question id ('Parties' in key). We use the exact category after '__'.
* the official code reports AUPR over confidence thresholds. LLM outputs carry no
  calibrated probability, so we report P/R/F1 at a single operating point.

This measures *where* the clause is. It says nothing about whether a normalized value
is right: see evaluation/values.py for that.
"""

from __future__ import annotations

from dataclasses import dataclass

IOU_THRESH = 0.5
_REMOVE = (".", ",", ";", ":")


def official_jaccard(gt: str, pred: str) -> float:
    for t in _REMOVE:
        gt = gt.replace(t, "")
        pred = pred.replace(t, "")
    gt = gt.lower().replace("/", " ")
    pred = pred.lower().replace("/", " ")
    g, p = set(gt.split(" ")), set(pred.split(" "))
    return len(g & p) / len(g | p)


def is_match(gold: str, pred: str, category: str) -> bool:
    if official_jaccard(gold, pred) >= IOU_THRESH:
        return True
    return category == "Parties" and gold in pred


@dataclass
class Counts:
    tp: int = 0
    fp: int = 0
    fn: int = 0

    def __iadd__(self, o: "Counts") -> "Counts":
        self.tp += o.tp
        self.fp += o.fp
        self.fn += o.fn
        return self

    @property
    def precision(self) -> float | None:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else None

    @property
    def recall(self) -> float | None:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else None

    @property
    def f1(self) -> float | None:
        p, r = self.precision, self.recall
        if p is None or r is None or p + r == 0:
            return None if p is None or r is None else 0.0
        return 2 * p * r / (p + r)


def question_counts(gold: list[str], preds: list[str], category: str) -> Counts:
    """Counts for one (contract, category) question. Empty predictions are ignored,
    as in the official get_preds."""
    preds = [p for p in preds if p != ""]
    c = Counts()
    if not gold:
        c.fp += len(preds)
        return c
    for g in gold:
        if any(is_match(g, p, category) for p in preds):
            c.tp += 1
        else:
            c.fn += 1
    for p in preds:
        if not any(is_match(g, p, category) for g in gold):
            c.fp += 1
    return c


def category_of(question_id: str) -> str:
    return question_id.split("__")[-1]


def span_scores(
    gold: dict[str, list[str]], preds: dict[str, list[str]]
) -> tuple[Counts, dict[str, Counts]]:
    """Overall and per-category counts. Keys are CUAD question ids '<title>__<Category>'.
    Every gold question must have an entry in preds (possibly empty)."""
    missing = set(gold) - set(preds)
    if missing:
        raise KeyError(f"{len(missing)} questions have no prediction entry")
    overall, per_cat = Counts(), {}
    for qid, answers in gold.items():
        cat = category_of(qid)
        c = question_counts(answers, preds[qid], cat)
        overall += c
        per_cat.setdefault(cat, Counts())
        per_cat[cat] += c
    return overall, per_cat
