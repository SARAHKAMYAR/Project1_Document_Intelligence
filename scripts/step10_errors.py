"""Step 10 Part A: error analysis of the frozen default on the VALIDATION split (no new API calls).

1. Every span / value mistake gets a type (missed clause, false alarm, quote too long/short, extra quote,
   missed value, wrong value with its sub-type, ...).
2. Long documents: F1 by contract length and span recall by position of the gold text in the contract.
3. Verifier: every value it removed, right or wrong by gold.
4. A fixed random sample of wrong values -> data/interim/step10/review_sample.jsonl for manual review.
Test set untouched. Usage: python scripts/step10_errors.py
"""
from __future__ import annotations

import collections
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from rapidfuzz import fuzz  # noqa: E402

from docintel.categories import BY_KEY  # noqa: E402
from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.data.gold_values import gold_value  # noqa: E402
from docintel.evaluation.harness import Harness  # noqa: E402
from docintel.evaluation.report import PRESENT, SCORED_VALUES, from_field_results  # noqa: E402
from docintel.evaluation.spans import Counts, is_match, official_jaccard, question_counts  # noqa: E402
from docintel.evaluation.values import EQUAL, SET_TYPES, value_counts  # noqa: E402
from docintel.normalize import normalize_name  # noqa: E402
from docintel.prompts import CLAUSE_FIELDS, FIELDS, as_prediction  # noqa: E402
from docintel.schema import Status  # noqa: E402
from step9_eval import CONFIGS, splits  # noqa: E402

OUT = ROOT / "data/interim/step10"


def show(v):
    if v is None:
        return None
    if hasattr(v, "model_dump"):
        return v.model_dump(exclude_none=True, exclude={"evidence_ids"})
    if isinstance(v, (list, tuple)):
        return [show(x) for x in v]
    if hasattr(v, "__dataclass_fields__"):
        return {k: show(getattr(v, k)) for k in v.__dataclass_fields__}
    return v


# ---------------------------------------------------------------------------- span errors
def words(x: str) -> set[str]:
    for ch in ".,;:":
        x = x.replace(ch, "")
    return set(x.lower().replace("/", " ").split())


def span_errors(contract, parsed):
    """Yields (field, side, type). side: fn (a gold span not found) or fp (a wrong prediction)."""
    for k in FIELDS:
        gold = [s.text for s in contract.spans.get(k, [])]
        p = parsed[k]
        preds = [q for q in (p.quotes if p.status in PRESENT else []) if q]
        cat = BY_KEY[k].cuad_name
        if not gold:
            for _ in preds:
                yield k, "fp", "false_alarm (no gold clause)"
            continue
        if not preds:
            for _ in gold:
                yield k, "fn", f"missed_clause (model: {p.status.value})"
            continue
        for g in gold:
            if any(is_match(g, q, cat) for q in preds):
                continue
            j, q = max((official_jaccard(g, q), q) for q in preds)
            if j == 0:
                yield k, "fn", "missed_span (other text of the field found)"
            elif len(q) > len(g):
                yield k, "fn", "boundary: quote too long" + (" (contains all gold words)" if words(g) <= words(q) else "")
            else:
                yield k, "fn", "boundary: quote too short" + (" (all its words are in gold)" if words(q) <= words(g) else "")
        for q in preds:
            if any(is_match(g, q, cat) for g in gold):
                continue
            j = max(official_jaccard(g, q) for g in gold)
            yield k, "fp", "boundary (overlaps gold, Jaccard < 0.5)" if j > 0 else "extra_quote (no overlap with gold)"


