"""Audit follow-up (2026-12): does a stronger "quote every place" rule raise clause recall?

Diagnosis (docs/14 A8): clauses are found in 94 % of cases, but CUAD marks a clause in 3.3 places per long
contract and the model quotes ~1.1. The prompt already says "Give every passage that answers the field".
This adds ONE paragraph to the frozen prompt (everything else unchanged) and runs it on the 102 VALIDATION
contracts. The test split is not used.

  python scripts/audit_all_places.py        # ~102 free calls, cached -> reports/audit_all_places.json
  python scripts/audit_all_places.py --rep  # second independent run (~102 calls) -> audit_all_places_rep1.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import docintel.evaluation.harness as harness  # noqa: E402
from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.evaluation.harness import Config, Harness  # noqa: E402
from docintel.evaluation.report import DocScore, paired_bootstrap  # noqa: E402
from docintel.evaluation.spans import Counts  # noqa: E402
from docintel.prompts import CLAUSE_FIELDS  # noqa: E402
from docintel.schema import Status  # noqa: E402
from step9_eval import CONFIGS, splits  # noqa: E402

OUT = ROOT / "reports/audit_all_places.json"
EXTRA = ("\n\nEVERY PLACE RULE: a clause is often written in several places of a contract (a main section, "
         "sub-sections, a later section that repeats or limits it, a schedule). For each clause field, quote "
         "EVERY separate passage that states or limits that clause, in the order they appear, not only the first "
         "one. Each quote must still be copied word for word and must be about this field.")
TAG = "allplaces"

_orig = harness.instructions
_current = {"tag": ""}


def _instructions(strategy, examples):
    return _orig(strategy, examples) + (EXTRA if _current["tag"].startswith(TAG) else "")


harness.instructions = _instructions


def places(C, res, titles):
    present = found = gold_n = ours_n = 0
    for t in titles:
        for k in CLAUSE_FIELDS:
            spans = C[t].spans.get(k, [])
            if spans:
                present += 1
                found += res[t].fields[k].status is Status.FOUND
                gold_n += len(spans)
                ours_n += len(res[t].fields[k].evidence)
    return {"present": present, "found_rate": round(found / present, 3),
            "gold_places": round(gold_n / present, 2), "our_quotes": round(ours_n / present, 2)}


def _pool(a: DocScore, b: DocScore) -> DocScore:
    d = DocScore()
    for lvl in ("span", "value"):
        getattr(d, lvl).__iadd__(getattr(a, lvl)); getattr(d, lvl).__iadd__(getattr(b, lvl))
    return d


def _f1(docs: dict, lvl: str) -> float:
    c = Counts()
    for d in docs.values():
        c += getattr(d, lvl)
    return c.f1 or 0.0


def main():
    rep_mode = "--rep" in sys.argv
    C = load_contracts()
    val, _ = splits(C)
    H = Harness(C)
    cfgs = [CONFIGS["default"], Config("all_places", tag=TAG)]
    if rep_mode:  # second independent run of both prompts (default_rep1 is the Step 9 noise run, cached)
        cfgs += [Config("default_rep1", tag="rep1"), Config("all_places_rep1", tag=TAG + "_rep1")]
    by_name = {c.name: c for c in cfgs}
    res = {}
    for cfg in cfgs:
        _current["tag"] = cfg.tag
        res[cfg.name] = H.run(cfg, val)
    failed = sorted({t for r in res.values() for t in val if r[t].errors})
    if failed:
        print(f"{len(failed)} failed calls; re-run to fill them")
    titles = [t for t in val if t not in failed]
    out, per = {}, {}
    for name, r in res.items():
        cfg = by_name[name]
        m, p = H.measure(cfg, {t: r[t] for t in titles})
        per[name] = p
        out[name] = {k: m[k] for k in ("span", "value", "presence_accuracy", "input_tokens_per_doc",
                                       "output_tokens_per_doc")}
        out[name]["span_f1_by_field"] = {k: m["span_f1_by_field"][k] for k in CLAUSE_FIELDS}
        by_len = sorted(titles, key=lambda t: len(C[t].text))
        q = len(by_len) // 4
        out[name]["places_short_quarter"] = places(C, r, by_len[:q])
        out[name]["places_long_quarter"] = places(C, r, by_len[3 * q:])
        out[name]["review_rate"] = round(sum(r[t].review == "needs_review" for t in titles) / len(titles), 3)
    pairs = [("all_places", "default")]
    if rep_mode:
        pairs += [("all_places_rep1", "default"), ("all_places_rep1", "default_rep1"),
                  ("all_places_rep1", "all_places"), ("default_rep1", "default")]
    rep = {"split": "validation", "contracts": len(titles), "failed": failed, "extra_prompt": EXTRA.strip(),
           "configs": out}
    for a, b in pairs:
        rep[f"{a}_vs_{b}"] = {lvl: paired_bootstrap(per[a], per[b], lvl) for lvl in ("span", "value")}
    if rep_mode:  # pool both runs per contract (sum of counts), then compare the two prompts
        pooled = {name: {t: _pool(per[x][t], per[y][t]) for t in per[x]}
                  for name, (x, y) in {"all_places": ("all_places", "all_places_rep1"),
                                       "default": ("default", "default_rep1")}.items()}
        rep["pooled_two_runs"] = {
            "span_f1": {n: round(_f1(d, "span"), 4) for n, d in pooled.items()},
            "value_f1": {n: round(_f1(d, "value"), 4) for n, d in pooled.items()},
            "all_places_vs_default": {lvl: paired_bootstrap(pooled["all_places"], pooled["default"], lvl)
                                      for lvl in ("span", "value")}}
    (OUT.with_name("audit_all_places_rep1.json") if rep_mode else OUT).write_text(json.dumps(rep, indent=1))
    print(json.dumps(rep, indent=1))


if __name__ == "__main__":
    main()
