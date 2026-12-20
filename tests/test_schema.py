import copy
import json
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.categories import BY_CUAD_NAME, CATEGORIES, EvalLevel, ExtractionMode, ValueType  # noqa: E402
from docintel.schema import (  # noqa: E402
    ContractExtraction, Duration, FlagCode, PartialDate, Unit, apply_offset, cross_field_flags,
)
from docintel.synthetic import SYNTHETIC_TEXT, _ev, build_synthetic_extraction  # noqa: E402
import datetime as dt  # noqa: E402

README = ROOT / "data/raw/CUAD_v1_README.txt"


def valid() -> dict:
    return copy.deepcopy(build_synthetic_extraction())


def check(doc: dict) -> ContractExtraction:
    return ContractExtraction.model_validate(doc)


# ------------------------------------------------------------------ registry ↔ CUAD
def test_registry_has_41_unique_categories():
    assert len(CATEGORIES) == 41
    assert len({c.key for c in CATEGORIES}) == 41
    assert len({c.cuad_name for c in CATEGORIES}) == 41


def test_value_categories_match_cuad_answer_formats():
    value_cats = {c.cuad_name for c in CATEGORIES if c.mode is ExtractionMode.CLAUSE_AND_VALUE}
    yes_no = {c.cuad_name for c in CATEGORIES if c.cuad_answer_format == "Yes/No"}
    assert value_cats.isdisjoint(yes_no)
    assert value_cats | yes_no == {c.cuad_name for c in CATEGORIES}
    assert all(c.value_type is ValueType.BOOLEAN for c in CATEGORIES if c.cuad_name in yes_no)
    assert all(EvalLevel.VALUE in c.eval_levels for c in CATEGORIES
               if c.cuad_name in value_cats and c.has_cuad_value_gold)
    # CUAD csv stores only Yes/No for Warranty Duration -> no value-level gold
    assert {c.key for c in CATEGORIES if c.mode is ExtractionMode.CLAUSE_AND_VALUE
            and not c.has_cuad_value_gold} == {"warranty_duration"}


@pytest.mark.skipif(not README.exists(), reason="CUAD README not available")
def test_category_names_appear_verbatim_in_cuad_readme():
    text = README.read_text()
    for name in BY_CUAD_NAME:
        assert f"Category:\t{name}" in text.replace("Category: \t", "Category:\t"), name


# ------------------------------------------------------------------ happy path
def test_synthetic_example_is_valid_and_evidence_is_verbatim():
    x = check(valid())
    for c in CATEGORIES:
        for e in getattr(x.fields, c.key).evidence:
            assert SYNTHETIC_TEXT[e.char_start:e.char_end] == e.text
    assert cross_field_flags(x) == []


def test_every_field_is_required():
    doc = valid()
    del doc["fields"]["audit_rights"]
    with pytest.raises(ValidationError):
        check(doc)


def test_unknown_fields_rejected():
    doc = valid()
    doc["fields"]["force_majeure"] = {"status": "not_found", "value": False}
    with pytest.raises(ValidationError):
        check(doc)


# ------------------------------------------------------------------ status rules
@pytest.mark.parametrize("field,patch", [
    ("exclusivity", {"evidence": []}),                                   # found w/o evidence
    ("exclusivity", {"value": False}),                                   # found but false
    ("audit_rights", {"value": None}),                                   # boolean not_found must be false
    ("governing_law", {"status": "not_found"}),                          # not_found with value+evidence
    ("governing_law", {"status": "ambiguous", "value": None}),           # ambiguous w/o note
    ("audit_rights", {"status": "conflicting", "value": None}),          # boolean can't conflict
    ("governing_law", {"status": "not_processed"}),                      # not_processed with value
])
def test_status_value_inconsistencies_are_rejected(field, patch):
    doc = valid()
    doc["fields"][field].update(patch)
    with pytest.raises(ValidationError):
        check(doc)


def test_not_processed_is_distinct_from_not_found():
    doc = valid()
    doc["fields"]["audit_rights"] = {"status": "not_processed", "value": None}
    x = check(doc)
    assert x.fields.audit_rights.value is None
    assert [f.code for f in cross_field_flags(x)] == [FlagCode.NOT_PROCESSED]


def test_conflicting_values_keep_all_candidates():
    doc = valid()
    doc["fields"]["effective_date"] = {
        "status": "conflicting", "value": None,
        "candidates": [
            {"value": {"year": 2014, "month": 2, "day": 10}, "evidence": [_ev("e1", "February 10, 2014")]},
            {"value": {"year": 2014, "month": 1, "day": None}, "evidence": [_ev("e1", "January __, 2014")]},
        ],
    }
    x = check(doc)
    assert len(x.fields.effective_date.candidates) == 2
    assert FlagCode.CONFLICTING_VALUES in [f.code for f in cross_field_flags(x)]


