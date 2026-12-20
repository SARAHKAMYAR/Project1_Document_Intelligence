"""Step 5: compare prompting strategies (zero-shot, few-shot, schema-guided, schema+few-shot).

Part 1 - normalization test: 10 small synthetic contracts that state the same end date in
         different words (the roadmap examples and more). Scored on the final typed value.
Part 2 - dev contracts: whole-document extraction of 15 fields with Gemini 3.5 Flash-Lite.
         Scored with the official CUAD span matcher (quotes), the typed value scorer
         (8 value fields), presence accuracy, schema compliance, tokens and time.
Few-shot examples come from a fixed pool of dev contracts that are never evaluated here.
Output: reports/step5_prompts.json. Usage: python scripts/step5_prompts.py [--docs 20]
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.categories import BY_KEY  # noqa: E402
from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.data.gold_values import gold_value  # noqa: E402
from docintel.evaluation.spans import Counts, question_counts  # noqa: E402
from docintel.evaluation.values import value_counts, EQUAL  # noqa: E402
from docintel.llm import Gemini  # noqa: E402
from docintel.preprocess import clean  # noqa: E402
from docintel.prompts import (FIELDS, PROMPT_VERSION, STRATEGIES, VALUE_FIELDS,  # noqa: E402
                              as_prediction, build_examples, instructions, parse_answer, response_schema)
from docintel.schema import Expiration, PartialDate, Status  # noqa: E402

SEED = 5
EXAMPLE_POOL = 40
SCORED_VALUES = tuple(k for k in VALUE_FIELDS if BY_KEY[k].has_cuad_value_gold)

# ----------------------------------------------------------------------------- part 1 cases
_HEAD = ('SERVICES AGREEMENT\n\nThis Services Agreement is made on March 3, 2021 (the "Effective Date") between '
         'Alpha Corp. ("Alpha") and Beta LLC ("Beta").\n\n1. Term. {expr}\n\n2. Governing Law. This Agreement is '
         'governed by the laws of the State of Ohio.\n')
NORM_CASES = [
    ("Contract duration: 12 months.", (2022, 3, 3)),
    ("This agreement shall remain valid for one year.", (2022, 3, 3)),
    ("This Agreement shall continue for a period of twelve months.", (2022, 3, 3)),
    ("This Agreement remains in force until one year after signing.", (2022, 3, 3)),
    ("This is a one-year agreement.", (2022, 3, 3)),
    ("The term of this Agreement is three (3) years from the Effective Date.", (2024, 3, 3)),
    ("This Agreement shall remain in effect for twenty-four (24) months.", (2023, 3, 3)),
    ("This Agreement begins on the Effective Date and ends on the second anniversary thereof.", (2023, 3, 3)),
    ("This Agreement shall expire on December 31, 2023.", (2023, 12, 31)),
    ("This Agreement shall continue in perpetuity.", "perpetual"),
]


def norm_expected(exp) -> Expiration:
    if exp == "perpetual":
        return Expiration(kind="perpetual")
    return Expiration(kind="date", date=PartialDate(year=exp[0], month=exp[1], day=exp[2]))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", type=int, default=20)
    ap.add_argument("--workers", type=int, default=2)
    a = ap.parse_args()

    C = load_contracts()
    split = json.loads((ROOT / "data/splits/dev_val_test.json").read_text())
    gold_rows = {(r["title"], r["field"]): r for r in map(json.loads, (ROOT / "data/processed/gold_values.jsonl").read_text().splitlines())}
    rng = random.Random(SEED)
    dev = sorted(t for t in split["dev"] if t not in split["exclude_from_examples"])
    pool = sorted(rng.sample(dev, EXAMPLE_POOL))
    rest = sorted(set(dev) - set(pool))
    by_len = sorted(rest, key=lambda t: C[t].n_chars)
    q = len(by_len) // 4
    titles = sorted(t for i in range(4) for t in rng.sample(by_len[i * q:(i + 1) * q], a.docs // 4))
    examples = build_examples(C, gold_rows, pool)
    llm = Gemini(ROOT / "data/interim/step5/llm_cache.jsonl")
    prompts = {s: (instructions(s, examples), response_schema(s)) for s in STRATEGIES}
    rep: dict = {"model": llm.model, "prompt_version": PROMPT_VERSION, "contracts": titles,
                 "example_pool": pool, "examples": [e.__dict__ for e in examples],
                 "instruction_chars": {s: len(p[0]) for s, p in prompts.items()}}
    print(f"{len(titles)} eval contracts, {len(examples)} examples; instruction chars:", rep["instruction_chars"], flush=True)

    # ------------------------------------------------------------- part 1
    jobs = [(s, i) for s in STRATEGIES for i in range(len(NORM_CASES))]

    def run_norm(job):
        s, i = job
        text = _HEAD.format(expr=NORM_CASES[i][0])
        return job, llm.generate(PROMPT_VERSION, prompts[s][0], text, prompts[s][1], meta={"part": "norm", "case": i, "strategy": s})

    norm = {s: {"correct": 0, "cases": []} for s in STRATEGIES}
    with ThreadPoolExecutor(a.workers) as ex:
        for (s, i), r in ex.map(run_norm, jobs):
            got = parse_answer(r.data)["expiration_date"].value if r.data else None
            ok = got is not None and EQUAL[BY_KEY["expiration_date"].value_type](got, norm_expected(NORM_CASES[i][1]))
            norm[s]["correct"] += ok
            norm[s]["cases"].append({"expr": NORM_CASES[i][0], "ok": ok, "error": r.error,
                                     "raw": (r.data or {}).get("expiration_date", {}).get("value") if r.data else None})
    rep["normalization"] = norm
    print("normalization:", {s: f"{v['correct']}/{len(NORM_CASES)}" for s, v in norm.items()}, flush=True)

    # ------------------------------------------------------------- part 2
    docs = {t: clean(C[t].text).text for t in titles}
    jobs = [(s, t) for s in STRATEGIES for t in titles]

    def run_doc(job):
        s, t = job
        return job, llm.generate(PROMPT_VERSION, prompts[s][0], docs[t], prompts[s][1], meta={"part": "docs", "title": t, "strategy": s})

    with ThreadPoolExecutor(a.workers) as ex:
        results = dict(ex.map(run_doc, jobs))

    per_doc: dict = {s: {} for s in STRATEGIES}
    rep["strategies"] = {}
    for s in STRATEGIES:
        span, val, pres_ok, pres_n = Counts(), Counts(), 0, 0
        field_span = {k: Counts() for k in FIELDS}
        field_val = {k: Counts() for k in SCORED_VALUES}
        errors = failed = 0
        err_fields: dict[str, int] = {}
        in_tok = out_tok = secs = 0.0
        for t in titles:
            r = results[(s, t)]
            if r.error or not r.data:
                failed += 1
                parsed = parse_answer({})
            else:
                parsed = parse_answer(r.data)
                in_tok += r.in_tok; out_tok += r.out_tok; secs += r.seconds
            errors += sum(bool(p.errors) for p in parsed.values()) if r.data else 0
            for k, p in parsed.items():
                if p.errors and r.data:
                    err_fields[k] = err_fields.get(k, 0) + 1
            doc_span, doc_val = Counts(), Counts()
            for k in FIELDS:
                p = parsed[k]
                preds = p.quotes if p.status in (Status.FOUND, Status.AMBIGUOUS) else []
                c = question_counts([x.text for x in C[t].spans.get(k, [])], preds, BY_KEY[k].cuad_name)
                span += c; field_span[k] += c; doc_span += c
                pres_n += 1
                pres_ok += (p.status in (Status.FOUND, Status.AMBIGUOUS)) == C[t].has_clause(k)
            for k in SCORED_VALUES:
                c = value_counts(k, gold_value(C[t], k), as_prediction(parsed[k]))
                if c is not None:
                    val += c; field_val[k] += c; doc_val += c
            per_doc[s][t] = (doc_span, doc_val)
        f = lambda c: round(c.f1, 4) if c.f1 is not None else None  # noqa: E731
        rep["strategies"][s] = {
            "failed_calls": failed,
            "fields_with_schema_errors": errors, "schema_errors_by_field": err_fields, "fields_total": len(titles) * len(FIELDS),
            "span": {"p": round(span.precision or 0, 4), "r": round(span.recall or 0, 4), "f1": f(span), "tp": span.tp, "fp": span.fp, "fn": span.fn},
            "value": {"p": round(val.precision or 0, 4), "r": round(val.recall or 0, 4), "f1": f(val), "tp": val.tp, "fp": val.fp, "fn": val.fn},
            "presence_accuracy": round(pres_ok / pres_n, 4),
            "span_f1_by_field": {k: f(c) for k, c in field_span.items()},
            "value_f1_by_field": {k: f(c) for k, c in field_val.items()},
            "input_tokens_per_doc": round(in_tok / max(1, len(titles) - failed)),
            "output_tokens_per_doc": round(out_tok / max(1, len(titles) - failed)),
            "seconds_per_doc": round(secs / max(1, len(titles) - failed), 2),
        }
        print(s, {k: v for k, v in rep["strategies"][s].items() if "by_field" not in k}, flush=True)

    # paired bootstrap over contracts: strategy - zero_shot
    boot = {}
    pairs = [(s, "zero_shot") for s in STRATEGIES[1:]] + [("schema_few_shot", "schema_guided")]
    for s, base in pairs:
        for level, i in (("span", 0), ("value", 1)):
            diffs = []
            for _ in range(2000):
                sample = [rng.choice(titles) for _ in titles]
                a_, b_ = Counts(), Counts()
                for t in sample:
                    a_ += per_doc[s][t][i]; b_ += per_doc[base][t][i]
                diffs.append((a_.f1 or 0) - (b_.f1 or 0))
            diffs.sort()
            boot[f"{s}_vs_{base}_{level}_f1"] = {"low": round(diffs[50], 3), "high": round(diffs[-51], 3),
                                                     "share_better": round(sum(d > 0 for d in diffs) / len(diffs), 3)}
    rep["bootstrap_95"] = boot
    print(json.dumps(boot, indent=1))
    (ROOT / "reports/step5_prompts.json").write_text(json.dumps(rep, indent=1, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
