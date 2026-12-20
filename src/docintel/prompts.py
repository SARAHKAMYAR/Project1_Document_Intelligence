"""Step 5 prompt strategies for one-call, whole-document extraction.

All strategies ask for the same JSON keys and value types (Gemini structured output),
so their answers are parsed and scored the same way. What changes is the guidance:

  zero_shot        field name + CUAD one-line description; bare JSON Schema
  few_shot         zero_shot + worked examples (real dev excerpts with gold answers)
  schema_guided    detailed field definitions, normalization and status rules,
                   and a JSON Schema with a description on every property
  schema_few_shot  schema_guided + the same worked examples

Prompt text is versioned (PROMPT_VERSION); change it and the cache key changes.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import re
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from pydantic import ValidationError

from .categories import BY_KEY, ValueType
from .normalize import parse_jurisdiction
from .schema import (DateDerivation, Duration, Expiration, Jurisdiction, PartialDate, Renewal, Status, Unit,
                     apply_offset)

PROMPT_VERSION = "step5-v1"
STRATEGIES = ("zero_shot", "few_shot", "schema_guided", "schema_few_shot")

VALUE_FIELDS = ("document_name", "parties", "agreement_date", "effective_date", "expiration_date",
                "renewal_term", "notice_to_terminate_renewal", "governing_law", "warranty_duration")
CLAUSE_FIELDS = ("anti_assignment", "license_grant", "cap_on_liability", "termination_for_convenience",
                 "audit_rights", "exclusivity")
FIELDS = VALUE_FIELDS + CLAUSE_FIELDS

# ----------------------------------------------------------------------------- JSON Schema
_INT = {"type": ["integer", "null"]}
DATE = {"type": ["object", "null"], "properties": {"year": _INT, "month": _INT, "day": _INT},
        "required": ["year", "month", "day"]}
DURATION = {"type": ["object", "null"], "properties": {
    "amount": {"type": "number"}, "unit": {"type": "string", "enum": [u.value for u in Unit]}},
    "required": ["amount", "unit"]}
VALUE_SCHEMA: dict[ValueType, dict] = {
    ValueType.TEXT: {"type": ["string", "null"]},
    ValueType.PARTY_LIST: {"type": ["array", "null"], "items": {"type": "object", "properties": {
        "name": {"type": "string"}, "defined_term": {"type": ["string", "null"]}}, "required": ["name", "defined_term"]}},
    ValueType.DATE: DATE,
    ValueType.EXPIRATION: {"type": ["object", "null"], "properties": {
        "kind": {"type": "string", "enum": ["date", "perpetual"]},
        "date": DATE,
        "derivation": {"type": ["object", "null"], "properties": {
            "anchor": {"type": "string", "enum": ["effective_date", "agreement_date"]}, "offset": DURATION},
            "required": ["anchor", "offset"]}},
        "required": ["kind", "date", "derivation"]},
    ValueType.RENEWAL: {"type": ["object", "null"], "properties": {
        "kind": {"type": "string", "enum": ["duration", "perpetual"]}, "duration": DURATION,
        "successive": {"type": "boolean"}}, "required": ["kind", "duration", "successive"]},
    ValueType.DURATION: DURATION,
    ValueType.JURISDICTION_LIST: {"type": ["array", "null"], "items": {"type": "object", "properties": {
        "country": {"type": "string"}, "subdivision": {"type": ["string", "null"]}}, "required": ["country", "subdivision"]}},
}

# property descriptions used only by the schema-guided strategies
DESCRIPTIONS = {
    ValueType.DATE: "Calendar date. Unknown or redacted parts are null.",
    ValueType.EXPIRATION: "kind=date with date, or with derivation if the end is a period from a start date; kind=perpetual if no end.",
    ValueType.RENEWAL: "Length of each renewal period; successive=true if it can renew more than once.",
    ValueType.DURATION: "Number and unit exactly as stated (12 months stays 12 month).",
    ValueType.PARTY_LIST: "Every contracting party; name as written, defined_term is the short name in quotes.",
    ValueType.JURISDICTION_LIST: "country = ISO 3166-1 alpha-2 (US, GB, CA...); subdivision = state/province/England etc.",
    ValueType.TEXT: "The title of the agreement as written.",
}


def _field_schema(key: str, described: bool) -> dict:
    cat = BY_KEY[key]
    if key in CLAUSE_FIELDS:
        value = {"type": "null"}
    else:
        vt = ValueType.DURATION if key == "warranty_duration" else cat.value_type
        value = copy.deepcopy(VALUE_SCHEMA[vt])
        if described:
            value["description"] = DESCRIPTIONS[vt]
    props = {
        "status": {"type": "string", "enum": ["found", "not_found", "ambiguous"]},
        "quotes": {"type": "array", "items": {"type": "string"}},
        "value": value,
        "note": {"type": ["string", "null"]},
    }
    if described:
        props["status"]["description"] = ("found: the contract answers it; not_found: no such text; "
                                          "ambiguous: text exists but the value cannot be fixed from this contract alone.")
        props["quotes"]["description"] = "Exact passages copied word for word from the contract."
        props["note"]["description"] = "Short reason, required when status is ambiguous."
    return {"type": "object", "properties": props, "required": ["status", "quotes", "value", "note"]}


def response_schema(strategy: str) -> dict:
    described = strategy.startswith("schema")
    return {"type": "object", "properties": {k: _field_schema(k, described) for k in FIELDS}, "required": list(FIELDS)}


# ----------------------------------------------------------------------------- instructions
_BASE = ("You extract information from a commercial contract for a legal review. "
         "Answer every field. For each field give status, exact quotes from the contract, and the value.")

_RULES = """General rules
1. Quotes: copy passages from the contract word for word (no paraphrase, no "..."). Give every passage that answers the field. Keep each quote to the shortest complete sentence or clause.
2. Status: "found" if the contract answers the field. "not_found" if it does not (value null, no quotes). "ambiguous" if relevant text exists but the value cannot be determined from this contract alone, e.g. it depends on another agreement, an event, or redacted text (value null, quotes given, note says why).
3. Use only this contract. Never guess, never use outside knowledge.
4. Redacted text such as [***] is unknown: put null for that part.
5. Numbers: write digits ("twelve (12)" -> 12). Keep the unit used in the contract (12 months stays amount 12, unit month; do not convert).
6. Clause fields (value is always null): status found if the contract has such a clause, with its quotes.