# ---------------------------------------------------------------------------- value errors
def value_error_type(k, gold, pred, pre_pred):
    vt = BY_KEY[k].value_type
    eq = EQUAL[vt]
    pv = pred.value if pred.status is Status.FOUND else None
    removed = pv is None and pre_pred is not None and pre_pred.status is Status.FOUND
    if vt in SET_TYPES:
        items, golds = list(pv or []), (gold.values if gold.status == "value" else [])
        out = []
        for it in items:
            if not any(eq(it, g) for g in golds):
                near = any(fuzz.token_set_ratio(normalize_name(getattr(it, "name", str(it))),
                                                normalize_name(getattr(g, "name", str(g)))) >= 85 for g in golds)
                out.append(("fp", "extra item: name variant of a gold item" if near else "extra item: not in gold"))
        for g in golds:
            if not any(eq(it, g) for it in items):
                out.append(("fn", "missed item (verifier removed it)" if removed else
                            "missed item" if items else f"missed field (model: {pred.status.value})"))
        return out
    if gold.status == "absent":
        return [("fp", "value but gold says absent")]
    if pv is None:
        return [("fn", "missed: verifier removed a value" if removed else f"missed (model: {pred.status.value})")]
    g = gold.values[0]
    if vt.value == "date":
        diff = [c for c in ("year", "month", "day") if getattr(pv, c) != getattr(g, c)]
        sub = "wrong date: " + "+".join(diff)
    elif vt.value == "expiration":
        sub = "wrong expiration: kind" if pv.kind != g.kind else "wrong expiration: date"
    elif vt.value == "renewal":
        sub = "wrong renewal: kind" if pv.kind != g.kind else (
            "wrong renewal: successive flag" if pv.duration == g.duration else "wrong renewal: duration")
    elif vt.value == "duration":
        sub = "wrong duration: unit" if pv.unit != g.unit else "wrong duration: amount"
    else:
        sub = f"wrong {vt.value}"
    return [("fp", sub), ("fn", sub)]


