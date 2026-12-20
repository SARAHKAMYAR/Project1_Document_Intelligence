"""Step 13: quality regression check on a verified sample.

Runs the real pipeline (src/docintel/pipeline.py) on the 102 VALIDATION contracts and scores it against the
CUAD expert labels (gold v2). Compares with reports/regression_baseline.json and fails if quality drops.
The test split is never used here.

  python scripts/regression.py                    # check; cached answers only (0 model calls), exit 1 on a drop
  python scripts/regression.py --allow-calls      # after a prompt/model change: new answers cost free calls
  python scripts/regression.py --update-baseline  # accept the current numbers as the new baseline

Why cached by default: a code change in reading, post-processing or validation is measured exactly and for
free. A prompt or model change makes cache misses; the script then stops unless --allow-calls is given.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.evaluation.harness import CACHE  # noqa: E402
from docintel.evaluation.report import from_field_results, score_docs  # noqa: E402
from docintel.monitoring import Metrics  # noqa: E402
from docintel.pipeline import Pipeline, PipelineConfig  # noqa: E402
from docintel.prompts import FIELDS  # noqa: E402

BASELINE = ROOT / "reports/regression_baseline.json"
TOTAL_DROP = 0.01      # span / value F1 may not fall more than this
FIELD_DROP = 0.05      # per-field F1 may not fall more than this
REVIEW_RISE = 0.05     # review rate may not rise more than this


class CacheOnly:
    """Wraps the Gemini client: refuses calls that are not in the cache."""

    def __init__(self, llm):
        self.llm, self.misses = llm, 0

    def generate(self, version, system, user, schema=None, meta=None):
        if not self.llm.cached(version, system, user, schema):
            self.misses += 1
            from docintel.llm import LLMResult
            return LLMResult("miss", None, None, 0, 0, 0.0, None, "cache miss (run with --allow-calls)", False)
        return self.llm.generate(version, system, user, schema, meta)

    def __getattr__(self, k):
        return getattr(self.llm, k)


def run(allow_calls: bool = False) -> dict:
    C = load_contracts()
    val = json.loads((ROOT / "data/splits/dev_val_test.json").read_text())["validation"]
    pipe = Pipeline(PipelineConfig(cache=CACHE))
    if not allow_calls:
        pipe.llm = CacheOnly(pipe.llm)
    parsed, m = {}, Metrics()
    for t in val:
        r = pipe.extract_text(C[t].text, filename="contract.txt")
        x = r.extraction
        parsed[t] = from_field_results({k: getattr(x.fields, k) for k in FIELDS})
        m.record({"event": "extract", "status": 200 if not r.log["errors"] else 503, "seconds": 0,
                  "review": x.review.status, **{k: r.log.get(k) for k in (
                      "calls", "cached_calls", "input_tokens", "output_tokens", "schema_issues",
                      "unsupported_values", "flags_by_code")}})
    summary, _ = score_docs(C, parsed)
    snap = m.snapshot()
    return {"split": "validation", "docs": len(val), "cache_misses": getattr(pipe.llm, "misses", 0),
            "span_f1": summary["span"]["f1"], "value_f1": summary["value"]["f1"],
            "presence_accuracy": summary["presence_accuracy"], "review_rate": snap["review_rate"],
            "schema_issue_doc_rate": snap["schema_issue_doc_rate"], "unsupported_per_doc": snap["unsupported_per_doc"],
            "span_f1_by_field": summary["span_f1_by_field"], "value_f1_by_field": summary["value_f1_by_field"]}


def compare(cur: dict, base: dict) -> list[str]:
    bad = []
    if cur["cache_misses"]:
        bad.append(f"{cur['cache_misses']} answers not in the cache: prompt/model changed? use --allow-calls")
    for k in ("span_f1", "value_f1", "presence_accuracy"):
        if cur[k] < base[k] - TOTAL_DROP:
            bad.append(f"{k}: {base[k]} -> {cur[k]}")
    for group in ("span_f1_by_field", "value_f1_by_field"):
        for f, v in base[group].items():
            now = cur[group].get(f)
            now = 0.0 if now is None else now          # a field that stopped producing answers counts as 0
            if v is not None and now < v - FIELD_DROP:
                bad.append(f"{group}[{f}]: {v} -> {cur[group].get(f)}")
    if cur["review_rate"] > base["review_rate"] + REVIEW_RISE:
        bad.append(f"review_rate: {base['review_rate']} -> {cur['review_rate']}")
    return bad


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--allow-calls", action="store_true")
    ap.add_argument("--update-baseline", action="store_true")
    a = ap.parse_args(argv)
    cur = run(a.allow_calls)
    print(f"validation ({cur['docs']} contracts): span F1 {cur['span_f1']}, value F1 {cur['value_f1']}, "
          f"presence {cur['presence_accuracy']}, review rate {cur['review_rate']}, cache misses {cur['cache_misses']}")
    if a.update_baseline:
        if cur["cache_misses"]:
            print("not saved: some answers are missing")
            return 1
        BASELINE.write_text(json.dumps(cur, indent=1))
        print(f"baseline saved: {BASELINE.relative_to(ROOT)}")
        return 0
    bad = compare(cur, json.loads(BASELINE.read_text()))
    print("REGRESSION:\n  " + "\n  ".join(bad) if bad else "no regression")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
