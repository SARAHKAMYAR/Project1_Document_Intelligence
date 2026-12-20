"""Step 7: post-processing and aggregation.

Part 1  meaning check on gold: gold values pass through normalize_value() and must still match.
Part 2  full document (Step 6 default answers, cached): raw parsed answers vs post-processed
        FieldResults (evidence located in the original text, deduplicated, normalized).
Part 3  section chunks (4k + 400 overlap, same prompt) merged with policy 'flag' and
        'prefer_first'; conflicts and duplicates counted.
Output: reports/step7_postprocess.json. Usage: python scripts/step7_postprocess.py [--dry-run]
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from docintel.categories import BY_KEY, ValueType  # noqa: E402
from docintel.chunking import chunk  # noqa: E402
from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.data.gold_values import gold_value  # noqa: E402
from docintel.evaluation.report import SCORED_VALUES, from_field_results, paired_bootstrap, score_docs  # noqa: E402
from docintel.evaluation.values import value_counts  # noqa: E402
from docintel.glossary import context  # noqa: E402
from docintel.llm import Gemini  # noqa: E402
from docintel.postprocess import Locator, normalize_value, process  # noqa: E402
from docintel.preprocess import clean, page_starts  # noqa: E402
from docintel.prompts import build_examples, instructions, parse_answer, response_schema  # noqa: E402
from docintel.schema import Jurisdiction, Status  # noqa: E402
from step6_context import STRATEGY, VERSION as V6  # noqa: E402

VERSION = "step7-v1"
CONTEXT = "basic"
CHUNKING = ("section", 4000, 400)


def gold_roundtrip(C) -> dict:
    ok = changed = dup_gold = 0
    for t, c in C.items():
        for k in SCORED_VALUES:
            g = gold_value(c, k)
            if g.status != "value":
                continue
            vt = BY_KEY[k].value_type
            if vt is ValueType.PARTY_LIST:
                v = [SimpleNamespace(name=p.name, defined_term=None) for p in g.values]
            elif vt is ValueType.JURISDICTION_LIST:
                v = [Jurisdiction(country=a, subdivision=b) for a, b in g.values]
            else:
                v = g.values[0]
            nv = normalize_value(k, v)
            cnt = value_counts(k, g, SimpleNamespace(status=Status.FOUND, value=nv))
            good = cnt.fn == 0 and cnt.fp == 0 if vt in (ValueType.PARTY_LIST, ValueType.JURISDICTION_LIST) else cnt.tp == 1
            if not good and vt is ValueType.PARTY_LIST and len({p.name.casefold() for p in v}) < len(v):
                dup_gold += 1                     # gold repeats a name; removing the repeat keeps the meaning
                continue
            ok += good
            changed += not good
    return {"gold_values_checked": ok + changed + dup_gold, "still_correct": ok,
            "gold_lists_with_repeated_names": dup_gold, "broken_by_normalization": changed}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    import pypdfium2 as pdfium
    C = load_contracts()
    rep: dict = {"part1_gold_roundtrip": gold_roundtrip(C)}
    print(rep["part1_gold_roundtrip"], flush=True)

    titles = json.loads((ROOT / "data/splits/step6_eval_sample.json").read_text())["eval"]
    s5 = json.loads((ROOT / "reports/step5_prompts.json").read_text())
    gold_rows = {(r["title"], r["field"]): r for r in map(json.loads, (ROOT / "data/processed/gold_values.jsonl").read_text().splitlines())}
    base = instructions(STRATEGY, build_examples(C, gold_rows, s5["example_pool"]))
    schema = response_schema(STRATEGY)
    cleaned = {t: clean(C[t].text) for t in titles}
    system = {t: base + "\n\n" + context(CONTEXT, cleaned[t].text) for t in titles}
    locators = {}
    for t in titles:
        pdf = pdfium.PdfDocument(str(C[t].pdf_path))
        pages = [pdf[i].get_textpage().get_text_range() for i in range(len(pdf))]
        pdf.close()
        locators[t] = Locator(C[t].text, cleaned[t], page_starts(C[t].text, pages))
    chunks = {t: chunk(cleaned[t].text, *CHUNKING) for t in titles}
    print("chunk calls needed:", sum(len(v) for v in chunks.values()), flush=True)
    if a.dry_run:
        return

    # ---------------------------------------------------------------- part 2: full document
    llm6 = Gemini(ROOT / "data/interim/step6/llm_cache.jsonl")
    full = {t: llm6.generate(V6, system[t], cleaned[t].text, schema) for t in titles}
    assert all(r.cached for r in full.values()), "Step 6 answers must be cached"
    raw_parsed = {t: parse_answer(full[t].data) for t in titles}
    raw_sum, raw_doc = score_docs(C, raw_parsed)
    pp, pp_merged = {}, {}
    for t in titles:
        pp[t], pp_merged[t] = process([parse_answer(full[t].data, resolve=False)], locators[t])
    pp_sum, pp_doc = score_docs(C, {t: from_field_results(pp[t]) for t in titles})
    methods = collections.Counter()
    unloc = dup = pages_ok = n_ev = bad_offsets = 0
    for t in titles:
        for m in pp_merged[t].values():
            unloc += m.unlocated_quotes; dup += m.duplicates_removed
            for l in m.locs:
                methods[l.method] += 1
        for fr in pp[t].values():
            for e in list(fr.evidence) + [e for c in fr.candidates for e in c.evidence]:
                n_ev += 1; pages_ok += e.page is not None
                bad_offsets += C[t].text[e.char_start:e.char_end] != e.text
    # value flips raw -> post-processed
    flips = collections.Counter()
    for t in titles:
        rp, fp_ = raw_parsed[t], from_field_results(pp[t])
        for k in SCORED_VALUES:
            g = gold_value(C[t], k)
            c1 = value_counts(k, g, SimpleNamespace(status=rp[k].status or Status.NOT_PROCESSED, value=rp[k].value))
            c2 = value_counts(k, g, SimpleNamespace(status=fp_[k].status, value=fp_[k].value))
            if c1 and c2 and (c1.tp, c1.fp, c1.fn) != (c2.tp, c2.fp, c2.fn):
                flips["better" if c2.tp > c1.tp or (c2.tp == c1.tp and c2.fp + c2.fn < c1.fp + c1.fn) else "worse"] += 1
    rep["part2_full_document"] = {
        "raw": {k: raw_sum[k] for k in ("span", "value", "presence_accuracy")},
        "post_processed": {k: pp_sum[k] for k in ("span", "value", "presence_accuracy")},
        "quotes_located_by": dict(methods), "quotes_not_located": unloc, "duplicates_removed": dup,
        "evidence_spans": n_ev, "evidence_with_page": pages_ok, "evidence_offset_errors": bad_offsets,
        "value_changes_raw_to_pp": dict(flips),
        "pp_vs_raw_span_f1": paired_bootstrap(pp_doc, raw_doc, "span"),
    }
    print(json.dumps(rep["part2_full_document"], indent=1), flush=True)

    # ---------------------------------------------------------------- part 3: chunks + merge
    llm = Gemini(ROOT / "data/interim/step7/llm_cache.jsonl")
    jobs = [(t, i) for t in titles for i in range(len(chunks[t]))]

    def run(job):
        t, i = job
        n = len(chunks[t]); c = chunks[t][i]
        head = f"Contract part {i + 1} of {n}.\n\n" if n > 1 else ""
        return job, llm.generate(VERSION, system[t], head + cleaned[t].text[c.start:c.end], schema, meta={"title": t, "chunk": i})

    with ThreadPoolExecutor(2) as ex:
        res = dict(ex.map(run, jobs))
    failed = [j for j, r in res.items() if r.error]
    rep["part3_chunks"] = {"calls": len(jobs), "failed_calls": len(failed), "policies": {}}
    docs3 = {}
    for policy in ("flag", "prefer_first"):
        out, merged = {}, {}
        for t in titles:
            parts = [parse_answer(res[(t, i)].data or {}, resolve=False) for i in range(len(chunks[t]))]
            out[t], merged[t] = process(parts, locators[t], policy)
        s, docs3[policy] = score_docs(C, {t: from_field_results(out[t]) for t in titles})
        conflicts = collections.Counter(k for t in titles for k, fr in out[t].items() if fr.status is Status.CONFLICTING)
        resolved = collections.Counter(k for t in titles for k, m in merged[t].items() if m.note and "kept the first" in m.note)
        rep["part3_chunks"]["policies"][policy] = {
            **{k: s[k] for k in ("span", "value", "presence_accuracy", "span_f1_by_field", "value_f1_by_field")},
            "conflicting_fields": dict(conflicts), "resolved_by_first_part": dict(resolved),
            "duplicates_removed": sum(m.duplicates_removed for t in titles for m in merged[t].values()),
            "input_tokens_per_doc": round(sum(r.in_tok for r in res.values()) / len(titles)),
            "output_tokens_per_doc": round(sum(r.out_tok for r in res.values()) / len(titles)),
            "seconds_per_doc_sequential": round(sum(r.seconds for r in res.values()) / len(titles), 2)}
        print(policy, {k: v for k, v in rep["part3_chunks"]["policies"][policy].items() if "by_field" not in k}, flush=True)
    rep["part3_chunks"]["chunks_vs_full_span_f1"] = paired_bootstrap(docs3["prefer_first"], pp_doc, "span")
    rep["part3_chunks"]["chunks_vs_full_value_f1"] = paired_bootstrap(docs3["prefer_first"], pp_doc, "value")
    rep["part2_full_document"]["span_f1_by_field"] = pp_sum["span_f1_by_field"]
    rep["part2_full_document"]["value_f1_by_field"] = pp_sum["value_f1_by_field"]
    print(rep["part3_chunks"]["chunks_vs_full_span_f1"], rep["part3_chunks"]["chunks_vs_full_value_f1"])
    # docs/07 Part 3: the 45-party Teleglobe contract decides the chunk lead -> also score without it
    keep = [t for t in titles if not t.lower().startswith("teleglobe")]       # `out` = prefer_first here
    full_s, full_d = score_docs(C, {t: from_field_results(pp[t]) for t in keep})
    ch_s, ch_d = score_docs(C, {t: from_field_results(out[t]) for t in keep})
    pick = lambda x: {lvl: {m: x[lvl][m] for m in ("p", "r", "f1")} for lvl in ("span", "value")}
    rep["part3_chunks"]["without_outlier"] = {
        "contracts": len(keep), "full_document": pick(full_s), "chunks_prefer_first": pick(ch_s),
        "chunks_vs_full_span_f1": paired_bootstrap(ch_d, full_d, "span"),
        "chunks_vs_full_value_f1": paired_bootstrap(ch_d, full_d, "value")}
    print(json.dumps(rep["part3_chunks"]["without_outlier"], indent=1))
    (ROOT / "reports/step7_postprocess.json").write_text(json.dumps(rep, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