def main():
    C = load_contracts()
    val, _ = splits(C)
    H = Harness(C)
    cfg = CONFIGS["default"]
    res = H.run(cfg, val)
    assert not any(d.errors for d in res.values()), "default must be complete (cached)"
    parsed = {t: from_field_results(res[t].fields) for t in val}
    pre = {t: res[t].pre_verify for t in val}
    rep = {"split": "validation", "contracts": len(val), "config": "default (frozen in Step 9)"}

    # 1. error types
    span_t = collections.Counter()
    span_tf = collections.defaultdict(collections.Counter)
    val_t = collections.Counter()
    val_tf = collections.defaultdict(collections.Counter)
    wrong_examples = []
    for t in val:
        for k, side, typ in span_errors(C[t], parsed[t]):
            span_t[(side, typ)] += 1
            span_tf[k][(side, typ)] += 1
        for k in SCORED_VALUES:
            gold = gold_value(C[t], k)
            fr = res[t].fields[k]
            c = value_counts(k, gold, fr)
            if c is None or (c.fp == 0 and c.fn == 0):
                continue
            for side, typ in value_error_type(k, gold, fr, pre[t][k]):
                val_t[(side, typ)] += 1
                val_tf[k][(side, typ)] += 1
            wrong_examples.append({
                "title": t, "field": k, "gold_raw": gold.raw, "gold": show(gold.values), "gold_status": gold.status,
                "pred_status": fr.status.value, "pred": show(fr.value),
                "pre_verify": show(pre[t][k].value) if pre[t][k].status is Status.FOUND else None,
                "evidence": [e.text for e in fr.evidence] or [e.text for e in pre[t][k].evidence],
                "types": [x[1] for x in value_error_type(k, gold, fr, pre[t][k])]})
    fmt = lambda cnt: {f"{s}: {ty}": n for (s, ty), n in cnt.most_common()}
    rep["span_errors"] = fmt(span_t)
    rep["span_errors_by_field"] = {k: fmt(v) for k, v in sorted(span_tf.items(), key=lambda kv: -sum(kv[1].values()))}
    rep["value_errors"] = fmt(val_t)
    rep["value_errors_by_field"] = {k: fmt(v) for k, v in sorted(val_tf.items(), key=lambda kv: -sum(kv[1].values()))}

    # 2. long documents: F1 by length quartile, recall by position of the gold span
    order = sorted(val, key=lambda t: len(C[t].text))
    q = len(order) // 4
    quart = {}
    for i in range(4):
        ts = order[i * q:(i + 1) * q] if i < 3 else order[3 * q:]
        sp, vl = Counts(), Counts()
        for t in ts:
            for k in FIELDS:
                p = parsed[t][k]
                sp += question_counts([s.text for s in C[t].spans.get(k, [])],
                                      p.quotes if p.status in PRESENT else [], BY_KEY[k].cuad_name)
            for k in SCORED_VALUES:
                c = value_counts(k, gold_value(C[t], k), as_prediction(parsed[t][k]))
                if c:
                    vl += c
        quart[f"Q{i + 1}"] = {"contracts": len(ts), "chars_min": len(C[ts[0]].text), "chars_max": len(C[ts[-1]].text),
                              "input_tokens_mean": round(sum(res[t].in_tok for t in ts) / len(ts)),
                              "span_f1": round(sp.f1, 4), "span_recall": round(sp.recall, 4),
                              "value_f1": round(vl.f1, 4)}
    rep["by_length_quartile"] = quart
    pos = collections.defaultdict(lambda: [0, 0])
    for t in val:
        n = len(C[t].text)
        for k in FIELDS:
            p = parsed[t][k]
            preds = p.quotes if p.status in PRESENT else []
            for s in C[t].spans.get(k, []):
                where = "start (first 10 %)" if s.start < 0.1 * n else "end (last 10 %)" if s.start > 0.9 * n else "middle"
                pos[where][1] += 1
                pos[where][0] += any(is_match(s.text, x, BY_KEY[k].cuad_name) for x in preds)
    rep["span_recall_by_position"] = {w: {"gold_spans": n, "found": f, "recall": round(f / n, 4)} for w, (f, n) in pos.items()}
    clause_pos = collections.defaultdict(lambda: [0, 0])        # clause fields only (not preamble fields)
    for t in val:
        n = len(C[t].text)
        for k in CLAUSE_FIELDS:
            p = parsed[t][k]
            preds = p.quotes if p.status in PRESENT else []
            for s in C[t].spans.get(k, []):
                third = min(2, int(3 * s.start / n))
                w = ("first", "middle", "last")[third] + " third"
                clause_pos[w][1] += 1
                clause_pos[w][0] += any(is_match(s.text, x, BY_KEY[k].cuad_name) for x in preds)
    rep["clause_recall_by_third"] = {w: {"gold_spans": n, "found": f, "recall": round(f / n, 4)}
                                     for w, (f, n) in sorted(clause_pos.items())}

    # 3. verifier removals
    removed = []
    for t in val:
        for k in SCORED_VALUES:
            a, b = pre[t][k], res[t].fields[k]
            if a.status is Status.FOUND and b.status is not Status.FOUND:
                gold = gold_value(C[t], k)
                c = value_counts(k, gold, a)
                right = None if c is None else (c.tp > 0 and c.fp == 0)
                why = [i.message for i in res[t].issues if i.field == k and i.layer == "facts"]
                removed.append({"title": t, "field": k, "value": show(a.value), "gold_raw": gold.raw,
                                "right_by_gold": right, "reason": why[:2], "evidence": [e.text for e in a.evidence]})
    rep["verifier_removed"] = {"total": len(removed), "right_by_gold": sum(r["right_by_gold"] is True for r in removed),
                               "wrong_by_gold": sum(r["right_by_gold"] is False for r in removed),
                               "no_gold": sum(r["right_by_gold"] is None for r in removed)}

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "verifier_removed.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in removed))
    (OUT / "wrong_values.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in wrong_examples))
    sample = random.Random(10).sample(wrong_examples, min(25, len(wrong_examples)))
    (OUT / "review_sample.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in sample))
    rep["wrong_value_cases"] = len(wrong_examples)
    rv = ROOT / "data/manual/step10_value_review.json"
    if rv.exists():
        lab = json.loads(rv.read_text())
        keys = {(r["title"], r["field"]) for r in sample}
        assert {(x["title"], x["field"]) for x in lab["labels"]} == keys, "review labels do not match the sample"
        rep["manual_review"] = {"reviewer": lab["reviewer"], "cases": len(lab["labels"]),
                                "labels": dict(collections.Counter(x["label"] for x in lab["labels"]).most_common())}
    (ROOT / "reports/step10_errors.json").write_text(json.dumps(rep, indent=1, ensure_ascii=False))
    print(json.dumps({k: v for k, v in rep.items() if "by_field" not in k}, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
