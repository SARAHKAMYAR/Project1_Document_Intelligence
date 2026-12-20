import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.data.gold_values import Gold, GoldParty  # noqa: E402
from docintel.evaluation.spans import Counts, official_jaccard, question_counts, span_scores  # noqa: E402
from docintel.evaluation.values import value_counts  # noqa: E402
from docintel.schema import (  # noqa: E402
    Duration, Expiration, FieldResult, JurisdictionItem, PartialDate, Party, Renewal, Unit,
)

EV = [{"id": "e1", "text": "x", "char_start": 0, "char_end": 1}]


# ------------------------------------------------------------------ span scorer (official port)
def test_jaccard_follows_official_quirks():
    assert official_jaccard("Laws of Nevada.", "laws of nevada") == 1.0      # case + '.' removed
    assert official_jaccard("a/b", "a b") == 1.0                             # '/' is a space
    assert official_jaccard("a\nb", "a b") == 0.0                            # newline is NOT a space
    assert official_jaccard("a  b", "a b") == pytest.approx(2 / 3)          # double space -> '' token


def test_question_counts_not_one_to_one():
    c = question_counts(["the price shall not increase"], ["the price shall not increase", "the price shall not increase."], "Price Restrictions")
    assert (c.tp, c.fp, c.fn) == (1, 0, 0)       # 2 preds hit 1 gold: 1 TP, no FP
    c = question_counts([], ["anything", ""], "Audit Rights")
    assert (c.tp, c.fp, c.fn) == (0, 1, 0)       # empty string ignored, other pred is FP


def test_parties_substring_rule_only_for_parties():
    gold, pred = "Acme Inc.", "This Agreement is made between Acme Inc. and a very long list of other words here"
    assert question_counts([gold], [pred], "Parties").tp == 1
    assert question_counts([gold], [pred], "Audit Rights").tp == 0


def test_span_scores_requires_every_question():
    with pytest.raises(KeyError):
        span_scores({"t__Parties": ["x"]}, {})


def test_counts_f1():
    c = Counts(tp=3, fp=1, fn=1)
    assert c.precision == 0.75 and c.recall == 0.75 and c.f1 == 0.75
    assert Counts().f1 is None


# ------------------------------------------------------------------ why values need their own scorer
def test_span_match_does_not_mean_value_is_right():
    assert official_jaccard("the laws of the State of Nevada", "the laws of the State of Delaware") >= 0.5
    gold = Gold("value", values=[("US", "Nevada")])
    pred = FieldResult[list[JurisdictionItem]](
        status="found", evidence=EV, value=[JurisdictionItem(country="US", subdivision="Delaware", evidence_ids=["e1"])])
    c = value_counts("governing_law", gold, pred)
    assert (c.tp, c.fp, c.fn) == (0, 1, 1)


# ------------------------------------------------------------------ value scorer rules
def _found(tp, v):
    return FieldResult[tp](status="found", value=v, evidence=EV)


@pytest.mark.parametrize("pred,gold,ok", [
    (Duration(amount=12, unit=Unit.MONTH), Duration(amount=1, unit=Unit.YEAR), True),
    (Duration(amount=2, unit=Unit.WEEK), Duration(amount=14, unit=Unit.DAY), True),
    (Duration(amount=30, unit=Unit.DAY), Duration(amount=1, unit=Unit.MONTH), False),
])
def test_duration_exact_conversions_only(pred, gold, ok):
    c = value_counts("notice_to_terminate_renewal", Gold("value", values=[gold]), _found(Duration, pred))
    assert (c.tp == 1) is ok


def test_any_gold_alternative_is_accepted():
    gold = Gold("value", values=[Duration(amount=180, unit=Unit.DAY), Duration(amount=6, unit=Unit.MONTH)])
    assert value_counts("notice_to_terminate_renewal", gold, _found(Duration, Duration(amount=6, unit=Unit.MONTH))).tp == 1


def test_redacted_date_part_must_stay_null():
    gold = Gold("value", values=[PartialDate(year=2014, month=1)])
    assert value_counts("agreement_date", gold, _found(PartialDate, PartialDate(year=2014, month=1))).tp == 1
    c = value_counts("agreement_date", gold, _found(PartialDate, PartialDate(year=2014, month=1, day=5)))
    assert (c.fp, c.fn) == (1, 1)


def test_missing_and_extra_predictions():
    gold = Gold("value", values=[Expiration(kind="perpetual")])
    assert value_counts("expiration_date", gold, FieldResult[Expiration](status="not_found")).fn == 1
    assert value_counts("expiration_date", gold, FieldResult[Expiration](status="ambiguous", evidence=EV, note="n")).fn == 1
    assert value_counts("expiration_date", Gold("absent"), _found(Expiration, Expiration(kind="perpetual"))).fp == 1


def test_renewal_ignores_successive_flag():
    gold = Gold("value", values=[Renewal(kind="duration", duration=Duration(amount=1, unit=Unit.YEAR), successive=True)])
    pred = Renewal(kind="duration", duration=Duration(amount=12, unit=Unit.MONTH), successive=False)
    assert value_counts("renewal_term", gold, _found(Renewal, pred)).tp == 1


def test_excluded_gold_is_not_scored():
    for st in ("redacted", "unresolved", "unparseable", "inconsistent"):
        assert value_counts("effective_date", Gold(st), None) is None


def test_parties_set_matching_with_name_normalization():
    gold = Gold("value", values=[GoldParty("Acme, Inc.", ("Acme",)), GoldParty("The Bolt Corporation", ())])
    pred = _found(list[Party], [Party(name="ACME INC", evidence_ids=["e1"]), Party(name="Zeta LLC", evidence_ids=["e1"])])
    c = value_counts("parties", gold, pred)
    assert (c.tp, c.fp, c.fn) == (1, 1, 1)


def test_country_only_gold_accepts_any_subdivision():
    gold = Gold("value", values=[("US", None)])
    pred = _found(list[JurisdictionItem], [JurisdictionItem(country="US", subdivision="Texas", evidence_ids=["e1"])])
    assert value_counts("governing_law", gold, pred).tp == 1


# ------------------------------------------------------------------ agreement with official evaluate.py
OFFICIAL = ROOT / "data/raw/cuad_split/evaluate.py"


@pytest.mark.skipif(not OFFICIAL.exists(), reason="official CUAD split/evaluator not downloaded")
def test_span_scorer_identical_to_official_evaluate_py():
    sys.path.insert(0, str(ROOT / "scripts"))
    import verify_span_eval
    assert verify_span_eval.main() == 0
