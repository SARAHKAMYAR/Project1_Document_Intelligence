"""Turn CUAD's raw CSV answers into typed gold values (same types as our schema).

CUAD answers are hand-typed and inconsistent (2-digit years, typos, '[]' redactions,
several values in one cell). Every answer ends in exactly one state:

  value        parsed; `values` holds the acceptable values (see below)
  absent       no gold spans and no answer -> the clause is not in the contract
  redacted     the answer is hidden in the source ('[]', '[* * *]')
  unparseable  text we cannot turn into a typed value (kept with a reason)
  unresolved   clause is marked but no answer was given (value not determinable)
  inconsistent an answer was given but no clause is marked

Only `value` and `absent` are used for value scoring; the other states are reported.

`values` meaning depends on the field:
  single-valued fields (dates, renewal, notice, name): alternatives; a prediction is
  correct if it equals ANY of them ('180 days / 6 months', '07/31/2000; 07/[]/2000').
  set-valued fields (parties, governing law): all items; scored item by item.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from ..categories import BY_KEY, ValueType
from ..normalize import normalize_name, parse_duration, parse_jurisdiction, words_to_digits
from ..schema import Expiration, PartialDate, Renewal
from .cuad import Contract

TWO_DIGIT_PIVOT = 50  # measured: CUAD 2-digit years are 00-45 or 90-99 -> 20xx / 19xx

_REDACTED = re.compile(r"\[\s*\]|\[\s*\*[\s*]*\]|_{3,}")


@dataclass
class Gold:
    status: str
    values: list[Any] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    raw: str = ""


# --------------------------------------------------------------------------- dates
_DATE = re.compile(r"^\s*(\[\s*\]|\d{1,2})\s*/\s*(\[\s*\]|\d{1,2})\s*/\s*([\d\[\] ]+?)\s*$")


def parse_date(s: str, notes: list[str]) -> PartialDate | None:
    m = _DATE.match(s)
    if not m:
        return None
    mo, d, y = m.groups()
    month = int(mo) if mo.isdigit() else None
    day = int(d) if d.isdigit() else None
    y = y.replace(" ", "")
    if re.fullmatch(r"\d{4}", y):
        year = int(y)
    elif re.fullmatch(r"\d{2}", y):
        year = (2000 if int(y) < TWO_DIGIT_PIVOT else 1900) + int(y)
        notes.append("two_digit_year")
    else:
        year = None  # '20[]', '[][]', '200[]'
    if month and month > 12 and day and day <= 12:  # '31/01/2025' is day/month
        month, day = day, month
        notes.append("day_month_swapped")
    try:
        return PartialDate(year=year, month=month, day=day)
    except ValidationError:
        return None


# --------------------------------------------------------------------------- per type
def _alternatives(raw: str, seps: str = ";") -> list[str]:
    return [p.strip() for p in re.split(f"[{seps}]", raw) if p.strip()]


def _parse_dates(raw: str, notes: list[str]) -> list[PartialDate] | None:
    out = [parse_date(p, notes) for p in _alternatives(raw)]
    return None if any(v is None for v in out) else out


def _parse_expiration(raw: str, notes: list[str]) -> list[Expiration] | None:
    out = []
    for p in _alternatives(raw):
        if p.lower() == "perpetual":
            out.append(Expiration(kind="perpetual"))
        elif (d := parse_date(p, notes)) is not None:
            out.append(Expiration(kind="date", date=d))
        else:
            return None
    return out


def _fix_successive(s: str) -> str:
    # 'succesive', 'successine', 'succsive', 'sucessive' -> 'successive'
    return re.sub(r"\bsu[a-z]{5,}\b", "successive", s)


def _parse_renewal(raw: str, notes: list[str]) -> list[Renewal] | None:
    out = []
    for p in _alternatives(raw):
        s = _fix_successive(words_to_digits(p.lower())).strip(" ,")
        if s.startswith("perpetual"):
            if s != "perpetual":
                notes.append("perpetual_with_extra_text")
            out.append(Renewal(kind="perpetual"))
            continue
        successive = "successive" in s
        core = s.replace("successive", " ").strip()
        dur = parse_duration(core)
        if dur is None:  # '2 5 years', '10 1 years', '3 successive 1 year': count + duration
            m = re.match(r"^(\d+)\s+(.*)$", core)
            if m and (dur := parse_duration(m.group(2))) is not None:
                notes.append(f"renewal_count_{m.group(1)}")
                successive = True
        if dur is None:
            return None
        out.append(Renewal(kind="duration", duration=dur, successive=successive))
    return out


def _parse_notice(raw: str, notes: list[str]) -> list | None:
    out = [parse_duration(p) for p in _alternatives(raw, ";/")]
    return None if any(v is None for v in out) else out


def _parse_jurisdictions(raw: str, notes: list[str]) -> list[tuple[str, str | None]] | None:
    items: list[tuple[str, str | None]] = []
    for part in _alternatives(raw):
        j = parse_jurisdiction(part)
        if j:
            items.append(j)
            continue
        pieces = [x.strip() for x in re.split(r",| and ", part) if x.strip()]
        parsed = [parse_jurisdiction(x) for x in pieces]
        # 'Ontario, Canada' / 'England, United Kingdom': subdivision + its own country
        if len(pieces) == 2 and parsed[0] and parsed[1] and parsed[1][1] is None \
                and parsed[0][0] == parsed[1][0] and parsed[0][1]:
            items.append(parsed[0])
            continue
        # 'England and Wales, UK' -> England, Wales (drop the trailing country)
        if len(parsed) > 2 and parsed[-1] and parsed[-1][1] is None \
                and all(p and p[0] == parsed[-1][0] for p in parsed[:-1]):
            parsed = parsed[:-1]
        if parsed and all(parsed):
            items.extend(parsed)
        else:
            notes.append(f"not_a_jurisdiction:{part[:60]}")
    items = list(dict.fromkeys(items))
    return items or None


@dataclass(frozen=True)
class GoldParty:
    name: str
    defined_terms: tuple[str, ...]


_QUOTED = re.compile(r"[\"“”]([^\"“”]+)[\"“”]")


_COLLECTIVE = re.compile(r"\b(collectively|individually|each a|each, a)\b", re.I)


_ENTITY = re.compile(
    r"\b(inc|incorporated|corp|corporation|company|co|llc|l\.l\.c|ltd|limited|plc|lp|l\.p|llp|"
    r"gmbh|ag|s\.?a|n\.?v|b\.?v|trust|bank|partners)\b\.?", re.I)
_PHRASE = re.compile(r"\b(each|shall|hereinafter|referred|collectively|individually|together|"
                     r"on behalf)\b", re.I)


def _split_names(name: str) -> list[str]:
    """'A, Inc. and B Corp.' -> ['A, Inc.', 'B Corp.']; suffix-only pieces rejoin the left."""
    out: list[str] = []
    for piece in re.split(r",\s*|\s+and\s+", name):
        piece = piece.strip()
        if not piece:
            continue
        if out and not normalize_name(piece):  # 'Inc.' / 'LLC' belongs to the previous name
            out[-1] = f"{out[-1]}, {piece}"
        else:
            out.append(piece)
    return out


_ROLE_IN_BRACKETS = re.compile(r"[\"“”]|\b(collectively|individually|hereinafter|each|together|referred|formerly|known|"
                               r"a/k/a|d/b/a|f/k/a)\b", re.I)
_ROLE_WORDS = re.compile(r"\b(collectively|individually|hereinafter|each|together|referred|sometimes|parties|party)\b", re.I)


def _party_name(item: str) -> str:
    """Name part of one CUAD party answer. Brackets inside a name stay ('Fonterra (USA) Inc.',
    'X (AFRICA) (PTY) LIMITED'); a defined term, role phrase or trailing bracket ends it.
    (Until Step 10 the name was cut at the first bracket: 'Fonterra'.)"""
    s = item.strip(" ,\n\t")
    if s.startswith("("):                       # '(DGT Corp. ("DGT")' is a party, '(each a "Party")' is not
        s = s[1:].strip()
        head = re.split(r"[\"“”]", s, maxsplit=1)[0].strip(" ,")
        if _ROLE_WORDS.search(head) or re.search(r"\b(a|an|the)$", head):
            return ""
    out, i = "", 0
    while i < len(s):
        ch = s[i]
        if ch in "\"“”":
            break
        if ch == "(":
            j = s.find(")", i)
            if j == -1 or _ROLE_IN_BRACKETS.search(s[i + 1:j]) or not re.match(r"\s*[^\s\"“,;]", s[j + 1:]):
                break
            out += s[i:j + 1]
            i = j + 1
            continue
        out += ch
        i += 1
    return out.strip(" ,\n\t")


def _parse_parties(raw: str, notes: list[str]) -> list[GoldParty] | None:
    plain, collective = [], []
    for item in _alternatives(raw):
        name = _party_name(item)
        terms = tuple(t.strip() for t in _QUOTED.findall(item))
        if not name:
            notes.append("collective_reference_skipped")
            continue
        (collective if _COLLECTIVE.search(item) and " and " in name else plain).append((name, terms))
    out = [GoldParty(n, t) for n, t in plain]
    known = {normalize_name(p.name) for p in out} | {normalize_name(t) for p in out for t in p.defined_terms}
    for name, _ in collective:  # 'X Inc. and Y LLC (collectively "Licensee")'
        for piece in _split_names(name):
            k = normalize_name(piece)
            if k and k not in known and _ENTITY.search(piece) and not _PHRASE.search(piece) \
                    and piece[:1].isupper():
                out.append(GoldParty(piece, ()))
                known.add(k)
                notes.append("party_from_collective_reference")
    return out or None


_PARSERS = {
    ValueType.TEXT: lambda raw, notes: [raw],
    ValueType.PARTY_LIST: _parse_parties,
    ValueType.DATE: _parse_dates,
    ValueType.EXPIRATION: _parse_expiration,
    ValueType.RENEWAL: _parse_renewal,
    ValueType.DURATION: _parse_notice,
    ValueType.JURISDICTION_LIST: _parse_jurisdictions,
}


def gold_value(contract: Contract, key: str) -> Gold:
    cat = BY_KEY[key]
    if not cat.has_cuad_value_gold:
        raise ValueError(f"{key} has no CUAD value gold")
    raw = contract.answers[key]
    has_spans = contract.has_clause(key)
    if not raw and not has_spans:
        return Gold("absent", raw=raw)
    if not raw:
        # Clause marked but no answer given. Reading samples: mostly end dates that cannot
        # be computed ('for the term of the LSA', 'the earliest of ...', '[***] years').
        return Gold("unresolved", notes=["spans_without_answer"], raw=raw)
    if not has_spans:
        return Gold("inconsistent", notes=["answer_without_spans"], raw=raw)
    if _REDACTED.fullmatch(raw.strip()) or "successive []" in raw:
        return Gold("redacted", raw=raw)
    notes: list[str] = []
    values = _PARSERS[cat.value_type](raw, notes)
    if values is None:
        if _REDACTED.search(raw):
            return Gold("redacted", notes=notes, raw=raw)
        return Gold("unparseable", notes=notes, raw=raw)
    return Gold("value", values=values, notes=notes, raw=raw)
