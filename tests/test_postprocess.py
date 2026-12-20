import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.postprocess import Locator, Located, country_code, dedupe, merge, normalize_value, process  # noqa: E402
from docintel.preprocess import clean  # noqa: E402
from docintel.prompts import FIELDS, Parsed  # noqa: E402
from docintel.schema import PartialDate, Status  # noqa: E402

DOC = ("MASTER SERVICES AGREEMENT\n\nThis Agreement is made on March 3, 2010 between Acme Corp. (“Acme”) "
       "and Beta LLC.\n\nThis Agreement shall be governed by the laws of the State of New York.\n\n"
       "Neither party may assign this Agreement without the prior written consent of the other party, "
       "except to an affiliate.\n")


def _loc():
    return Locator(DOC, clean(DOC))


def _empty():
    return {k: Parsed(Status.NOT_FOUND, [], None) for k in FIELDS}


def test_locate_exact_normalized_fuzzy_and_missing():
    L = _loc()
    e = L.locate("governed by the laws of the State of New York")
    assert e.method == "exact" and DOC[e.start:e.end] == "governed by the laws of the State of New York"
    n = L.locate('Acme Corp. ("Acme")')                    # straight quotes vs curly in text
    assert n.method == "normalized" and DOC[n.start:n.end] == "Acme Corp. (“Acme”)"
    f = L.locate("Neither party may assign this Agreement without prior written consent of the other party")
    assert f.method == "fuzzy" and "assign this Agreement" in DOC[f.start:f.end]
    assert L.locate("The Licensee shall pay royalties quarterly to the Licensor.") is None


def test_evidence_text_matches_offsets():
    L = _loc()
    ev = L.evidence(L.locate("Beta LLC"), "e1")
    assert DOC[ev.char_start:ev.char_end] == ev.text == "Beta LLC"


def test_dedupe_removes_duplicates_and_contained_spans():
    a, b, c = Located(10, 50, "exact", 100), Located(10, 50, "exact", 100), Located(20, 40, "exact", 100)
    d = Located(60, 80, "exact", 100)
    assert [(x.start, x.end) for x in dedupe([a, b, c, d])] == [(10, 50), (60, 80)]


def test_normalization_keeps_meaning():
    from types import SimpleNamespace
    assert country_code("United States") == "US" and country_code("u.s.a.") == "US"
    j = normalize_value("governing_law", [SimpleNamespace(country="United States", subdivision="State of New York")])
    assert (j[0].country, j[0].subdivision) == ("US", "New York")
    from types import SimpleNamespace as N
    p = normalize_value("parties", [N(name="Adaptimmune LLC", defined_term=None),
                                    N(name="Adaptimmune Limited", defined_term=None),
                                    N(name="ADAPTIMMUNE LLC", defined_term=None)])
    assert [x.name for x in p] == ["Adaptimmune LLC", "Adaptimmune Limited"]   # different entities kept


def test_merge_compatible_dates_and_conflicts():
    L = _loc()
    p1, p2 = _empty(), _empty()
    q = "made on March 3, 2010"
    p1["agreement_date"] = Parsed(Status.FOUND, [q], PartialDate(year=2010, month=3, day=None))
    p2["agreement_date"] = Parsed(Status.FOUND, [q], PartialDate(year=2010, month=3, day=3))
    m = merge([p1, p2], L)["agreement_date"]
    assert m.status is Status.FOUND and m.value.day == 3 and m.duplicates_removed == 1
    p2["agreement_date"] = Parsed(Status.FOUND, ["Acme Corp."], PartialDate(year=2011, month=1, day=1))
    fr, _ = process([p1, p2], L)
    assert fr["agreement_date"].status is Status.CONFLICTING and len(fr["agreement_date"].candidates) == 2
    fr, merged = process([p1, p2], L, policy="prefer_first")
    assert fr["agreement_date"].status is Status.FOUND and fr["agreement_date"].value.year == 2010
    assert "kept the first" in merged["agreement_date"].note


def test_unlocated_quotes_never_become_evidence():
    L = _loc()
    p = _empty()
    p["audit_rights"] = Parsed(Status.FOUND, ["The Licensor may audit the books at any time."], None)
    fr, merged = process([p], L)
    assert fr["audit_rights"].status is Status.NOT_PROCESSED and merged["audit_rights"].unlocated_quotes == 1


def test_list_fields_union_across_parts():
    from types import SimpleNamespace as N
    L = _loc()
    p1, p2 = _empty(), _empty()
    p1["parties"] = Parsed(Status.FOUND, ["Acme Corp."], [N(name="Acme Corp.", defined_term="Acme")])
    p2["parties"] = Parsed(Status.FOUND, ["Beta LLC"], [N(name="Beta LLC", defined_term=None),
                                                       N(name="Acme Corp.", defined_term=None)])
    fr, _ = process([p1, p2], L)
    assert [p.name for p in fr["parties"].value] == ["Acme Corp.", "Beta LLC"]
    assert all(set(p.evidence_ids) <= {e.id for e in fr["parties"].evidence} for p in fr["parties"].value)


def test_ellipsis_quote_split_and_fuzzy_whole_words():
    L = _loc()
    ls = L.locate_all("This Agreement shall be governed by the laws [...] Neither party may assign this Agreement")
    assert len(ls) == 2 and all(DOC[l.start:l.end] in DOC for l in ls)
    f = L.locate("is Agreement shall be governed by the law of the State of New York")
    assert DOC[f.start:f.start + 4] == "This"