Field definitions"""

_FIELD_RULES = {
    "document_name": "The title of the agreement as written at the top, e.g. \"DISTRIBUTOR AGREEMENT\".",
    "parties": "Every party that signs the contract. name = legal name as written (no address, no role words). "
               "defined_term = its short name in quotes, e.g. \"Company\", else null. Do not list collective terms "
               "(\"the Parties\") or affiliates that do not sign.",
    "agreement_date": "The date the contract is dated or signed (\"dated as of\", \"made on\"). "
                      "Two-digit years: 00-49 -> 20xx, 50-99 -> 19xx. Missing parts are null.",
    "effective_date": "The date the contract starts to have effect. If it is effective on the date of the agreement, "
                      "give that date. If it starts on an event with no date (e.g. regulatory approval), status ambiguous.",
    "expiration_date": "When the initial term ends. A fixed end date -> kind date with date. A term counted from a start "
                       "(\"three years from the Effective Date\", \"one year after signing\") -> kind date, date null, "
                       "derivation {anchor: effective_date or agreement_date, offset}. No end (\"perpetual\", continues "
                       "until terminated) -> kind perpetual. Not the renewal terms.",
    "renewal_term": "Length of a renewal period after the initial term (\"renews for successive one-year periods\" -> "
                    "1 year, successive true). Renews forever without a period length -> kind perpetual.",
    "notice_to_terminate_renewal": "Notice a party must give to stop the renewal (\"at least 90 days before the end of "
                                   "the term\" -> 90 day).",
    "governing_law": "The law(s) that govern the contract (\"governed by the laws of the State of New York\" -> US, New York). "
                     "Not the courts or venue unless they state the governing law. England -> GB, England.",
    "warranty_duration": "How long a warranty (product/service) lasts after delivery or acceptance.",
}

_EXPRESSIONS = """Same meaning, same value (examples of normalization):
- "Contract duration: 12 months." -> offset {amount: 12, unit: month}
- "shall remain valid for one year" / "a one-year agreement" -> offset {amount: 1, unit: year}
- "for a period of twelve months" -> offset {amount: 12, unit: month}
- "until one year after signing" -> anchor agreement_date, offset {amount: 1, unit: year}"""


@dataclass
class Example:
    field: str
    excerpt: str
    answer: dict


def instructions(strategy: str, examples: list[Example] | None = None) -> str:
    parts = [_BASE]
    if strategy.startswith("schema"):
        parts.append(_RULES)
        parts += [f'- {k}: {_FIELD_RULES.get(k, BY_KEY[k].description)}' for k in FIELDS]
        parts.append(_EXPRESSIONS)
    else:
        parts.append("Fields:")
        parts += [f"- {k}: {BY_KEY[k].description}" for k in FIELDS]
    if strategy.endswith("few_shot") and examples:
        parts.append("Worked examples (short excerpts from other contracts; answer for one field each):")
        for e in examples:
            parts.append(f"[{e.field}] Excerpt: \"{e.excerpt}\"\nAnswer: {json.dumps(e.answer, ensure_ascii=False)}")
    return "\n".join(parts)


# ----------------------------------------------------------------------------- examples from dev gold
def gold_to_answer(key: str, gold_values: list, span_text: str) -> dict:
    vt = BY_KEY[key].value_type
    v: Any = None
    if key in CLAUSE_FIELDS:
        v = None
    elif vt is ValueType.TEXT:
        v = gold_values[0]
    elif vt is ValueType.PARTY_LIST:
        v = [{"name": p["name"], "defined_term": (p["defined_terms"] or [None])[0]} for p in gold_values]
    elif vt is ValueType.JURISDICTION_LIST:
        v = [{"country": c, "subdivision": s} for c, s in gold_values]
    elif vt is ValueType.EXPIRATION:
        g = gold_values[0]
        v = {"kind": g["kind"], "date": g.get("date"), "derivation": None}
    else:
        v = gold_values[0]
    return {"status": "found", "quotes": [span_text], "value": v, "note": None}


def build_examples(contracts: dict, gold_rows: dict, titles: list[str], max_chars: int = 600,
                   target: int = 250) -> list[Example]:
    """One example per field from the dev example pool (deterministic).

    Value fields: the excerpt is the contract text window that covers all gold spans of the
    field (so a parties example shows every party), gold value fully parsed (no notes).
    Clause fields: one gold span of 60..max_chars characters.
    Skipped: excerpts with '*' redactions (e.g. CUAD labels "a duration of * years" as
    Perpetual) and multi-line document titles.
    The candidate whose excerpt length is closest to `target` characters wins."""
    out = []
    for key in FIELDS:
        if key == "warranty_duration":
            continue                                   # no CUAD value gold to build an answer from
        cands = []
        for t in sorted(titles):
            c = contracts[t]
            spans = sorted(c.spans.get(key, []), key=lambda s: s.start)
            if not spans:
                continue
            if key in VALUE_FIELDS:
                g = gold_rows.get((t, key))
                if not g or g["status"] != "value" or g["notes"]:
                    continue
                a, b = spans[0].start, max(s.end for s in spans)
                if b - a > max_chars:
                    continue
                quotes = [" ".join(s.text.split()) for s in spans]
                if "*" in c.text[a:b] or any("\n" in v for v in g["values"] if isinstance(v, str)):
                    continue                           # hidden text / glued titles teach the wrong answer
                cands.append((abs((b - a) - target), t, " ".join(c.text[a:b].split()), quotes, g["values"]))
            else:
                for s in spans:
                    if 60 <= len(s.text) <= max_chars and "*" not in s.text:
                        q = " ".join(s.text.split())
                        cands.append((abs(len(q) - target), t, q, [q], []))
        if cands:
            _, t, excerpt, quotes, vals = min(cands)
            ans = gold_to_answer(key, vals, quotes[0])
            ans["quotes"] = quotes
            out.append(Example(key, excerpt, ans))
    return out


# ----------------------------------------------------------------------------- parse answers
@dataclass
class Parsed:
    status: Status | None
    quotes: list[str]
    value: Any
    errors: list[str] = field(default_factory=list)


def _date(d) -> PartialDate | None:
    if not d or all(d.get(k) is None for k in ("year", "month", "day")):
        return None
    return PartialDate(**{k: d.get(k) for k in ("year", "month", "day")})


def _full(d: PartialDate | None) -> dt.date | None:
    if d and d.year and d.month and d.day:
        try:
            return dt.date(d.year, d.month, d.day)
        except ValueError:
            return None
    return None


def _country(c: str) -> str:
    """Deterministic fix for country names: 'United States', 'U.S.A.' -> 'US' (Step 5 finding)."""
    c = c.strip()
    if re.fullmatch(r"[A-Za-z]{2}", c):
        return c.upper()
    hit = parse_jurisdiction(c.replace(".", ""))
    return hit[0] if hit else c


def parse_answer(data: dict, resolve: bool = True) -> dict[str, Parsed]:
    """Model JSON -> typed values. Invalid values are dropped and recorded in `errors`
    (schema compliance). Expiration derivations are computed deterministically from the
    anchor date found in the same answer (resolve=False leaves them as ("derive", {...})
    so that chunk merging can resolve them with document-level anchors)."""
    out: dict[str, Parsed] = {}
    for key in FIELDS:
        raw = (data or {}).get(key)
        if not isinstance(raw, dict):
            out[key] = Parsed(None, [], None, ["missing field"])
            continue
        errs: list[str] = []
        try:
            status = Status(raw.get("status"))
        except ValueError:
            status, errs = None, ["bad status"]
        quotes = [q for q in (raw.get("quotes") or []) if isinstance(q, str) and q.strip()]
        v, val = raw.get("value"), None
        vt = ValueType.DURATION if key == "warranty_duration" else BY_KEY[key].value_type
        try:
            if key in CLAUSE_FIELDS or v is None:
                val = None
            elif vt is ValueType.TEXT:
                val = v.strip() or None
            elif vt is ValueType.PARTY_LIST:
                val = [SimpleNamespace(name=p["name"].strip(), defined_term=p.get("defined_term"))
                       for p in v if p.get("name", "").strip()] or None
            elif vt is ValueType.JURISDICTION_LIST:
                val = [Jurisdiction(country=_country(j["country"]), subdivision=j.get("subdivision")) for j in v] or None
            elif vt is ValueType.DATE:
                val = _date(v)
            elif vt is ValueType.DURATION:
                val = Duration(**v)
            elif vt is ValueType.RENEWAL:
                val = Renewal(kind=v["kind"], duration=Duration(**v["duration"]) if v.get("duration") else None,
                              successive=bool(v.get("successive")))
            elif vt is ValueType.EXPIRATION:
                if v["kind"] == "perpetual":
                    val = Expiration(kind="perpetual")
                else:
                    d = _date(v.get("date"))
                    if d is None and v.get("derivation"):
                        val = ("derive", v["derivation"])      # resolved below, once anchors are parsed
                    else:
                        val = Expiration(kind="date", date=d)
        except (ValidationError, KeyError, TypeError, ValueError, AttributeError) as e:
            errs.append(f"invalid value: {type(e).__name__}")
            val = None
        out[key] = Parsed(status, quotes, val, errs)

    if resolve:
        resolve_derivation(out)
    return out


def resolve_derivation(out: dict[str, "Parsed"]) -> None:
    """Turn an expiration ("derive", {anchor, offset}) into a date using the parsed anchor date."""
    exp = out.get("expiration_date")
    if exp and isinstance(exp.value, tuple):
        der = exp.value[1]
        used = der.get("anchor") if der.get("anchor") in ("effective_date", "agreement_date") else None
        anchor = _full(out[used].value) if used in out else None
        if anchor is None and used == "effective_date":       # effective date often = agreement date
            used, anchor = "agreement_date", _full(out["agreement_date"].value)
        exp.value = None
        try:
            off = Duration(**der["offset"])
            end = apply_offset(anchor, off) if anchor else None
            if end:
                exp.value = Expiration(kind="date", date=PartialDate(year=end.year, month=end.month, day=end.day),
                                       derivation=DateDerivation(anchor=used, offset=off))
            else:
                exp.errors.append("derivation without usable anchor date")
        except (ValidationError, KeyError, TypeError) as e:
            exp.errors.append(f"invalid derivation: {type(e).__name__}")


def as_prediction(p: Parsed):
    """Object accepted by evaluation.values.value_counts (needs .status and .value)."""
    return SimpleNamespace(status=p.status or Status.NOT_PROCESSED, value=p.value)
