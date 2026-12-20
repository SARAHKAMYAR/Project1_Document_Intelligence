"""Deterministic normalizers shared by gold parsing (Step 2) and prediction
post-processing (Step 7). Same code on both sides = fair comparison."""

from __future__ import annotations

import difflib
import re
import unicodedata

from .schema import Duration, Unit

# ----------------------------------------------------------------------- numbers
_WORD_NUM = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "eighteen": 18,
    "twenty": 20, "thirty": 30, "forty-five": 45, "sixty": 60, "ninety": 90,
}


def words_to_digits(s: str) -> str:
    """'three (3) years' -> '3 years'; 'twelve months' -> '12 months'."""
    s = re.sub(r"\b([a-z-]+)\s*\((\d+)\)", r"\2", s)        # word (n) -> n
    s = re.sub(r"(?<![\w(])\((\d+)\)", r"\1", s)               # (n) -> n
    s = re.sub(r"\b(\d+)\)", r"\1", s)                         # 'n)' typo -> n
    return re.sub(r"\b(" + "|".join(sorted(_WORD_NUM, key=len, reverse=True)) + r")\b",
                  lambda m: str(_WORD_NUM[m.group(1)]), s)


# ----------------------------------------------------------------------- durations
_UNIT = {"day": Unit.DAY, "days": Unit.DAY, "week": Unit.WEEK, "weeks": Unit.WEEK,
         "month": Unit.MONTH, "months": Unit.MONTH, "year": Unit.YEAR, "years": Unit.YEAR}


def parse_duration(s: str) -> Duration | None:
    """'60 days', '3 Months', '4 years, 6 months', '0.5 year'. None if not a duration."""
    s = words_to_digits(s.lower()).strip()
    parts = re.findall(r"(\d+(?:\.\d+)?)\s*(days?|weeks?|months?|years?)\b", s)
    leftover = re.sub(r"(\d+(?:\.\d+)?)\s*(days?|weeks?|months?|years?)\b|,|and|\s", "", s)
    if not parts or leftover:
        return None
    if len(parts) == 1:
        return Duration(amount=float(parts[0][0]), unit=_UNIT[parts[0][1]])
    units = {_UNIT[u] for _, u in parts}
    if units <= {Unit.YEAR, Unit.MONTH}:  # '4 years, 6 months' -> 54 months
        months = sum(float(n) * (12 if _UNIT[u] is Unit.YEAR else 1) for n, u in parts)
        return Duration(amount=months, unit=Unit.MONTH)
    return None


def canonical_duration(d: Duration) -> tuple[str, float]:
    """Only exact conversions: years->months, weeks->days. 30 days != 1 month."""
    if d.unit is Unit.YEAR:
        return ("month", d.amount * 12)
    if d.unit is Unit.WEEK:
        return ("day", d.amount * 7)
    return (d.unit.value, d.amount)


# ----------------------------------------------------------------------- names
_SUFFIXES = {
    "inc", "incorporated", "corp", "corporation", "co", "company", "llc", "l l c", "ltd",
    "limited", "plc", "lp", "llp", "sa", "s a", "ag", "gmbh", "nv", "bv", "ab", "as",
    "spa", "srl", "pte", "pty", "the",
}


def normalize_name(s: str) -> str:
    """Company/person name key: 'Acme, Inc.' == 'ACME INC' == 'The Acme Corporation'."""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    s = re.sub(r"\bd/b/a\b.*$", "", s)
    s = re.sub(r"[^\w\s]", " ", s)
    toks = [t for t in s.split() if t not in _SUFFIXES]
    return " ".join(toks)


def normalize_text(s: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", s)).strip().lower()


# ----------------------------------------------------------------------- jurisdictions
US_STATES = [
    "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado", "Connecticut",
    "Delaware", "Florida", "Georgia", "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa", "Kansas",
    "Kentucky", "Louisiana", "Maine", "Maryland", "Massachusetts", "Michigan", "Minnesota",
    "Mississippi", "Missouri", "Montana", "Nebraska", "Nevada", "New Hampshire", "New Jersey",
    "New Mexico", "New York", "North Carolina", "North Dakota", "Ohio", "Oklahoma", "Oregon",
    "Pennsylvania", "Rhode Island", "South Carolina", "South Dakota", "Tennessee", "Texas", "Utah",
    "Vermont", "Virginia", "Washington", "West Virginia", "Wisconsin", "Wyoming",
    "District of Columbia",
]
# subdivision -> country, for non-US subdivisions seen in contracts
SUBDIVISIONS = {
    "Ontario": "CA", "British Columbia": "CA", "Nova Scotia": "CA", "Quebec": "CA", "Alberta": "CA",
    "England": "GB", "Wales": "GB", "Scotland": "GB", "Northern Ireland": "GB",
    "Victoria": "AU", "New South Wales": "AU", "Beijing": "CN", "Shanghai": "CN",
}
COUNTRIES = {
    "united states": "US", "united states of america": "US", "usa": "US", "u s": "US",
    "canada": "CA", "united kingdom": "GB", "uk": "GB", "great britain": "GB",
    "china": "CN", "people s republic of china": "CN", "prc": "CN", "hong kong": "HK",
    "taiwan": "TW", "israel": "IL", "netherlands": "NL", "the netherlands": "NL", "japan": "JP",
    "germany": "DE", "federal republic of germany": "DE", "india": "IN", "switzerland": "CH",
    "spain": "ES", "singapore": "SG", "belgium": "BE", "papua new guinea": "PG",
    "colombia": "CO", "republic of kazakhstan": "KZ", "kazakhstan": "KZ", "italy": "IT",
    "australia": "AU", "republic of south africa": "ZA", "south africa": "ZA", "france": "FR",
    "ireland": "IE", "korea": "KR", "republic of korea": "KR", "mexico": "MX", "brazil": "BR",
    "sweden": "SE", "denmark": "DK", "norway": "NO", "finland": "FI", "luxembourg": "LU",
}
_ALL_SUBDIV = {s: "US" for s in US_STATES} | SUBDIVISIONS


def _key(s: str) -> str:
    return " ".join(re.sub(r"[^a-z ]", " ", s.lower()).split())


def parse_jurisdiction(s: str) -> tuple[str, str | None] | None:
    """One jurisdiction phrase -> (ISO country, subdivision or None). None if not a place.
    Accepts 'Nevada', 'State of New York', 'Province of Ontario, Canada', 'England',
    "People's Republic of China", typos like 'Massachussets' (fuzzy, cutoff 0.85)."""
    k = _key(s)
    k = re.sub(r"^(the )?(state|province|commonwealth|laws?) of ", "", k)
    k = re.sub(r"^the ", "", k)
    if not k:
        return None
    if k in COUNTRIES:
        return (COUNTRIES[k], None)
    by_key = {_key(n): n for n in _ALL_SUBDIV}
    if k in by_key:
        n = by_key[k]
        return (_ALL_SUBDIV[n], n)
    m = difflib.get_close_matches(k, list(by_key), n=1, cutoff=0.85)
    if m and len(k.split()) == len(m[0].split()):
        n = by_key[m[0]]
        return (_ALL_SUBDIV[n], n)
    return None
