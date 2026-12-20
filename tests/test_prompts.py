import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.llm import Gemini  # noqa: E402
from docintel.prompts import (FIELDS, STRATEGIES, Example, instructions, parse_answer,  # noqa: E402
                              response_schema)
from docintel.schema import Status  # noqa: E402


def _ans(**fields):
    base = {k: {"status": "not_found", "quotes": [], "value": None, "note": None} for k in FIELDS}
    base.update(fields)
    return base


def test_schema_has_every_field_and_descriptions_only_when_guided():
    for s in STRATEGIES:
        sch = response_schema(s)
        assert set(sch["properties"]) == set(FIELDS)
    assert "description" in json.dumps(response_schema("schema_guided"))
    assert "description" not in json.dumps(response_schema("zero_shot"))


def test_instructions_differ_by_strategy():
    ex = [Example("governing_law", "laws of the State of Ohio", {"status": "found"})]
    zs, fs, sg = (instructions(s, ex) for s in ("zero_shot", "few_shot", "schema_guided"))
    assert "Worked examples" in fs and "Worked examples" not in zs and "Worked examples" not in sg
    assert "General rules" in sg and "General rules" not in zs


def test_expiration_derivation_is_computed_from_anchor():
    p = parse_answer(_ans(
        agreement_date={"status": "found", "quotes": ["q"], "value": {"year": 2021, "month": 3, "day": 3}, "note": None},
        expiration_date={"status": "found", "quotes": ["q"], "note": None, "value": {
            "kind": "date", "date": None, "derivation": {"anchor": "effective_date", "offset": {"amount": 12, "unit": "month"}}}}))
    d = p["expiration_date"].value.date
    assert (d.year, d.month, d.day) == (2022, 3, 3)       # effective date missing -> falls back to agreement date


def test_invalid_values_are_dropped_and_reported():
    p = parse_answer(_ans(
        agreement_date={"status": "found", "quotes": ["q"], "value": {"year": 2021, "month": 13, "day": 1}, "note": None},
        governing_law={"status": "found", "quotes": ["q"], "value": [{"country": "Atlantis", "subdivision": None}], "note": None}))
    assert p["agreement_date"].value is None and p["agreement_date"].errors
    assert p["governing_law"].value is None and p["governing_law"].errors
    assert p["parties"].status is Status.NOT_FOUND and not p["parties"].errors


def test_missing_field_is_an_error():
    data = _ans()
    del data["parties"]
    assert parse_answer(data)["parties"].errors == ["missing field"]


def test_llm_cache_answers_without_network(tmp_path):
    g = Gemini(tmp_path / "c.jsonl")
    k = g._k("v1", "sys", "user", {"type": "object"})
    (tmp_path / "c.jsonl").write_text(json.dumps({"key": k, "text": "{}", "data": {}, "in_tok": 5, "out_tok": 1,
                                                  "seconds": 0.1, "finish": "STOP", "error": None}) + "\n")
    g = Gemini(tmp_path / "c.jsonl")
    r = g.generate("v1", "sys", "user", {"type": "object"})
    assert r.cached and r.data == {} and r.in_tok == 5
    assert g._client is None                                  # no client was created


def test_country_names_are_normalized():
    p = parse_answer(_ans(governing_law={"status": "found", "quotes": ["q"], "note": None, "value": [
        {"country": "United States", "subdivision": "Ohio"}, {"country": "U.S.A.", "subdivision": None}, {"country": "gb", "subdivision": "England"}]}))
    assert [j.country for j in p["governing_law"].value] == ["US", "US", "GB"]
