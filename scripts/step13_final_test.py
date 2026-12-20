"""Step 13: the ONE final evaluation on the held-out CUAD TEST split (102 contracts).

Configuration frozen in Step 9 (docs/09 §8), run through the product pipeline (src/docintel/pipeline.py),
same input as the validation numbers (CUAD .txt). Nothing was tuned on test; the code fingerprint below
proves which code produced the numbers. Answers are cached, so re-running only fills failed calls and the
report is rebuilt from the same answers.

  python scripts/step13_final_test.py run       # model calls (free tier), ~102
  python scripts/step13_final_test.py report    # reports/step13_final_test.json
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.evaluation.harness import code_fingerprint  # noqa: E402
from docintel.evaluation.report import from_field_results, score_docs  # noqa: E402
from docintel.evaluation.spans import Counts  # noqa: E402
from docintel.monitoring import Metrics  # noqa: E402
from docintel.pipeline import Pipeline, PipelineConfig  # noqa: E402
from docintel.prompts import FIELDS  # noqa: E402

CACHE = ROOT / "data/interim/step13/test_cache.jsonl"


def test_titles():
    return json.loads((ROOT / "data/splits/dev_val_test.json").read_text())["test"]


def extract_all(C, titles):
    pipe = Pipeline(PipelineConfig(cache=CACHE))
    out = {}
    for i, t in enumerate(titles, 1):
        out[t] = pipe.extract_text(C[t].text, filename="contract.txt")
        if out[t].log["errors"]:
            print(f"{i:3d} FAILED {out[t].log['errors'][0][:120]}", flush=True)
        elif not out[t].log["cached_calls"]:
            print(f"{i:3d} ok", flush=True)
    return out


def ci(per_doc, level, n=2000, seed=0):
    """95 % bootstrap interval of micro F1, resampling contracts."""
    rng, docs, vals = random.Random(seed), list(per_doc), []
    for _ in range(n):
        c = Counts()
        for t in (rng.choice(docs) for _ in docs):
            c += getattr(per_doc[t], level)
        vals.append(c.f1)
    vals.sort()
    return [round(vals[int(0.025 * n)], 3), round(vals[int(0.975 * n)], 3)]


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "report"
    C = load_contracts()
    titles = test_titles()
    res = extract_all(C, titles)
    failed = [t for t, r in res.items() if r.log["errors"]]
    if cmd == "run":
        print(f"done: {len(titles) - len(failed)} ok, {len(failed)} failed (re-run to fill)")
        return
    if failed:
        print(f"{len(failed)} contracts have no answer yet: run 'run' again")
    ok = {t: r for t, r in res.items() if not r.log["errors"]}
    summary, per_doc = score_docs(C, {t: from_field_results({k: getattr(r.extraction.fields, k) for k in FIELDS})
                                      for t, r in ok.items()})
    m = Metrics()
    for r in ok.values():
        m.record({"event": "extract", "status": 200, "seconds": 0, "review": r.extraction.review.status,
                  **{k: r.log.get(k) for k in ("input_tokens", "output_tokens", "est_cost_usd", "schema_issues",
                                                "unsupported_values", "flags_by_code")}})
    snap = m.snapshot()
    val = json.loads((ROOT / "reports/regression_baseline.json").read_text())
    out = ROOT / "reports/step13_final_test.json"
    # The test was run once; keep the fingerprint of the code that ran it. A later 'report' adds its own.
    run_fp = json.loads(out.read_text())["code_fingerprint"] if out.exists() else code_fingerprint()
    rep = {"split": "test", "contracts": len(titles), "answered": len(ok), "failed": len(failed),
           "code_fingerprint": run_fp, "report_code_fingerprint": code_fingerprint(), "config": "Step 9 frozen default (docs/09 §8)",
           "span": {**summary["span"], "ci95": ci(per_doc, "span")},
           "value": {**summary["value"], "ci95": ci(per_doc, "value")},
           "presence_accuracy": summary["presence_accuracy"],
           "review_rate": snap["review_rate"], "schema_issue_doc_rate": snap["schema_issue_doc_rate"],
           "unsupported_per_doc": snap["unsupported_per_doc"], "flags_by_code": snap["flags_by_code"],
           "tokens_per_doc": snap["tokens_per_doc"],
           "est_usd_per_1000_docs_paid_tier": round(1000 * snap["est_cost_usd_paid_tier"] / len(ok), 2),
           "span_f1_by_field": summary["span_f1_by_field"], "value_f1_by_field": summary["value_f1_by_field"],
           "validation_for_comparison": {k: val[k] for k in ("span_f1", "value_f1", "presence_accuracy",
                                                             "review_rate")}}
    out.write_text(json.dumps(rep, indent=1))
    print(json.dumps({k: rep[k] for k in ("answered", "span", "value", "presence_accuracy", "review_rate",
                                          "validation_for_comparison", "code_fingerprint")}, indent=1))


if __name__ == "__main__":
    main()
