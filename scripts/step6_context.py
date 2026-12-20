"""Step 6: how much domain context helps? (none / basic / detailed / selective glossary)

Prompt = Step 5 default (schema_few_shot, same examples) + glossary block from
docintel.glossary.context(). Fresh dev sample (data/splits/step6_eval_sample.json): no contract
from the Step 5 eval set, the example pool, or the glossary design analysis.
Output: reports/step6_context.json. Usage: python scripts/step6_context.py
"""

from __future__ import annotations

import json
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.evaluation.report import paired_bootstrap, score_docs  # noqa: E402
from docintel.glossary import CONTEXT_CONFIGS, context  # noqa: E402
from docintel.llm import Gemini  # noqa: E402
from docintel.preprocess import clean  # noqa: E402
from docintel.prompts import build_examples, instructions, parse_answer, response_schema  # noqa: E402

VERSION = "step6-v1"
STRATEGY = "schema_few_shot"


def main() -> None:
    C = load_contracts()
    titles = json.loads((ROOT / "data/splits/step6_eval_sample.json").read_text())["eval"]
    s5 = json.loads((ROOT / "reports/step5_prompts.json").read_text())
    gold_rows = {(r["title"], r["field"]): r for r in map(json.loads, (ROOT / "data/processed/gold_values.jsonl").read_text().splitlines())}
    examples = build_examples(C, gold_rows, s5["example_pool"])
    base = instructions(STRATEGY, examples)
    schema = response_schema(STRATEGY)
    docs = {t: clean(C[t].text).text for t in titles}
    system = {(cfg, t): (base + ("\n\n" + context(cfg, docs[t]) if context(cfg, docs[t]) else "")) for cfg in CONTEXT_CONFIGS for t in titles}
    llm = Gemini(ROOT / "data/interim/step6/llm_cache.jsonl")

    jobs = [(cfg, t) for cfg in CONTEXT_CONFIGS for t in titles]
    rng = random.Random(0)
    rng.shuffle(jobs)                                   # spread configs over time (quota / drift)

    def run(job):
        cfg, t = job
        return job, llm.generate(VERSION, system[job], docs[t], schema, meta={"config": cfg, "title": t})

    with ThreadPoolExecutor(2) as ex:
        res = dict(ex.map(run, jobs))

    rep = {"model": llm.model, "version": VERSION, "contracts": titles, "configs": {}}
    per_doc = {}
    for cfg in CONTEXT_CONFIGS:
        rs = {t: res[(cfg, t)] for t in titles}
        failed = [t for t, r in rs.items() if r.error or not r.data]
        parsed = {t: parse_answer(r.data or {}) for t, r in rs.items()}
        summary, per_doc[cfg] = score_docs(C, parsed)
        ok = [r for r in rs.values() if not r.error]
        summary.update(
            failed_calls=len(failed),
            schema_errors=sum(bool(p.errors) for t in titles if t not in failed for p in parsed[t].values()),
            context_chars_per_doc=round(sum(len(context(cfg, docs[t])) for t in titles) / len(titles)),
            input_tokens_per_doc=round(sum(r.in_tok for r in ok) / max(1, len(ok))),
            output_tokens_per_doc=round(sum(r.out_tok for r in ok) / max(1, len(ok))),
            seconds_per_doc=round(sum(r.seconds for r in ok) / max(1, len(ok)), 2))
        rep["configs"][cfg] = summary
        print(cfg, {k: v for k, v in summary.items() if "by_field" not in k}, flush=True)
    rep["bootstrap_95"] = {f"{c}_vs_none_{lvl}_f1": paired_bootstrap(per_doc[c], per_doc["none"], lvl)
                           for c in CONTEXT_CONFIGS[1:] for lvl in ("span", "value")}
    rep["bootstrap_95"]["selective_vs_detailed_span_f1"] = paired_bootstrap(per_doc["selective"], per_doc["detailed"], "span")
    print(json.dumps(rep["bootstrap_95"], indent=1))
    # docs/06 §4: the 45-party Teleglobe contract decides the "detailed" lead -> also score without it
    out = [t for t in titles if t.lower().startswith("teleglobe")]
    keep = [t for t in titles if t not in out]
    sub, sub_doc = {}, {}
    for cfg in CONTEXT_CONFIGS:
        parsed = {t: parse_answer(res[(cfg, t)].data or {}) for t in keep}
        summ, sub_doc[cfg] = score_docs(C, parsed)
        sub[cfg] = {"span_f1": summ["span"]["f1"], "value_f1": summ["value"]["f1"]}
    rep["without_outlier"] = {"removed": out, "contracts": len(keep), "configs": sub,
                              "bootstrap_95": {f"{c}_vs_none_span_f1": paired_bootstrap(sub_doc[c], sub_doc["none"], "span")
                                               for c in CONTEXT_CONFIGS[1:]}}
    print(json.dumps(rep["without_outlier"], indent=1))
    (ROOT / "reports/step6_context.json").write_text(json.dumps(rep, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
