"""Step 9: controlled experiments on the VALIDATION split (test set untouched).

  python scripts/step9_eval.py run default no_context ...   # LLM calls (cached, resumable)
  python scripts/step9_eval.py report                       # all metrics + comparisons, no new calls
Outputs: reports/step9_eval.json, reports/experiments.jsonl (one line per measured config).
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.evaluation.harness import Config, Harness  # noqa: E402
from docintel.evaluation.report import paired_bootstrap, score_docs, from_field_results  # noqa: E402
from docintel.prompts import CLAUSE_FIELDS  # noqa: E402

D = Config("default")                    # Steps 5-8 decisions
CONFIGS = {c.name: c for c in [
    D,
    Config("default_rep1", tag="rep1"),                          # noise floor: same config again
    Config("no_context", context="none"),                        # ablation: glossary
    Config("zero_shot", strategy="zero_shot"),                   # prompting strategy
    Config("chunks", chunking="section"),                        # chunking strategy
    Config("flash_lite_3_1", model="gemini-3.1-flash-lite"),     # model
    Config("flash_3_5", model="gemini-3.5-flash"),               # model (daily quota -> subset)
    Config("gemma_4_31b", model="gemma-4-31b-it"),               # open-weights model (subset)
    Config("no_verify", verify=False),                           # ablation: Step 8 (reuses default calls)
    Config("no_postprocess", postprocess=False, verify=False),   # ablation: Steps 7+8 (reuses default calls)
]}
SUBSET_ONLY = {"flash_3_5", "gemma_4_31b", "chunks"}   # daily quota: chunks need ~3.4 calls per contract
# Paid-tier list prices, USD per 1M tokens (standard tier), read 2026-12-18 from
# https://ai.google.dev/gemini-api/docs/pricing . Our actual spend is $0 (free tier).
# gemini-3.5-flash is not listed on that page -> no estimate. Gemma 4: free tier only.
PRICES = {"gemini-3.5-flash-lite": (0.30, 2.50), "gemini-3.1-flash-lite": (0.25, 1.50)}


def usd_per_1000_docs(m):
    pr = PRICES.get(m["config"]["model"]) if "config" in m else PRICES["gemini-3.5-flash-lite"]
    if not pr:
        return None
    return round(1000 * (m["input_tokens_per_doc"] * pr[0] + m["output_tokens_per_doc"] * pr[1]) / 1e6, 2)


def splits(C):
    split = json.loads((ROOT / "data/splits/dev_val_test.json").read_text())
    val = sorted(t for t in split["validation"] if t in C)
    p = ROOT / "data/splits/step9_val_subset.json"
    if not p.exists():                       # 20 contracts, 5 per length quartile, fixed once
        rng = random.Random(9)
        by_len = sorted(val, key=lambda t: len(C[t].text))
        q = [by_len[i * len(by_len) // 4:(i + 1) * len(by_len) // 4] for i in range(4)]
        sub = sorted(t for part in q for t in rng.sample(part, 5))
        p.write_text(json.dumps({"seed": 9, "from": "validation", "subset": sub}, indent=1))
    return val, json.loads(p.read_text())["subset"]


def main():
    cmd, names = sys.argv[1], sys.argv[2:]
    C = load_contracts()
    val, sub = splits(C)
    H = Harness(C)
    limit = None
    if names and names[0].startswith("--limit="):
        limit, names = int(names[0].split("=")[1]), names[1:]
    if cmd == "run":
        for n in names:
            titles = (sub if n in SUBSET_ONLY else val)[:limit]
            res = H.run(CONFIGS[n], titles)
            m, _ = H.measure(CONFIGS[n], res)
            print(n, {k: m[k] for k in ("complete_docs", "failed_calls", "span", "value", "llm_seconds_per_doc")}, flush=True)
        return

    # ---------------------------------------------------------------- report (no new calls)
    out, per = {}, {}
    results = {}
    for n, cfg in CONFIGS.items():
        for scope, titles in (("validation", val), ("subset", sub)):
            if scope == "validation" and n in SUBSET_ONLY:
                continue
            if not all(H.llm(cfg.model).cached(*_key(H, cfg, t)) for t in titles if cfg.chunking == "full"):
                print("skip (not complete):", n, scope)
                continue
            res = H.run(cfg, titles)
            if any(d.errors for d in res.values()):
                print("skip (failed calls):", n, scope)
                continue
            m, p = H.measure(cfg, res)
            out[f"{n}@{scope}"], per[f"{n}@{scope}"], results[f"{n}@{scope}"] = m, p, res
            if scope == "validation" or n in SUBSET_ONLY:
                H.log(m, scope, titles)
    # hybrid: values from full document, clause spans from chunks (no extra calls, cost = both)
    if "default@subset" in results and "chunks@subset" in results:
        a, b = results["default@subset"], results["chunks@subset"]
        parsed = {t: {k: (from_field_results(b[t].fields)[k] if k in CLAUSE_FIELDS else from_field_results(a[t].fields)[k])
                      for k in a[t].fields} for t in sub}
        s, per["hybrid@subset"] = score_docs(C, parsed)
        out["hybrid@subset"] = {"span": s["span"], "value": s["value"], "presence_accuracy": s["presence_accuracy"],
                                    "span_f1_by_field": s["span_f1_by_field"],
                                    "input_tokens_per_doc": out["default@subset"]["input_tokens_per_doc"] + out["chunks@subset"]["input_tokens_per_doc"],
                                    "output_tokens_per_doc": out["default@subset"]["output_tokens_per_doc"] + out["chunks@subset"]["output_tokens_per_doc"]}
    # Gemma could not finish on the free tier (docs/09 §6): compare on the contracts it did finish only.
    g = CONFIGS["gemma_4_31b"]
    done = [t for t in sub if H.llm(g.model).cached(*_key(H, g, t))]
    gemma_partial = None
    if done:
        mg, pg = H.measure(g, H.run(g, done))                      # all cached: no new calls
        md, pd = H.measure(CONFIGS["default"], H.run(CONFIGS["default"], done))
        fails = {}
        for line in H.llm(g.model).cache_path.read_text().splitlines():
            r = json.loads(line)
            if r["meta"].get("config") == "gemma_4_31b" and r["error"] and r["meta"]["title"] not in done:
                code = r["error"][:3]
                fails[r["meta"]["title"]] = "429 input tokens per minute" if code == "429" else "503 server busy" if code == "503" else r["error"][:60]
        pick = lambda m: {k: m[k] for k in ("span", "value", "schema_compliance", "input_tokens_per_doc",
                                             "output_tokens_per_doc", "llm_seconds_per_doc")}
        gemma_partial = {"subset_contracts": len(sub), "finished": len(done), "titles": done,
                         "not_finished": fails, "gemma": pick(mg), "default_same_contracts": pick(md),
                         "gemma_vs_default": {lvl: paired_bootstrap(pg, pd, lvl) for lvl in ("span", "value")}}
        print("gemma partial:", json.dumps({k: v for k, v in gemma_partial.items() if k not in ("titles", "not_finished")}))
    for k, m in out.items():
        m["usd_per_1000_docs_paid_tier"] = usd_per_1000_docs(m)
    comp = {}
    for k in per:
        scope = k.split("@")[1]
        base = f"default@{scope}"
        if k != base and base in per:
            comp[f"{k} vs {base}"] = {lvl: paired_bootstrap(per[k], per[base], lvl) for lvl in ("span", "value")}
    rep = {"validation_docs": len(val), "subset_docs": len(sub), "configs": out, "vs_default": comp,
           "gemma_partial": gemma_partial}
    (ROOT / "reports/step9_eval.json").write_text(json.dumps(rep, indent=1, ensure_ascii=False))
    for k, m in out.items():
        print(f"{k:28s} span F1 {m['span']['f1']}  value F1 {m['value']['f1']}  "
              f"in {m.get('input_tokens_per_doc')}  out {m.get('output_tokens_per_doc')}  $/1000 {m.get('usd_per_1000_docs_paid_tier')}")
    for k, v in comp.items():
        print(k, v)


def _key(H, cfg, t):
    from docintel.evaluation.harness import VERSION
    from docintel.glossary import context
    from docintel.prompts import instructions, response_schema
    cl = H.cleaned(t)
    ctx = context(cfg.context, cl.text)
    base = instructions(cfg.strategy, H.examples if "few_shot" in cfg.strategy else [])
    return (VERSION + (f"-{cfg.tag}" if cfg.tag else ""), base + ("\n\n" + ctx if ctx else ""), cl.text, response_schema(cfg.strategy))


if __name__ == "__main__":
    main()
