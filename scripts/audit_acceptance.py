"""Audit (2026-12): does the review status separate good outputs from bad ones?

Runs the real pipeline on the 102 VALIDATION contracts from cached answers (0 model calls; test split never
used) and compares the review status with the CUAD gold values.

Definitions (value fields only; clause spans are left out because 77 % of span "errors" are boundary
disagreements, docs/10 §3):
  wrong value      a value the pipeline output that gold does not support (value false positive)
  bad document     a contract with at least one wrong value
  false acceptance a bad document marked "accepted"           FAR = accepted bad / all bad
  false rejection  a clean document marked "needs_review"      FRR = review clean / all clean

  python scripts/audit_acceptance.py [--out reports/audit_acceptance.json] [--label before]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.evaluation.harness import CACHE  # noqa: E402
from docintel.evaluation.report import from_field_results, score_doc  # noqa: E402
from docintel.evaluation.spans import Counts  # noqa: E402
from docintel.pipeline import Pipeline, PipelineConfig  # noqa: E402
from docintel.prompts import FIELDS  # noqa: E402
from regression import CacheOnly  # noqa: E402


def measure() -> dict:
    C = load_contracts()
    val = json.loads((ROOT / "data/splits/dev_val_test.json").read_text())["validation"]
    pipe = Pipeline(PipelineConfig(cache=CACHE))
    pipe.llm = CacheOnly(pipe.llm)
    groups = {s: {"docs": 0, "bad": 0, "value": Counts(), "span": Counts()} for s in ("accepted", "needs_review")}
    flagged_fields = flagged_wrong = 0
    wrong_unflagged, wrong_total = 0, 0
    codes = Counter()
    wrong_by_field = {s: Counter() for s in groups}
    for t in val:
        x = pipe.extract_text(C[t].text, filename="contract.txt").extraction
        ds, _, vf = score_doc(C[t], from_field_results({k: getattr(x.fields, k) for k in FIELDS}))
        g = groups[x.review.status]
        g["docs"] += 1
        g["value"] += ds.value
        g["span"] += ds.span
        g["bad"] += ds.value.fp > 0
        flagged = {f.field for f in x.review.flags}
        codes.update(f.code.value for f in x.review.flags)
        for k, c in vf.items():
            wrong_total += c.fp
            wrong_by_field[x.review.status][k] += c.fp
            if k in flagged:
                flagged_fields += 1
                flagged_wrong += (c.fp + c.fn) > 0
            else:
                wrong_unflagged += c.fp
    a, r = groups["accepted"], groups["needs_review"]
    bad, clean = a["bad"] + r["bad"], (a["docs"] - a["bad"]) + (r["docs"] - r["bad"])
    rnd = lambda v: round(v, 3)  # noqa: E731
    return {
        "split": "validation", "docs": len(val), "cache_misses": pipe.llm.misses,
        "review_rate": rnd(r["docs"] / len(val)),
        "groups": {s: {"docs": g["docs"], "bad_docs": g["bad"], "value_precision": rnd(g["value"].precision),
                       "value_f1": rnd(g["value"].f1), "span_f1": rnd(g["span"].f1),
                       "wrong_values": g["value"].fp} for s, g in groups.items()},
        "bad_docs": bad, "clean_docs": clean,
        "false_acceptance_rate": rnd(a["bad"] / bad) if bad else None,
        "false_rejection_rate": rnd((r["docs"] - r["bad"]) / clean) if clean else None,
        "accepted_output_value_precision": rnd(a["value"].precision),
        "wrong_values_total": wrong_total, "wrong_values_without_flag_on_field": wrong_unflagged,
        "flagged_value_fields": flagged_fields, "flagged_value_fields_actually_wrong": flagged_wrong,
        "flags_by_code": dict(sorted(codes.items())),
        "wrong_values_by_field": {s: dict(c.most_common()) for s, c in wrong_by_field.items()},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "reports/audit_acceptance.json"))
    ap.add_argument("--label", default="current")
    a = ap.parse_args()
    m = measure()
    out = Path(a.out)
    rep = json.loads(out.read_text()) if out.exists() else {}
    rep[a.label] = m
    out.write_text(json.dumps(rep, indent=1))
    print(json.dumps(m, indent=1))


if __name__ == "__main__":
    main()
