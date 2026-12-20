"""Step 6 noise check: re-run configs on the same contracts with a new cache tag.

Temperature 0 does not guarantee identical answers. The difference between two runs of the
SAME configuration is the noise floor for every comparison in Steps 4-6.
Usage: python scripts/step6_repeat.py [--configs none basic]  -> reports/step6_repeat.json
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.evaluation.report import paired_bootstrap, score_docs  # noqa: E402
from docintel.glossary import context  # noqa: E402
from docintel.llm import Gemini  # noqa: E402
from docintel.preprocess import clean  # noqa: E402
from docintel.prompts import build_examples, instructions, parse_answer, response_schema  # noqa: E402
from step6_context import STRATEGY, VERSION  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--configs", nargs="+", default=["none"])
    a = ap.parse_args()
    C = load_contracts()
    titles = json.loads((ROOT / "data/splits/step6_eval_sample.json").read_text())["eval"]
    s5 = json.loads((ROOT / "reports/step5_prompts.json").read_text())
    gold_rows = {(r["title"], r["field"]): r for r in map(json.loads, (ROOT / "data/processed/gold_values.jsonl").read_text().splitlines())}
    base = instructions(STRATEGY, build_examples(C, gold_rows, s5["example_pool"]))
    schema = response_schema(STRATEGY)
    docs = {t: clean(C[t].text).text for t in titles}
    sys_ = lambda cfg, t: base + ("\n\n" + context(cfg, docs[t]) if context(cfg, docs[t]) else "")  # noqa: E731
    llm = Gemini(ROOT / "data/interim/step6/llm_cache.jsonl")
    out = {}
    for cfg in a.configs:
        runs = {}
        for tag in (VERSION, VERSION + "-rep1"):
            with ThreadPoolExecutor(2) as ex:
                rs = dict(zip(titles, ex.map(lambda t: llm.generate(tag, sys_(cfg, t), docs[t], schema, meta={"config": cfg, "title": t, "tag": tag}), titles)))
            runs[tag] = score_docs(C, {t: parse_answer(r.data or {}) for t, r in rs.items()})
        (s1, p1), (s2, p2) = runs[VERSION], runs[VERSION + "-rep1"]
        same = sum(json.dumps(llm._cache[llm._k(VERSION, sys_(cfg, t), docs[t], schema)]["data"], sort_keys=True) ==
                   json.dumps(llm._cache[llm._k(VERSION + "-rep1", sys_(cfg, t), docs[t], schema)]["data"], sort_keys=True) for t in titles)
        out[cfg] = {"run1": {"span_f1": s1["span"]["f1"], "value_f1": s1["value"]["f1"]},
                    "run2": {"span_f1": s2["span"]["f1"], "value_f1": s2["value"]["f1"]},
                    "identical_answers": f"{same}/{len(titles)}",
                    "run2_vs_run1_span": paired_bootstrap(p2, p1, "span"), "run2_vs_run1_value": paired_bootstrap(p2, p1, "value")}
        print(cfg, out[cfg], flush=True)
    path = ROOT / "reports/step6_repeat.json"
    old = json.loads(path.read_text()) if path.exists() else {}
    path.write_text(json.dumps(old | out, indent=1))


if __name__ == "__main__":
    main()
