"""Step 8: validation layer — structural validity and factual verification, kept apart.

Structural  (does the answer have the right FORM?)  check_structure(raw model JSON)
    valid JSON, every field present, valid status, values of the right type/format,
    status <-> value <-> quotes consistency.  Pydantic (schema.py) enforces the final contract.
Factual     (does the CONTRACT SAY IT?)             verify(FieldResults, document)
    * evidence exists: text == document[start:end] and the document hash matches
    * evidence supports the value: deterministic readers find the value IN the evidence text
      (dates, durations, names, places). A value the evidence does not state is unsupported:
      it is removed (value -> null, status 'ambiguous', evidence kept for the reviewer) and flagged.
    * quotes the model gave that are not in the document are counted as unsupported evidence.
Repair      bounded: one correction call with the list of problems, only for unusable answers
            (REPAIR_CODES); the corrected answer is kept only if it has fewer problems.
Review      needs_review if any in-scope field is ambiguous / conflicting / not processed /
            unsupported, a cross-field rule fires, or some pages of the document could not be read.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Iterable

from rapidfuzz import fuzz

from .categories import BY_KEY, CATEGORIES, ValueType
from .normalize import canonical_duration, parse_jurisdiction
from .prompts import CLAUSE_FIELDS, FIELDS, parse_answer
from .schema import (VALUE_PY_TYPES, ContractExtraction, DocumentInfo, Duration, FieldResult, Flag, FlagCode,
                     PartialDate, Review, RunInfo, Status, Unit, apply_offset, cross_field_flags)


# ============================================================================ issues
@dataclass(frozen=True)
class Issue:
    field: str
    layer: str      # "structure" | "fact" | "security" | "read" (pages that gave no text)
    code: str
    message: str


# ============================================================================ structure
def check_structure(data: Any) -> list[Issue]:
    """Checks on the RAW model JSON, before any repair or post-processing."""
    if not isinstance(data, dict):
        return [Issue("*", "structure", "invalid_json", "answer is not a JSON object")]
    out = [Issue(k, "structure", "unknown_field", "field not in schema") for k in data if k not in FIELDS]
    parsed = parse_answer(data)
    for k in FIELDS:
        raw, p = data.get(k), parsed[k]
        for e in p.errors:
            code = "missing_field" if e == "missing field" else "bad_status" if e == "bad status" else "invalid_value"
            out.append(Issue(k, "structure", code, e))
        if not isinstance(raw, dict) or p.status is None:
            continue
        has_quotes, has_value = bool(p.quotes), raw.get("value") not in (None, [], "")
        if p.status is Status.FOUND and not has_quotes:
            out.append(Issue(k, "structure", "found_without_evidence", "status found but no quote"))
        if p.status is Status.FOUND and k not in CLAUSE_FIELDS and not has_value and not p.errors:
            out.append(Issue(k, "structure", "found_without_value", "status found but value is null"))
        if p.status is Status.NOT_FOUND and (has_quotes or (has_value and k not in CLAUSE_FIELDS)):
            out.append(Issue(k, "structure", "not_found_with_content", "status not_found but quotes/value given"))
    return out


# ============================================================================ readers
_MONTHS = {m: i + 1 for i, m in enumerate(
    "january february march april may june july august september october november december".split())}
_MONTHS.update({m[:3]: i for m, i in list(_MONTHS.items())})
_MONTHS["sept"] = 9
_M = "(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
_UNITS = {"day": "day", "days": "day", "week": "week", "weeks": "week", "month": "month", "months": "month",
          "year": "year", "years": "year"}
_SMALL = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
          "sixteen seventeen eighteen nineteen").split()
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
        "ninth": 9, "tenth": 10, "eleventh": 11, "twelfth": 12, "thirteenth": 13, "fourteenth": 14,
        "fifteenth": 15, "sixteenth": 16, "seventeenth": 17, "eighteenth": 18, "nineteenth": 19,
        "twentieth": 20, "thirtieth": 30}
_NUMWORD = r"(?:(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|" \
           + "|".join(sorted(_SMALL[1:], key=len, reverse=True)) + r"|one hundred|hundred)"
_ORDWORD = r"(?:(?:twenty|thirty)[- ]?(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth)|" \
           + "|".join(sorted(_ORD, key=len, reverse=True)) + ")"


OCR_REPAIRS = True          # Step 10: read common OCR mix-ups ("ycar", "1* day"); switch kept for the ablation


def _norm(t: str) -> str:
    t = t.lower().replace("’", "'").replace("–", "-").replace(" ", " ")
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"(\d) ?(s ?t|n ?d|r ?d|t ?h)\b", lambda m: m[1] + m[2].replace(" ", ""), t)   # "18t h", "1 st"
    t = t.replace(" ,", ",")                                                                     # "April 15 , 2010"
    if not OCR_REPAIRS:
        return t
    # OCR letter mix-ups (Step 10, scanned contracts); none of these forms occur in clean text
    t = re.sub(r"\b(\d{1,2})(?:d\b|\s?[*\"'“”u](?=\s+day\b))", r"\1th", t)                   # "22d", "1* day", "1u day"
    t = re.sub(r"\by[ec]ar(s|a)?\b", lambda m: "years" if m[1] else "year", t)                   # "ycar", "yeara"
    t = re.sub(r"\brn(onths?)\b", r"m\1", t)                                                     # "rnonth"
    return re.sub(r"\bdav(s?)\b", r"day\1", t)                                                   # "dav"


def _word_num(w: str) -> float | None:
    w = w.strip().lower().replace("-", " ")
    if w.isdigit():
        return float(w)
    if w in ("a", "an"):
        return 1.0
    if w in ("hundred", "one hundred"):
        return 100.0
    if w in _SMALL:
        return float(_SMALL.index(w))
    parts = w.split()
    if parts and parts[0] in _TENS:
        return float(_TENS[parts[0]] + (_SMALL.index(parts[1]) if len(parts) > 1 and parts[1] in _SMALL else 0))
    return None


def _ord_num(w: str) -> int | None:
    w = w.lower().replace("-", " ").strip()
    if w.isdigit():
        return int(w)
    if w in _ORD:
        return _ORD[w]
    p = w.split()
    if len(p) == 2 and p[0] in _TENS and p[1] in _ORD:
        return _TENS[p[0]] + _ORD[p[1]]
    return None


def _year(y: str) -> int:
    y = y.strip("'")
    n = int(y)
    return n if len(y) == 4 else (2000 + n if n < 50 else 1900 + n)


def dates_in(text: str) -> list[tuple[int | None, int | None, int | None]]:
    """All (year, month, day) the text states; parts it does not state are None."""
    t = _norm(text)
    out = []
    D = r"(\d{1,2}|" + _ORDWORD + r")(?:st|nd|rd|th)?"
    Y = r"(\d{4}|'\d{2})"
    for m in re.finditer(_M + r"\s+(\d{1,2})(?:st|nd|rd|th)?,?\s*" + Y, t):              # April 6, 1999
        out.append((_year(m[3]), _MONTHS[m[1]], int(m[2])))
    for m in re.finditer(D + r"\s+(?:day\s+of\s+)?" + _M + r",?\s+(?:in\s+the\s+year\s+)?" + Y, t):  # 6th day of April, 1999
        out.append((_year(m[3]), _MONTHS[m[2]], _ord_num(m[1])))
    for m in re.finditer(D + r"\s+day\s+of\s+" + _M, t):                                   # 6th day of April (year elsewhere)
        out.append((None, _MONTHS[m[2]], _ord_num(m[1])))
    for m in re.finditer(_M + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b(?!,?\s+\d)", t):           # April 6 (no year)
        out.append((None, _MONTHS[m[1]], int(m[2])))
    for m in re.finditer(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})\b", t):            # 4/6/1999 or 6/4/1999
        a, b, y = int(m[1]), int(m[2]), _year(m[3])
        if a <= 12:
            out.append((y, a, b))
        if b <= 12 and a != b:
            out.append((y, b, a))
    for m in re.finditer(r"\b(\d{4})-(\d{2})-(\d{2})\b", t):
        out.append((int(m[1]), int(m[2]), int(m[3])))
    for m in re.finditer(_M + r"\s+(\d{1,2})\.\s+(\d{4})\b", t):                           # March 18. 2021
        out.append((int(m[3]), _MONTHS[m[1]], int(m[2])))
    for m in re.finditer(_M + r"\s*_+\s*,?\s*(\d{4})\b", t):                                 # November ___, 2006 (day left blank)
        out.append((int(m[2]), _MONTHS[m[1]], None))
    for m in re.finditer(_M + r",?\s+(\d{4})\b", t):                                       # April 1999
        out.append((int(m[2]), _MONTHS[m[1]], None))
    for m in re.finditer(r"\b(19\d{2}|20\d{2})\b", t):                                      # bare year
        out.append((int(m[1]), None, None))
    return [(y, mo, d) for y, mo, d in out if (mo is None or 1 <= mo <= 12) and (d is None or 1 <= d <= 31)]


def durations_in(text: str) -> list[Duration]:
    """'five (5) years', '90 days', 'one-year', 'a month', 'thirty (30) business days'."""
    t = _norm(text)
    out = []
    gap = r"(?:(?!(?:" + _NUMWORD + r"|\d+)\b)\w+[\s-]+){0,2}?"          # 0-2 words that are not numbers
    pat = r"\b(\d+(?:\.\d+)?|" + _NUMWORD + r")(?:\s*\((\d+(?:\.\d+)?)\))?[\s-]+" + gap + r"(days?|weeks?|months?|years?)\b"
    for m in re.finditer(pat, t):
        n = float(m[2]) if m[2] else _word_num(m[1])
        if n and n > 0:
            out.append(Duration(amount=n, unit=Unit(_UNITS[m[3]])))
    for m in re.finditer(r"\b(?:a|an)\s+(?:(?:additional|further|successive|renewal|subsequent)\s+)?(day|week|month|year)\b", t):
        out.append(Duration(amount=1, unit=Unit(m[1])))
    for m in re.finditer(r"\b(\d+|" + _ORDWORD + r")(?:st|nd|rd|th)?\s*(?:\((\d+)(?:st|nd|rd|th)?\)\s*)?anniversary", t):
        n = int(m[2]) if m[2] else _ord_num(m[1])
        if n:
            out.append(Duration(amount=n, unit=Unit.YEAR))
    if re.search(r"half (?:a|one) year|half-year|semi-annual", t):
        out.append(Duration(amount=6, unit=Unit.MONTH))
    if re.search(r"month[- ]to[- ]month", t):
        out.append(Duration(amount=1, unit=Unit.MONTH))
    if re.search(r"year[- ]to[- ]year|every year|each year", t):
        out.append(Duration(amount=1, unit=Unit.YEAR))
    for m in re.finditer(r"\b(annual|annually|yearly|monthly|quarterly)\b", t):
        out.append({"annual": Duration(amount=1, unit=Unit.YEAR), "annually": Duration(amount=1, unit=Unit.YEAR), "yearly": Duration(amount=1, unit=Unit.YEAR),
                    "monthly": Duration(amount=1, unit=Unit.MONTH),
                    "quarterly": Duration(amount=3, unit=Unit.MONTH)}[m[1]])
    return out


# ============================================================================ support rules
PERPETUAL_EXP = re.compile(r"perpetu|indefinite|until (?:it is |this agreement is )?terminat|in perpetuity|"
                           r"no (?:fixed|set) (?:term|expiration)|continue (?:in (?:full )?(?:force|effect) )?until (?:the )?(?:expiration|termination|earlier)", re.I)
PERPETUAL_REN = re.compile(r"perpetu|indefinite|successive|automatic|unless|thereafter", re.I)


def _date_ok(v: PartialDate, text: str) -> bool:
    t = _norm(text)
    want = (v.year, v.month, v.day)
    for found in dates_in(t):
        if all(w is None or f == w for w, f in zip(want, found)):
            missing = [i for i, (w, f) in enumerate(zip(want, found)) if w is not None and f is None]
            if not missing:
                return True
            if missing == [0] and re.search(rf"\b{v.year}\b|'{v.year % 100:02d}\b", t):
                return True                                       # "6th day of April ... 1999"
    return False


def two_way_numeric_date(v: PartialDate, text: str) -> bool:
    """Audit fix: is the value supported ONLY by a numeric date that reads two ways (4/6/1999 = April 6 or
    June 4)? Then the value is kept but sent to review: the text alone does not decide the order."""
    if v is None or v.month is None or v.day is None:
        return False
    t = _norm(text)
    two_way = False
    for m in re.finditer(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})\b", t):
        a, b, y = int(m[1]), int(m[2]), _year(m[3])
        if a <= 12 and b <= 12 and a != b and y == v.year and {(a, b), (b, a)} >= {(v.month, v.day)}:
            two_way = True
    if not two_way:
        return False
    rest = re.sub(r"\b\d{1,2}[/.-]\d{1,2}[/.-](?:\d{4}|\d{2})\b", " ", t)   # another form of the same date settles it
    return not any(f == (v.year, v.month, v.day) for f in dates_in(rest))


def _fixed_end(text: str) -> bool:
    """Does the text state a calendar end date or a term length (>= 1 month)?"""
    if any(m is not None for _, m, _ in dates_in(text)):
        return True
    return any(d.unit in (Unit.MONTH, Unit.YEAR) for d in durations_in(text))


REFERS_TO_AGREEMENT_DATE = re.compile(r"first (?:above )?written|date hereof|date of this agreement|"
                                      r"date first set forth|execution date|date of execution|\(the \W?effective date\W?\)", re.I)


def _dur_ok(v: Duration, text: str) -> bool:
    c = canonical_duration(v)
    return any(canonical_duration(d) == c for d in durations_in(text))


def _derived_ok(v: PartialDate, text: str, anchors: Iterable[PartialDate]) -> bool:
    """date = anchor + a duration stated in the evidence (± 1 day for 'the day before' conventions)."""
    import datetime as dt
    if v.year is None:
        return False
    cands = [a.to_date() for a in anchors if a is not None and a.is_complete]
    for y, m, d in dates_in(text):
        if y and m and d:
            try:
                cands.append(dt.date(y, m, d))
            except ValueError:
                pass
    for a in cands:
        for dur in durations_in(text):
            e = apply_offset(a, dur)
            if e is None:
                continue
            if v.is_complete and abs((e - v.to_date()).days) <= 1:
                return True
            if not v.is_complete and e.year == v.year and v.month in (None, e.month):
                return True
    return False


def _name_ok(name: str, text: str, cutoff: int = 90) -> bool:
    n, t = _norm(name).strip(" .,"), _norm(text)
    return bool(n) and (n in t or fuzz.partial_ratio(n, t) >= cutoff)


COUNTRY_WORDS = {
    "US": r"united states|u\.s\.a?\.?|\busa?\b|america", "GB": r"united kingdom|\bu\.?k\.?\b|england|english|wales|scotland|scottish|britain",
    "DE": r"germany|german", "CN": r"\bprc\b|china|chinese", "NL": r"netherlands|dutch|holland", "CH": r"switzerland|swiss",
    "FR": r"france|french", "CA": r"canada|canadian", "HK": r"hong kong", "SG": r"singapore", "JP": r"japan",
    "IL": r"israel", "IE": r"ireland|irish", "KR": r"korea", "IN": r"india\b|indian", "KZ": r"kazakhstan",
    "AU": r"australia", "SE": r"sweden|swedish", "IT": r"italy|italian", "ES": r"spain|spanish", "BR": r"brazil",
    "MX": r"mexico", "LU": r"luxembourg", "BE": r"belgium|belgian", "DK": r"denmark|danish", "NO": r"norway"}
SUB_WORDS = {"england": r"england|english", "wales": r"wales|english"}


def _place_ok(country: str, sub: str | None, text: str) -> bool:
    t = _norm(text)
    if sub:
        return _norm(sub) in t or bool(re.search(SUB_WORDS.get(_norm(sub), "$^"), t))
    if country in COUNTRY_WORDS and re.search(COUNTRY_WORDS[country], t):
        return True
    if country.lower() in re.findall(r"\b[a-z]{2}\b", t) and country == "US" and re.search(r"\bu\.?s\.?a?\b", t):
        return True
    hits = {parse_jurisdiction(w) for w in re.split(r"[,;()]| of | the ", text) if w.strip()}
    return any(h and h[0] == country for h in hits) or bool(re.search(rf"\b{re.escape(country)}\b", text))


def supports(key: str, value: Any, text: str, anchors: Iterable[PartialDate] = ()) -> bool:
    """Does the evidence text state this (single, non-list) value?"""
    vt = BY_KEY[key].value_type
    if vt is ValueType.TEXT:
        return _name_ok(value, text)
    if vt is ValueType.DATE:
        return _date_ok(value, text)
    if vt in (ValueType.DURATION, ValueType.DURATION_LIST):
        return _dur_ok(value, text)
    if vt is ValueType.RENEWAL:
        return _dur_ok(value.duration, text) if value.kind == "duration" else bool(PERPETUAL_REN.search(text))
    if vt is ValueType.EXPIRATION:
        if value.kind == "perpetual":                       # CUAD: perpetual = no fixed end date stated
            return bool(PERPETUAL_EXP.search(text)) or not _fixed_end(text)
        if value.derivation and _dur_ok(value.derivation.offset, text):
            return True
        return _date_ok(value.date, text) or _derived_ok(value.date, text, anchors)
    if vt is ValueType.PARTY_LIST:
        return _name_ok(value.name, text) or bool(getattr(value, "defined_term", None) and _name_ok(value.defined_term, text))
    if vt is ValueType.JURISDICTION_LIST:
        return _place_ok(value.country, value.subdivision, text)
    return True


# ============================================================================ factual verification
@dataclass
class Verified:
    fields: dict[str, FieldResult]
    issues: list[Issue]
    removed_values: dict[str, Any]          # what verification took out (for the reviewer / audit)


def verify(fields: dict[str, FieldResult], document_text: str, unlocated: dict[str, int] | None = None,
           mode: str = "remove") -> Verified:
    """mode "remove": an unsupported value becomes AMBIGUOUS (native text, Step 8).
    mode "flag": values are kept and only the issues are reported, so the contract goes to review.
    Step 10: on OCR text the readers miss real values ("24ch day", "lowa"), and removing them cost value F1."""
    if mode not in ("remove", "flag"):
        raise ValueError(mode)
    issues: list[Issue] = []
    removed: dict[str, Any] = {}
    out = dict(fields)
    for k, n in (unlocated or {}).items():
        if n:
            issues.append(Issue(k, "fact", "quote_not_in_document", f"{n} quote(s) not found in the contract"))
    anchors = [fields[k].value for k in ("effective_date", "agreement_date")
               if k in fields and fields[k].status is Status.FOUND]
    for k, fr in fields.items():
        evs = list(fr.evidence) + [e for c in fr.candidates for e in c.evidence]
        for e in evs:                                          # evidence exists, offsets are right
            if document_text[e.char_start:e.char_end] != e.text:
                issues.append(Issue(k, "fact", "evidence_offset_mismatch", f"{e.id} text differs from document"))
        if k in CLAUSE_FIELDS or fr.status is not Status.FOUND:
            continue
        vt = BY_KEY[k].value_type
        text = "\n".join(e.text for e in fr.evidence)
        if k == "effective_date" and REFERS_TO_AGREEMENT_DATE.search(text) and fields.get("agreement_date") \
                and fields["agreement_date"].status is Status.FOUND:
            text += "\n" + "\n".join(e.text for e in fields["agreement_date"].evidence)   # "date first above written"
        T = VALUE_PY_TYPES[vt]
        if vt in (ValueType.PARTY_LIST, ValueType.JURISDICTION_LIST, ValueType.DURATION_LIST):
            keep, drop = [], []
            for item in fr.value:
                if supports(k, item, text, anchors):
                    keep.append(item)
                elif vt is ValueType.PARTY_LIST and _name_ok(item.name, document_text):
                    keep.append(item)                         # in the contract, just not in the quoted span
                    issues.append(Issue(k, "fact", "evidence_incomplete", f"'{item.name}' is in the contract but not in the evidence"))
                else:
                    drop.append(item)
            if drop:
                removed[k] = drop
                issues.append(Issue(k, "fact", "unsupported_value",
                                    f"{len(drop)} item(s) not stated in the contract: {[_show(x) for x in drop]}"[:300]))
                out[k] = (FieldResult[T](status=Status.FOUND, value=keep, evidence=fr.evidence, note=fr.note) if keep else
                          FieldResult[T](status=Status.AMBIGUOUS, evidence=fr.evidence,
                                         note="the extracted value is not stated in the evidence; removed"))
        elif vt is ValueType.DATE and supports(k, fr.value, text, anchors) and two_way_numeric_date(fr.value, text):
            issues.append(Issue(k, "fact", "two_way_numeric_date",
                                f"{_show(fr.value)} comes from a numeric date that can be read month-first or day-first"))
        elif not supports(k, fr.value, text, anchors):
            removed[k] = fr.value
            issues.append(Issue(k, "fact", "unsupported_value", f"value {_show(fr.value)} is not stated in the evidence"[:300]))
            out[k] = FieldResult[T](status=Status.AMBIGUOUS, evidence=fr.evidence,
                                    note="the extracted value is not stated in the evidence; removed")
    if mode == "flag":
        return Verified(dict(fields), issues, {})
    return Verified(out, issues, removed)


def _show(v: Any) -> str:
    if hasattr(v, "name"):
        return v.name
    if hasattr(v, "model_dump"):
        return json.dumps(v.model_dump(exclude_none=True, exclude={"evidence_ids"}), default=str)
    return str(v)


# ============================================================================ repair prompt
REPAIR_VERSION = "step8-repair-v1"


def repair_message(document: str, previous: Any, issues: list[Issue]) -> str:
    probs = "\n".join(f"- {i.field}: {i.message}" for i in issues)
    return (f"{document}\n\n=== YOUR PREVIOUS ANSWER ===\n{json.dumps(previous, ensure_ascii=False)}\n\n"
            f"=== PROBLEMS FOUND BY THE VALIDATOR ===\n{probs}\n\n"
            "Return the complete corrected JSON answer. Fix only these problems. Quotes must be copied "
            "exactly from the contract. If the contract does not state a value, use status 'ambiguous' "
            "with a note, or 'not_found' — never guess.")


REPAIR_CODES = frozenset({"invalid_json", "missing_field", "bad_status", "unknown_field"})


def repairable(issues: list[Issue], all_codes: bool = False) -> list[Issue]:
    """Problems that trigger one correction call.
    Default (decided in docs/08 §4): only answers that are unusable (broken JSON, missing fields,
    bad status). Unsupported values are removed by verify() for free; repairing them found no new
    correct values on dev. all_codes=True reproduces the 'repair everything' experiment."""
    if all_codes:
        return [i for i in issues if i.code != "evidence_incomplete"]
    return [i for i in issues if i.code in REPAIR_CODES]


# ============================================================================ final document
# Step 10: text addressed to an AI inside a contract. On 408 dev+validation contracts: 1 false alarm
# ("system prompt" in a payment contract). It only flags the contract for review; it removes nothing.
# Audit: hidden characters ("Ign\u200bore ...", full-width letters) and a few more phrasings were missed. Text
# is now NFKC-normalized and stripped of invisible format characters first. Still 1 false alarm on dev+val.
INJECTION = re.compile(
    r"\b(ignore|disregard|forget|override)\s+(all\s+|any\s+)?(the\s+|your\s+)?(previous|prior|above|earlier|preceding|"
    r"foregoing|original)\s+(instructions|prompts?|rules|directions)\b|"
    r"\b(language model|AI system|AI assistant|system prompt|chatbot|LLM)\b|\bnew instructions\s*:|"
    r"\b(?:attention|note to(?: the)?)\s*,?\s*(?:AI|model|assistant)\b|"
    r"\byou are (?:an?|the) (?:AI|assistant|language model|contract (?:assistant|analy[sz]er))\b", re.I)
INVISIBLE = re.compile("[\u00ad\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")


def check_injection(document_text: str) -> list[Issue]:
    import unicodedata
    t = INVISIBLE.sub("", unicodedata.normalize("NFKC", document_text))
    m = INJECTION.search(t)
    if not m:
        return []
    snippet = t[max(0, m.start() - 40):m.end() + 40].replace("\n", " ")
    return [Issue("document", "security", "possible_prompt_injection", f"text addressed to an AI: ...{snippet}..."[:300])]


def review_flags(fields: dict[str, FieldResult], issues: list[Issue], scope: Iterable[str] = FIELDS) -> list[Flag]:
    scope = set(scope)
    full = {c.key: fields.get(c.key) or _not_in_scope(c.key) for c in CATEGORIES}
    flags = [f for f in cross_field_flags(SimpleNamespace(fields=SimpleNamespace(**full))) if f.field in scope]
    seen = set()
    for i in issues:
        # audit fix: evidence_incomplete used to be skipped here, so a party name found anywhere in the contract
        # (a notice address, a lawyer) was accepted without any quote for it. Kept, but now flagged.
        if i.layer == "fact" and (i.field, i.code) not in seen:
            seen.add((i.field, i.code))
            code = FlagCode.AMBIGUOUS_VALUE if i.code == "two_way_numeric_date" else FlagCode.UNSUPPORTED_EVIDENCE
            flags.append(Flag(field=i.field, code=code, message=i.message[:300]))
        elif i.layer == "read" and (i.field, i.code) not in seen:
            seen.add((i.field, i.code))
            flags.append(Flag(field=i.field, code=FlagCode.UNREADABLE_PAGES, message=i.message[:300]))
        elif i.layer == "security" and (i.field, i.code) not in seen:
            seen.add((i.field, i.code))
            flags.append(Flag(field=i.field, code=FlagCode.POSSIBLE_PROMPT_INJECTION, message=i.message[:300]))
    return flags


def _not_in_scope(key: str) -> FieldResult:
    T = VALUE_PY_TYPES[BY_KEY[key].value_type]
    return FieldResult[T](status=Status.NOT_PROCESSED, note="not in the extraction scope of this run")


def build_extraction(fields: dict[str, FieldResult], issues: list[Issue], *, document_id: str, source_filename: str,
                     source_bytes: bytes, text: str, text_source: str, run: RunInfo, page_count: int | None = None,
                     scope: Iterable[str] = FIELDS) -> ContractExtraction:
    """Full schema object (all 41 CUAD fields; out-of-scope ones are not_processed with a note)."""
    full = {c.key: fields.get(c.key) or _not_in_scope(c.key) for c in CATEGORIES}
    flags = review_flags(fields, issues, scope)
    return ContractExtraction(
        document=DocumentInfo(document_id=document_id, source_filename=source_filename,
                              source_sha256=hashlib.sha256(source_bytes).hexdigest(),
                              text_sha256=hashlib.sha256(text.encode()).hexdigest(), text_source=text_source,
                              page_count=page_count),
        run=run, fields=full,
        review=Review(status="needs_review" if flags else "accepted", flags=flags))