def test_conflicting_requires_distinct_values():
    doc = valid()
    c = {"value": {"year": 2014, "month": 2, "day": 10}, "evidence": [_ev("e1", "February 10, 2014")]}
    doc["fields"]["effective_date"] = {"status": "conflicting", "value": None, "candidates": [c, copy.deepcopy(c)]}
    with pytest.raises(ValidationError):
        check(doc)


def test_ambiguous_keeps_evidence_and_reason():
    doc = valid()
    doc["fields"]["expiration_date"] = {
        "status": "ambiguous", "value": None, "note": "term ends on project completion; no date",
        "evidence": [_ev("e1", "shall continue until five (5) years following the Effective Date")],
    }
    assert check(doc).fields.expiration_date.note


# ------------------------------------------------------------------ evidence / traceability
def test_evidence_offsets_must_match_quote_length():
    doc = valid()
    doc["fields"]["exclusivity"]["evidence"][0]["char_end"] += 3
    with pytest.raises(ValidationError):
        check(doc)


def test_list_items_must_reference_existing_evidence():
    doc = valid()
    doc["fields"]["parties"]["value"][0]["evidence_ids"] = ["e9"]
    with pytest.raises(ValidationError):
        check(doc)


# ------------------------------------------------------------------ value types
def test_redacted_date_is_partial():
    # CUAD: "January __ 2020" -> "1/[]/2020"
    d = PartialDate(year=2014, month=1, day=None)
    assert not d.is_complete and d.to_date() is None


@pytest.mark.parametrize("bad", [{"year": 2014, "month": 2, "day": 30}, {}, {"month": 13}])
def test_invalid_dates_rejected(bad):
    with pytest.raises(ValidationError):
        PartialDate(**bad)


def test_jurisdiction_country_must_be_iso_alpha2():
    doc = valid()
    doc["fields"]["governing_law"]["value"][0]["country"] = "USA"
    with pytest.raises(ValidationError):
        check(doc)


def test_perpetual_expiration_cannot_carry_a_date():
    doc = valid()
    doc["fields"]["expiration_date"]["value"]["kind"] = "perpetual"
    with pytest.raises(ValidationError):
        check(doc)


# ------------------------------------------------------------------ cross-field flags
def test_derivation_mismatch_is_flagged():
    doc = valid()
    doc["fields"]["expiration_date"]["value"]["date"]["year"] = 2020
    codes = [f.code for f in cross_field_flags(check(doc))]
    assert FlagCode.DERIVATION_MISMATCH in codes


def test_expiration_before_effective_is_flagged():
    doc = valid()
    v = doc["fields"]["expiration_date"]["value"]
    v["date"]["year"], v["derivation"] = 2013, None
    assert FlagCode.EXPIRATION_BEFORE_EFFECTIVE in [f.code for f in cross_field_flags(check(doc))]


def test_renewal_notice_without_renewal_is_flagged():
    doc = valid()
    doc["fields"]["renewal_term"] = {"status": "not_found", "value": None}
    assert FlagCode.RENEWAL_NOTICE_WITHOUT_RENEWAL in [f.code for f in cross_field_flags(check(doc))]


def test_license_subtype_without_grant_is_flagged():
    doc = valid()
    doc["fields"]["non_transferable_license"] = {
        "status": "found", "value": True, "evidence": [_ev("e1", "WARRANTY")]}
    assert FlagCode.LICENSE_SUBTYPE_WITHOUT_GRANT in [f.code for f in cross_field_flags(check(doc))]


@pytest.mark.parametrize("anchor,offset,expected", [
    (dt.date(2014, 2, 10), Duration(amount=5, unit=Unit.YEAR), dt.date(2019, 2, 10)),
    (dt.date(2016, 2, 29), Duration(amount=1, unit=Unit.YEAR), dt.date(2017, 2, 28)),
    (dt.date(2014, 1, 31), Duration(amount=1, unit=Unit.MONTH), dt.date(2014, 2, 28)),
    (dt.date(2014, 1, 1), Duration(amount=60, unit=Unit.DAY), dt.date(2014, 3, 2)),
    (dt.date(2014, 1, 1), Duration(amount=1.5, unit=Unit.YEAR), None),
])
def test_apply_offset(anchor, offset, expected):
    assert apply_offset(anchor, offset) == expected


# ------------------------------------------------------------------ exported artifacts
def test_exported_json_schema_is_in_sync():
    exported = json.loads((ROOT / "schema/contract_extraction.schema.json").read_text())
    current = ContractExtraction.model_json_schema()
    assert exported["$defs"] == current["$defs"], "run scripts/export_schema.py"
    assert set(exported["$defs"]["Fields"]["required"]) == {c.key for c in CATEGORIES}
