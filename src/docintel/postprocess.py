"""Step 7: post-processing and aggregation of model answers into document-level FieldResults.

1. locate()    every quote -> exact span of the ORIGINAL contract text (offsets + page),
               via exact, normalized, or fuzzy alignment (Step 4 showed ~10 % of quotes are near copies)
2. normalize   deterministic value rules only (country names -> ISO, canonical US-state names,
               whitespace); nothing that changes meaning (checked in docs/07 §3)
3. merge()     answers of several chunks -> one result per field:
                 * quotes: union, duplicate / contained spans removed
                 * list fields (parties, governing law): union of items, deduplicated
                 * single values: equal or compatible values merge (a partial date that agrees
                   with a full date is the same value); different values -> status
                   'conflicting' with every candidate and its evidence (nothing dropped),
                   or, with policy='prefer_first' for preamble fields, the first chunk's value
                   with the alternatives written in the note
                 * expiration derivations are resolved with the MERGED anchor dates
4. to_field_result() builds the pydantic FieldResult (schema-valid, evidence ids linked)
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any

from rapidfuzz import fuzz

from .categories import BY_KEY, ValueType
from .normalize import canonical_duration, normalize_text, parse_jurisdiction
from .preprocess import Cleaned, page_of
from .prompts import CLAUSE_FIELDS, FIELDS, Parsed, resolve_derivation
from .schema import (VALUE_PY_TYPES, Candidate, DurationItem, Evidence, FieldResult,
                     Jurisdiction, JurisdictionItem, Party, PartialDate, Status)

PREAMBLE_FIELDS = ("document_name", "parties", "agreement_date", "effective_date")
FUZZY_CUTOFF = 85
ELLIPSIS = re.compile(r"\s*(?:\[\s*(?:\.\.\.|…)\s*\]|\.\.\.|…)\s*")


# ============================================================================= 1. locate
_TRANS = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'", "–": "-", "—": "-",
                        " ": " ", "\x92": "'", "\x93": '"', "\x94": '"'})


def _norm_map(s: str) -> tuple[str, list[int]]:
    """Lowercased, unified quotes/dashes, whitespace collapsed; with index back into s."""
    out, idx, prev_space = [], [], False
    for i, ch in enumerate(s.translate(_TRANS)):
        if ch.isspace():
            if prev_space:
                continue
            out.append(" "); idx.append(i); prev_space = True
        else:
            out.append(ch.lower()); idx.append(i); prev_space = False
    return "".join(out), idx


@dataclass
class Located:
    start: int          # original-text offsets
    end: int
    method: str         # exact | normalized | fuzzy
    score: float


class Locator:
    """Finds quotes in the cleaned text the model saw and maps them to original offsets."""

    def __init__(self, original: str, cleaned: Cleaned, page_starts: list | None = None):
        self.original, self.cleaned, self.page_starts = original, cleaned, page_starts
        self._n, self._idx = _norm_map(cleaned.text)

    def _to_orig(self, a: int, b: int) -> tuple[int, int]:
        s = self.cleaned.to_original(a)
        e = self.cleaned.to_original(max(a, b - 1)) + 1
        return s, e

    def locate(self, quote: str) -> Located | None:
        q = quote.strip()
        if not q:
            return None
        i = self.cleaned.text.find(q)
        if i != -1:
            return Located(*self._to_orig(i, i + len(q)), "exact", 100.0)
        qn, _ = _norm_map(q)
        qn = qn.strip()
        j = self._n.find(qn)
        if j != -1:
            a, b = self._idx[j], self._idx[j + len(qn) - 1] + 1
            return Located(*self._to_orig(a, b), "normalized", 100.0)
        # fuzzy: search a window around an exact anchor if one exists, else the whole text
        lo, hi = 0, len(self._n)
        for anchor in (qn[:40], qn[-40:]):
            k = self._n.find(anchor) if len(anchor) >= 20 else -1
            if k != -1:
                lo, hi = max(0, k - 2 * len(qn)), min(len(self._n), k + 3 * len(qn))
                break
        al = fuzz.partial_ratio_alignment(qn, self._n[lo:hi], score_cutoff=FUZZY_CUTOFF)
        if al is None:
            return None
        a, b = self._idx[lo + al.dest_start], self._idx[lo + max(al.dest_start, al.dest_end - 1)] + 1
        t = self.cleaned.text                         # widen to whole words: no "s Agreement"
        while a > 0 and t[a - 1].isalnum() and t[a].isalnum():
            a -= 1
        while b < len(t) and t[b - 1].isalnum() and t[b].isalnum():
            b += 1
        return Located(*self._to_orig(a, b), "fuzzy", round(al.score, 1))

    def locate_all(self, quote: str) -> list[Located]:
        """A quote the model joined with '[...]' / '...' becomes one span per piece."""
        whole = self.locate(quote)
        if whole:
            return [whole]
        pieces = [x.strip(" .,;:") for x in ELLIPSIS.split(quote)]
        return [l for x in pieces if len(x) >= 20 for l in [self.locate(x)] if l] if len(pieces) > 1 else []

    def evidence(self, loc: Located, eid: str) -> Evidence:
        page = page_of(self.page_starts, loc.start) if self.page_starts else None
        return Evidence(id=eid, text=self.original[loc.start:loc.end], char_start=loc.start, char_end=loc.end, page=page)


def dedupe(locs: list[Located], contained: float = 0.8) -> list[Located]:
    """Drop exact duplicates and spans mostly inside a longer kept span."""
    kept: list[Located] = []
    for l in sorted(locs, key=lambda x: (-(x.end - x.start), x.start)):
        if any(max(0, min(l.end, k.end) - max(l.start, k.start)) >= contained * (l.end - l.start) for k in kept):
            continue
        kept.append(l)
    return sorted(kept, key=lambda x: x.start)


# ============================================================================= 2. normalize
def country_code(c: str) -> str:
    """'United States', 'U.S.A.', 'usa' -> 'US'; unknown names are returned unchanged (then invalid)."""
    c = c.strip()
    if re.fullmatch(r"[A-Za-z]{2}", c):
        return c.upper()
    hit = parse_jurisdiction(c.replace(".", ""))
    return hit[0] if hit else c


def canonical_subdivision(country: str, sub: str | None) -> str | None:
    """'State of New York' -> 'New York'; keeps the input when it is not a known place of that country."""
    if not sub:
        return None
    hit = parse_jurisdiction(sub)
    return hit[1] if hit and hit[0] == country and hit[1] else sub.strip()


def normalize_value(key: str, v: Any) -> Any:
    vt = BY_KEY[key].value_type
    if v is None:
        return None
    if vt is ValueType.TEXT:
        return " ".join(v.split()) or None
    if vt is ValueType.PARTY_LIST:
        out, seen = [], set()
        for p in v:
            name = " ".join(p.name.split()).strip(" ,;")
            k = name.casefold()          # NOT normalize_name: "X LLC" and "X Limited" are different entities
            if name and k not in seen:
                seen.add(k)
                out.append(type(p)(name=name, defined_term=(p.defined_term or None)) if hasattr(p, "defined_term")
                           else p)
        return out or None
    if vt is ValueType.JURISDICTION_LIST:
        out, seen = [], set()
        for j in v:
            c = country_code(j.country)
            s = canonical_subdivision(c, j.subdivision)
            if (c, (s or "").lower()) not in seen:
                seen.add((c, (s or "").lower()))
                out.append(Jurisdiction(country=c, subdivision=s))
        return out or None
    if vt is ValueType.DATE and v.year and v.month and v.day:
        try:
            dt.date(v.year, v.month, v.day)
        except ValueError:
            return None                                   # Feb 30 etc.: not a date
    return v


# ============================================================================= 3. merge
def _key(key: str, v: Any):
    vt = BY_KEY[key].value_type
    if vt is ValueType.TEXT:
        return normalize_text(v)
    if vt is ValueType.DATE:
        return (v.year, v.month, v.day)
    if vt in (ValueType.DURATION, ValueType.DURATION_LIST):
        return canonical_duration(v)
    if vt is ValueType.RENEWAL:
        return (v.kind, canonical_duration(v.duration) if v.duration else None)
    if vt is ValueType.EXPIRATION:
        return (v.kind, (v.date.year, v.date.month, v.date.day) if v.date else None)
    return repr(v)


def _date_compatible(a: PartialDate, b: PartialDate) -> bool:
    return all(x is None or y is None or x == y for x, y in ((a.year, b.year), (a.month, b.month), (a.day, b.day)))


def _completeness(v: Any) -> int:
    d = v if isinstance(v, PartialDate) else getattr(v, "date", None)
    return sum(x is not None for x in (d.year, d.month, d.day)) if d else 0


def _group(key: str, values: list[tuple[Any, int]]) -> list[tuple[Any, list[int]]]:
    """Group equal / compatible values. Returns [(representative, [part indices])]."""
    vt = BY_KEY[key].value_type
    groups: list[tuple[Any, list[int]]] = []
    for v, part in values:
        for gi, (rep, parts) in enumerate(groups):
            same = _key(key, v) == _key(key, rep)
            if not same and vt is ValueType.DATE:
                same = _date_compatible(v, rep)
            if not same and vt is ValueType.EXPIRATION and v.kind == rep.kind == "date" and v.date and rep.date:
                same = _date_compatible(v.date, rep.date)
            if same:
                best = v if _completeness(v) > _completeness(rep) else rep
                groups[gi] = (best, parts + [part])
                break
        else:
            groups.append((v, [part]))
    return groups


@dataclass
class Merged:
    key: str
    status: Status
    value: Any = None
    locs: list[Located] = field(default_factory=list)                      # deduped evidence spans
    part_locs: dict[int, list[Located]] = field(default_factory=dict)      # evidence per chunk
    candidates: list[tuple[Any, list[int]]] = field(default_factory=list)  # for conflicts
    note: str | None = None
    unlocated_quotes: int = 0
    duplicates_removed: int = 0


def merge(parts: list[dict[str, Parsed]], locator: Locator, policy: str = "flag") -> dict[str, Merged]:
    """Merge per-chunk parsed answers (one part = full-document mode)."""
    assert policy in ("flag", "prefer_first")
    out: dict[str, Merged] = {}
    for key in FIELDS:
        vt = BY_KEY[key].value_type
        part_locs: dict[int, list[Located]] = {}
        unloc = 0
        statuses = []
        for i, P in enumerate(parts):
            p = P[key]
            statuses.append(p.status)
            if p.status not in (Status.FOUND, Status.AMBIGUOUS):
                continue
            for q in p.quotes:
                ls = locator.locate_all(q)
                if ls:
                    part_locs.setdefault(i, []).extend(ls)
                else:
                    unloc += 1
        all_locs = [l for ls in part_locs.values() for l in ls]
        locs = dedupe(all_locs)
        m = Merged(key, Status.NOT_FOUND, locs=locs, part_locs=part_locs, unlocated_quotes=unloc,
                   duplicates_removed=len(all_locs) - len(locs))
        found_parts = [i for i, s in enumerate(statuses) if s is Status.FOUND]
        if not locs:
            m.status = Status.NOT_FOUND if not found_parts and Status.AMBIGUOUS not in statuses else Status.NOT_PROCESSED
            if m.status is Status.NOT_PROCESSED:
                m.note = "model answered but no quote could be located in the contract"
            out[key] = m
            continue
        if key in CLAUSE_FIELDS:
            m.status = Status.FOUND if found_parts or Status.AMBIGUOUS in statuses else Status.NOT_FOUND
            out[key] = m
            continue
        values = [(normalize_value(key, parts[i][key].value), i) for i in found_parts
                  if parts[i][key].value is not None and not isinstance(parts[i][key].value, tuple)]
        values = [(v, i) for v, i in values if v is not None]
        derive = [(parts[i][key].value, i) for i in found_parts if isinstance(parts[i][key].value, tuple)]
        if vt in (ValueType.PARTY_LIST, ValueType.JURISDICTION_LIST):
            items: list = []
            for v, _ in values:
                items += v
            m.value = normalize_value(key, items)
            m.status = Status.FOUND if m.value else Status.AMBIGUOUS
        else:
            if derive and not values:
                m.value = derive[0][0]                   # resolved after all fields are merged
                m.status = Status.FOUND
            groups = _group(key, values) if values else []
            if len(groups) == 1:
                m.value, m.status = groups[0][0], Status.FOUND
            elif len(groups) > 1:
                if policy == "prefer_first" and key in PREAMBLE_FIELDS:
                    first = min(groups, key=lambda g: min(g[1]))
                    m.value, m.status = first[0], Status.FOUND
                    m.note = f"{len(groups)} different values in different parts; kept the first part's value"
                else:
                    m.status, m.candidates = Status.CONFLICTING, groups
            elif not derive:
                m.status = Status.AMBIGUOUS if Status.AMBIGUOUS in statuses or not found_parts else Status.FOUND
            if m.status is Status.AMBIGUOUS:
                m.note = next((parts[i][key].note for i in range(len(parts)) if getattr(parts[i][key], "note", None)),
                              None) or "the model marked this field ambiguous"
        out[key] = m
    # expiration derivations with merged anchors
    exp = out["expiration_date"]
    if isinstance(exp.value, tuple):
        tmp = {k: Parsed(out[k].status, [], out[k].value) for k in ("agreement_date", "effective_date")}
        tmp["expiration_date"] = Parsed(Status.FOUND, [], exp.value)
        resolve_derivation(tmp)
        exp.value = tmp["expiration_date"].value
        if exp.value is None:
            exp.status, exp.note = Status.AMBIGUOUS, "term is counted from a start date that could not be determined"
    return out


# ============================================================================= 4. FieldResult
def to_field_result(m: Merged, locator: Locator) -> FieldResult:
    vt = BY_KEY[m.key].value_type
    T = VALUE_PY_TYPES[vt]
    ev = [locator.evidence(l, f"e{i + 1}") for i, l in enumerate(m.locs)]
    ids = [e.id for e in ev]
    if m.key in CLAUSE_FIELDS:                       # Yes/No fields
        if m.status in (Status.FOUND, Status.AMBIGUOUS):
            return FieldResult[bool](status=Status.FOUND, value=True, evidence=ev)
        return FieldResult[bool](status=m.status, value=False if m.status is Status.NOT_FOUND else None,
                                 note=m.note)
    if m.status is Status.CONFLICTING:
        cands = []
        for v, parts in m.candidates:
            locs = dedupe([l for p in parts for l in m.part_locs.get(p, [])])
            cev = [locator.evidence(l, f"e{i + 1}") for i, l in enumerate(locs)]
            if cev:
                cands.append(Candidate[T](value=_typed(vt, v, [e.id for e in cev]), evidence=cev))
        if len(cands) >= 2:
            return FieldResult[T](status=Status.CONFLICTING, candidates=cands, note="different values in different parts")
        return FieldResult[T](status=Status.AMBIGUOUS, evidence=ev, note="conflicting values without separate evidence")
    if m.status is Status.FOUND and m.value is not None and ev:
        return FieldResult[T](status=Status.FOUND, value=_typed(vt, m.value, ids), evidence=ev, note=m.note)
    if m.status in (Status.FOUND, Status.AMBIGUOUS) and ev:
        return FieldResult[T](status=Status.AMBIGUOUS, evidence=ev, note=m.note or "no value could be determined")
    return FieldResult[T](status=m.status if m.status in (Status.NOT_FOUND, Status.NOT_PROCESSED) else Status.NOT_PROCESSED,
                          note=m.note)


def _typed(vt: ValueType, v: Any, ids: list[str]) -> Any:
    if vt is ValueType.PARTY_LIST:
        return [Party(name=p.name, defined_term=getattr(p, "defined_term", None), evidence_ids=ids) for p in v]
    if vt is ValueType.JURISDICTION_LIST:
        return [JurisdictionItem(country=j.country, subdivision=j.subdivision, evidence_ids=ids) for j in v]
    if vt is ValueType.DURATION_LIST:
        return [DurationItem(amount=v.amount, unit=v.unit, evidence_ids=ids)]
    return v


def process(parts: list[dict[str, Parsed]], locator: Locator, policy: str = "flag") -> tuple[dict[str, FieldResult], dict[str, Merged]]:
    merged = merge(parts, locator, policy)
    return {k: to_field_result(m, locator) for k, m in merged.items()}, merged
