"""Step 8 Part 2: validation on real model answers (Step 6/7 default, 20 dev contracts).

raw answer -> structural check -> post-process (Step 7) -> factual verification
           -> (if problems) ONE repair call with the problem list -> keep the better answer
           -> full schema object (all 41 fields) + review status.
Measures: structural compliance, unsupported values and how often they were really wrong
(gold), repair success, F1 before/after, review rate and how well review flags find errors.
Usage: python scripts/step8_validate.py  -> reports/step8_validate.json
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.data.gold_values import gold_value  # noqa: E402
from docintel.evaluation.report import SCORED_VALUES, from_field_results, paired_bootstrap, score_docs  # noqa: E402
from docintel.evaluation.values import value_counts  # noqa: E402
from docintel.glossary import context  # noqa: E402
from docintel.llm import Gemini  # noqa: E402
from docintel.postprocess import Locator, process  # noqa: E402
from docintel.preprocess import clean, page_starts  # noqa: E402
from docintel.prompts import build_examples, instructions, parse_answer, response_schema  # noqa: E402
from docintel.schema import RunInfo, Status  # noqa: E402
from docintel.validate import (REPAIR_VERSION, build_extraction, check_structure, repair_message,  # noqa: E402
                               repairable, review_flags, verify)
from step6_context import STRATEGY, VERSION as V6  # noqa: E402

MAX_REPAIRS = 1
repairable_all = lambda issues: repairable(issues, all_codes=True)  # noqa: E731  experiment: repair everything


def pipeline(data, locator, text):
    s_issues = check_structure(data)
    fields, merged = process([parse_answer(data or {}, resolve=False)], locator)
    v = verify(fields, text, {k: m.unlocated_quotes for k, m in merged.items()})
    return s_issues, fields, v


def wrong(c, k, fr):
    """Is a found value wrong according to gold? None if not scorable."""
    if k not in SCORED_VALUES or fr.status is not Status.FOUND:
        return None
    cnt = value_counts(k, gold_value(c, k), SimpleNamespace(status=fr.status, value=fr.value))
    return None if cnt is None else cnt.fp > 0


def main():
    import pypdfium2 as pdfium
    C = load_contracts()
    titles = json.loads((ROOT / "data/splits/step6_eval_sample.json").read_text())["eval"]
    s5 = json.loads((ROOT / "reports/step5_prompts.json").read_text())
    gold_rows = {(r["title"], r["field"]): r for r in map(json.loads, (ROOT / "data/processed/gold_values.jsonl").read_text().splitlines())}
    base = instructions(STRATEGY, build_examples(C, gold_rows, s5["example_pool"]))
    schema = response_schema(STRATEGY)
    llm6 = Gemini(ROOT / "data/interim/step6/llm_cache.jsonl")
    llm8 = Gemini(ROOT / "data/interim/step8/llm_cache.jsonl")

    prep = {}
    for t in titles:
        cl = clean(C[t].text)
        pdf = pdfium.PdfDocument(str(C[t].pdf_path))
        pages = [pdf[i].get_textpage().get_text_range() for i in range(len(pdf))]
        pdf.close()
        prep[t] = SimpleNamespace(cl=cl, loc=Locator(C[t].text, cl, page_starts(C[t].text, pages)), n_pages=len(pages),
                                  system=base + "\n\n" + context("basic", cl.text))

    def one(t):
        P = prep[t]
        r0 = llm6.generate(V6, P.system, P.cl.text, schema)
        assert r0.cached
        s0, f0, v0 = pipeline(r0.data, P.loc, C[t].text)
        issues0 = s0 + v0.issues
        rec = SimpleNamespace(t=t, s0=s0, f0=f0, v0=v0, final=v0, final_s=s0, repaired=False, attempts=0, accepted=False,
                              tok=r0.in_tok + r0.out_tok, sec=r0.seconds)
        todo = repairable_all(issues0)
        prev = r0.data
        for _ in range(MAX_REPAIRS):
            if not todo:
                break
            rec.attempts += 1
            r = llm8.generate(REPAIR_VERSION, P.system, repair_message(P.cl.text, prev, todo), schema, meta={"title": t})
            rec.tok += r.in_tok + r.out_tok; rec.sec += r.seconds
            if r.error or not r.data:
                break
            s1, f1, v1 = pipeline(r.data, P.loc, C[t].text)
            if len(repairable_all(s1 + v1.issues)) < len(todo):          # keep only a better answer
                rec.final, rec.final_s, rec.accepted, prev = v1, s1, True, r.data
                todo = repairable_all(s1 + v1.issues)
            else:
                break
        rec.repaired = rec.attempts > 0
        return rec

    with ThreadPoolExecutor(2) as ex:
        recs = {r.t: r for r in ex.map(one, titles)}

    # ---------------- structural
    s_codes = collections.Counter(i.code for r in recs.values() for i in r.s0)
    struct_ok = sum(not r.s0 for r in recs.values())
    # ---------------- factual, before repair: does 'unsupported' mean 'wrong'?
    tab = collections.Counter()
    examples = []
    for r in recs.values():
        c = C[r.t]
        flagged = {i.field for i in r.v0.issues if i.code == "unsupported_value"}
        for k, fr in r.f0.items():
            w = wrong(c, k, fr)
            if w is None:
                continue
            tab[("unsupported" if k in flagged else "supported", "wrong" if w else "right")] += 1
            if k in flagged and len(examples) < 12:
                examples.append({"title": r.t[:40], "field": k, "wrong_by_gold": w,
                                 "issue": next(i.message for i in r.v0.issues if i.field == k and i.code == "unsupported_value")})
    f_codes = collections.Counter(i.code for r in recs.values() for i in r.v0.issues)
    # ---------------- scores: post-processed (Step 7) / verified / verified + repaired
    def score(get):
        return score_docs(C, {t: from_field_results(get(r)) for t, r in recs.items()})
    (a, pa), (b, pb), (d, pd) = score(lambda r: r.f0), score(lambda r: r.v0.fields), score(lambda r: r.final.fields)
    # ---------------- review
    run = RunInfo(pipeline_version="step8", model=llm6.model, prompt_version=V6, context_config="basic",
                  created_at=dt.datetime(2026, 12, 18))
    review, flag_codes, field_tab = collections.Counter(), collections.Counter(), collections.Counter()
    out_dir = ROOT / "data/interim/step8/extractions"
    out_dir.mkdir(parents=True, exist_ok=True)
    for t, r in recs.items():
        x = build_extraction(r.final.fields, r.final_s + r.final.issues, document_id=t[:60], source_filename=C[t].pdf_path.name,
                             source_bytes=C[t].pdf_path.read_bytes(), text=C[t].text, text_source="cuad_txt", run=run,
                             page_count=prep[t].n_pages)
        (out_dir / f"{t[:80]}.json").write_text(x.model_dump_json(indent=1))
        review[x.review.status] += 1
        flagged = {f.field for f in x.review.flags}
        for f in x.review.flags:
            flag_codes[f.code.value] += 1
        for k in SCORED_VALUES:                         # does the review flag point at the errors?
            fr = r.final.fields[k]
            g = gold_value(C[t], k)
            cnt = value_counts(k, g, SimpleNamespace(status=fr.status if fr.status is not Status.CONFLICTING else Status.AMBIGUOUS,
                                                     value=fr.value if fr.status is Status.FOUND else None))
            if cnt is None:
                continue
            err = cnt.fp > 0 or cnt.fn > 0
            field_tab[("flagged" if k in flagged else "not_flagged", "error" if err else "ok")] += 1
    no_repair = collections.Counter(
        "needs_review" if review_flags(r.v0.fields, r.s0 + r.v0.issues) else "accepted" for r in recs.values())
    rep = {
        "structure": {"answers_without_structural_issue": f"{struct_ok}/{len(recs)}", "issue_codes": dict(s_codes)},
        "facts_before_repair": {"issue_codes": dict(f_codes),
                                "found_values_by_support_and_gold": {f"{a_}|{b_}": n for (a_, b_), n in tab.items()},
                                "examples": examples},
        "repair": {"docs_with_repairable_issues": sum(r.repaired for r in recs.values()),
                   "repair_accepted": sum(r.accepted for r in recs.values()),
                   "issues_before": sum(len(repairable_all(r.s0 + r.v0.issues)) for r in recs.values()),
                   "issues_after": sum(len(repairable_all(r.final_s + r.final.issues)) for r in recs.values()),
                   "extra_tokens_per_doc": round(sum(r.tok for r in recs.values()) / len(recs)),
                   "seconds_per_doc_incl_repair": round(sum(r.sec for r in recs.values()) / len(recs), 2)},
        "scores": {name: {"span_f1": s["span"]["f1"], "value_p": s["value"]["p"], "value_r": s["value"]["r"],
                          "value_f1": s["value"]["f1"]} for name, s in (("post_processed", a), ("verified", b), ("verified_repaired", d))},
        "verified_vs_pp_value": paired_bootstrap(pb, pa, "value"),
        "repaired_vs_verified_value": paired_bootstrap(pd, pb, "value"),
        "review": {"documents": dict(review), "documents_without_repair": dict(no_repair), "flag_codes": dict(flag_codes),
                   "value_fields_by_flag_and_gold": {f"{a_}|{b_}": n for (a_, b_), n in field_tab.items()}},
    }
    print(json.dumps(rep, indent=1, ensure_ascii=False))
    (ROOT / "reports/step8_validate.json").write_text(json.dumps(rep, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
