"""Value evaluation — separate from span evaluation on purpose.

Span matching (Jaccard >= 0.5) says the model looked at the right text. It does NOT
say the extracted fact is right: "the laws of the State of Nevada" vs "the laws of the
State of Delaware" has Jaccard 0.67 and counts as a span match, but the value is wrong.
So normalized values are scored here with exact, typed comparison (rules fixed in
docs/01_task_definition.md §6.3):

  date          all components equal; a redacted part must be null on both sides
  expiration    same kind; dates as above
  renewal       same kind; durations equal after exact unit conversion (successive ignored)
  duration      equal after exact conversion (12 months == 1 year; 30 days != 1 month)
  text          case/whitespace-insensitive equality
  party_list    set match on normalized names (case, punctuation, corporate suffixes)
  jurisdiction  (country, subdivision) equal; if gold has no subdivision, country only

Counting (per field):
  single-valued: pred correct (= any gold alternative) -> TP; wrong value -> FP + FN;
                 no pred but gold value -> FN; pred but gold absent -> FP.
  set-valued:    item level: matched pred items TP, unmatched pred FP, unmatched gold FN.
  Gold that is redacted / unresolved / unparseable / inconsistent is excluded and counted.
  Predictions count only with status 'found' (ambiguous/conflicting/not_processed = no value).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..categories import BY_KEY, ValueType
from ..data.gold_values import Gold, GoldParty
from ..normalize import canonical_duration, normalize_name, normalize_text
from ..schema import Duration, Expiration, FieldResult, PartialDate, Renewal, Status
from .spans import Counts

SET_TYPES = {ValueType.PARTY_LIST, ValueType.JURISDICTION_LIST}


def _date_eq(a: PartialDate, b: PartialDate) -> bool:
    return (a.year, a.month, a.day) == (b.year, b.month, b.day)


def _dur_eq(a: Duration, b: Duration) -> bool:
    return canonical_duration(a) == canonical_duration(b)


def _exp_eq(p: Expiration, g: Expiration) -> bool:
    if p.kind != g.kind:
        return False
    return p.kind == "perpetual" or _date_eq(p.date, g.date)


def _ren_eq(p: Renewal, g: Renewal) -> bool:
    if p.kind != g.kind:
        return False
    return p.kind == "perpetual" or _dur_eq(p.duration, g.duration)


def _juris_eq(p, g: tuple[str, str | None]) -> bool:
    country, sub = (p.country, p.subdivision) if hasattr(p, "country") else p
    gc, gs = g
    if country != gc:
        return False
    return gs is None or (sub is not None and sub.lower() == gs.lower())


def _party_eq(p, g: GoldParty) -> bool:
    name = p.name if hasattr(p, "name") else p
    return normalize_name(name) == normalize_name(g.name)


EQUAL = {
    ValueType.DATE: _date_eq,
    ValueType.EXPIRATION: _exp_eq,
    ValueType.RENEWAL: _ren_eq,
    ValueType.DURATION: _dur_eq,
    ValueType.TEXT: lambda p, g: normalize_text(p) == normalize_text(g),
    ValueType.PARTY_LIST: _party_eq,
    ValueType.JURISDICTION_LIST: _juris_eq,
}


def _pred_value(pred: FieldResult | None) -> Any:
    if pred is None or pred.status is not Status.FOUND:
        return None
    return pred.value


def value_counts(key: str, gold: Gold, pred: FieldResult | None) -> Counts | None:
    """Counts for one contract/field, or None when this gold is excluded from scoring."""
    vt = BY_KEY[key].value_type
    eq = EQUAL[vt]
    if gold.status not in ("value", "absent"):
        return None
    pv = _pred_value(pred)
    c = Counts()
    if vt in SET_TYPES:
        items = list(pv or [])
        gold_items = gold.values if gold.status == "value" else []
        matched_gold: set[int] = set()
        for it in items:
            hit = next((i for i, g in enumerate(gold_items) if i not in matched_gold and eq(it, g)), None)
            if hit is None:
                c.fp += 1
            else:
                c.tp += 1
                matched_gold.add(hit)
        c.fn += len(gold_items) - len(matched_gold)
        return c
    if gold.status == "absent":
        c.fp += pv is not None
        return c
    if pv is None:
        c.fn += 1
    elif any(eq(pv, g) for g in gold.values):
        c.tp += 1
    else:
        c.fp += 1
        c.fn += 1
    return c


@dataclass
class ValueReport:
    per_field: dict[str, Counts] = field(default_factory=dict)
    excluded: dict[str, dict[str, int]] = field(default_factory=dict)

    @property
    def overall(self) -> Counts:
        total = Counts()
        for c in self.per_field.values():
            total += c
        return total


def score_values(golds: dict[tuple[str, str], Gold], preds: dict[tuple[str, str], FieldResult]) -> ValueReport:
    """golds/preds keyed by (contract title, field key)."""
    rep = ValueReport()
    for (title, key), gold in golds.items():
        c = value_counts(key, gold, preds.get((title, key)))
        if c is None:
            ex = rep.excluded.setdefault(key, {})
            ex[gold.status] = ex.get(gold.status, 0) + 1
            continue
        rep.per_field.setdefault(key, Counts())
        rep.per_field[key] += c
    return rep
