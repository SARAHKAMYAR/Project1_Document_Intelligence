import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.data.gold_values import _parse_jurisdictions, _parse_parties, _parse_renewal, parse_date  # noqa: E402
from docintel.data.cuad import name_key  # noqa: E402
from docintel.normalize import parse_duration  # noqa: E402
from docintel.schema import Unit  # noqa: E402

RAW = ROOT / "data/raw/cuad_v1/CUAD_v1/CUAD_v1.json"
needs_raw = pytest.mark.skipif(not RAW.exists(), reason="CUAD raw data not available")


# ------------------------------------------------------------------ parsers (no data needed)
@pytest.mark.parametrize("s,exp", [
    ("5/8/2014", (2014, 5, 8)), ("4/1/18", (2018, 4, 1)), ("2/3/99", (1999, 2, 3)),
    ("1/[]/2020", (2020, 1, None)), ("[]/[]/20[]", (None, None, None)), ("31/01/2025", (2025, 1, 31)),
])
def test_parse_date(s, exp):
    d = parse_date(s, [])
    if exp == (None, None, None):
        assert d is None
    else:
        assert (d.year, d.month, d.day) == exp


@pytest.mark.parametrize("s,amount,unit,successive", [
    ("successive 1 year", 1, Unit.YEAR, True), ("succesive 1 year", 1, Unit.YEAR, True),
    ("three (3) years", 3, Unit.YEAR, False), ("4 years, 6 months", 54, Unit.MONTH, False),
    ("2 5 years", 5, Unit.YEAR, True), ("12 Months", 12, Unit.MONTH, False),
])
def test_parse_renewal(s, amount, unit, successive):
    (r,) = _parse_renewal(s, [])
    assert (r.duration.amount, r.duration.unit, r.successive) == (amount, unit, successive)


def test_parse_renewal_rejects_dates():
    assert _parse_renewal("7/22/2019; 7/22/2022", []) is None


@pytest.mark.parametrize("s,n,unit", [("60) days", 60, Unit.DAY), ("(6) months", 6, Unit.MONTH), ("6 weeks", 6, Unit.WEEK)])
def test_parse_duration(s, n, unit):
    d = parse_duration(s)
    assert (d.amount, d.unit) == (n, unit)


@pytest.mark.parametrize("s,exp", [
    ("Nevada", [("US", "Nevada")]), ("Ontario, Canada", [("CA", "Ontario")]),
    ("Province of Ontario, Canada", [("CA", "Ontario")]), ("People's Republic of China", [("CN", None)]),
    ("England and Wales, UK", [("GB", "England"), ("GB", "Wales")]),
    ("Virginia, Texas", [("US", "Virginia"), ("US", "Texas")]), ("New York; Massachussets", [("US", "New York"), ("US", "Massachusetts")]),
    ("Texas; Singapore; Belgium", [("US", "Texas"), ("SG", None), ("BE", None)]),
])
def test_parse_jurisdictions(s, exp):
    assert _parse_jurisdictions(s, []) == exp


def test_parse_jurisdictions_drops_non_places():
    notes = []
    assert _parse_jurisdictions("California; the state in which the breach occurs", notes) == [("US", "California")]
    assert notes and notes[0].startswith("not_a_jurisdiction")


def test_parse_parties():
    ps = _parse_parties('OntoChem GmbH ("OntoChem")( individually as a “Party”); Stryker Inc. ("Stryker"); '
                        'OntoChem and Stryker (collectively the "Parties")', [])
    assert [p.name for p in ps] == ["OntoChem GmbH", "Stryker Inc."]
    ps = _parse_parties('Nationwide LLC ("N"); American United Life Insurance Company and OneAmerica Securities, Inc. '
                        '(collectively referred to as "Servicing Agent")', [])
    assert [p.name for p in ps] == ["Nationwide LLC", "American United Life Insurance Company", "OneAmerica Securities, Inc."]


def test_name_key_joins_cuad_file_name_variants():
    assert name_key("MACY'S,INC_05_11_2020-EX-99.4-JOINT FILING AGREEMENT.PDF'") == name_key("MACY_S,INC_05_11_2020-EX-99.4-JOINT FILING AGREEMENT.txt")
    assert name_key("SightLife Surgical, Inc. - STRATEGIC SALES & MARKETING AGREEMENT") == name_key("SightLife Surgical, Inc. - STRATEGIC SALES _ MARKETING AGREEMENT")


# ------------------------------------------------------------------ real data
@needs_raw
def test_loader_reads_all_contracts_with_exact_offsets():
    from docintel.data.cuad import load_contracts
    C = load_contracts()
    assert len(C) == 510
    assert sum(len(v) for c in C.values() for v in c.spans.values()) == 13823
    assert all(c.text[s.start:s.end] == s.text for c in C.values() for v in c.spans.values() for s in v)


SPLIT = ROOT / "data/splits/dev_val_test.json"


@pytest.mark.skipif(not SPLIT.exists(), reason="run scripts/prepare_data.py")
def test_split_is_disjoint_and_keeps_official_test():
    s = json.loads(SPLIT.read_text())
    official = json.loads((ROOT / "data/splits/official_split.json").read_text())
    dev, val, test = set(s["dev"]), set(s["validation"]), set(s["test"])
    assert (len(dev), len(val), len(test)) == (306, 102, 102)
    assert not (dev & val or dev & test or val & test)
    assert test == set(official["test"]) and dev | val == set(official["train"])
    where = {t: k for k in ("dev", "validation", "test") for t in s[k]}
    for _, a, b in s["near_duplicate_pairs"]:  # near-duplicates never split, except the known test leak
        if where[a] != where[b]:
            assert a in s["exclude_from_examples"] or b in s["exclude_from_examples"]
    assert all(t in dev for t in s["exclude_from_examples"])


@needs_raw
@pytest.mark.skipif(not SPLIT.exists(), reason="run scripts/prepare_data.py")
def test_split_is_reproducible():
    from docintel.data.cuad import load_contracts
    from docintel.data.splits import load_official, make_dev_val
    tr, te = load_official()
    again = make_dev_val(load_contracts(), tr, te)
    saved = json.loads(SPLIT.read_text())
    assert again["dev"] == saved["dev"] and again["validation"] == saved["validation"]


def test_party_name_keeps_brackets_inside_the_name():
    from docintel.data.gold_values import _party_name
    assert _party_name('SYSTEMS APPLICATIONS PRODUCTS (AFRICA) (PTY) LIMITED ("SAP AFRICA")') == \
        "SYSTEMS APPLICATIONS PRODUCTS (AFRICA) (PTY) LIMITED"
    assert _party_name('Fonterra (USA) Inc., ("Supplier" or "Fonterra")') == "Fonterra (USA) Inc."
    assert _party_name('Acme Inc. (the "Company")') == "Acme Inc."
    assert _party_name("Telia AB (publ)") == "Telia AB"                   # trailing bracket is not part of it
    assert _party_name('(DGT Corp. ("DGT")') == "DGT Corp."
    assert _party_name('(each "Party", collectively "Parties")') == ""     # role phrase, not a party
    assert _party_name('(Theravance and GSK, a "Party")') == ""
