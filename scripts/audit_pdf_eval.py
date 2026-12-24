"""Audit (2026-12): the full PDF -> JSON pipeline on the 102 VALIDATION PDFs, next to the CUAD .txt run.

The headline numbers (Steps 9 and 13) were measured on CUAD's .txt files. This runs the product path
(Pipeline.extract_pdf: native text per page, image pages read by Gemini) on the original PDFs of the same
contracts and scores both against the same gold. Test split never used.

  python scripts/audit_pdf_eval.py          # ~102 extraction calls + 1 call per image page (free tier); cached
  -> reports/audit_pdf_eval.json            # re-running reads the cache (0 new calls if nothing failed)

pdf_ws = the PDF answers with line breaks inside quotes read as spaces (the official scorer splits words on
" " only; PDF text has a line break at every printed line). See docs/11 §3.
"""
from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.evaluation.harness import CACHE as TXT_CACHE  # noqa: E402
from docintel.evaluation.report import from_field_results, paired_bootstrap, score_doc  # noqa: E402
from docintel.evaluation.spans import Counts  # noqa: E402
from docintel.pipeline import Pipeline, PipelineConfig  # noqa: E402
from docintel.prompts import FIELDS  # noqa: E402
from regression import CacheOnly  # noqa: E402

PDF_CACHE = ROOT / "data/interim/audit/pdf_cache.jsonl"
OUT = ROOT / "reports/audit_pdf_eval.json"


def main():
    C = load_contracts()
    val = json.loads((ROOT / "data/splits/dev_val_test.json").read_text())["validation"]
    PDF_CACHE.parent.mkdir(parents=True, exist_ok=True)
    pdf_pipe = Pipeline(PipelineConfig(cache=PDF_CACHE))
    txt_pipe = Pipeline(PipelineConfig(cache=TXT_CACHE))
    txt_pipe.llm = CacheOnly(txt_pipe.llm)                         # .txt answers = the Step 9/13 ones
    per = {"pdf": {}, "pdf_ws": {}, "txt": {}}
    rows, failed = [], []
    for i, t in enumerate(val, 1):
        rp = pdf_pipe.extract_pdf(C[t].pdf_path, filename="contract.pdf")
        if rp.log["errors"]:
            failed.append({"title": t, "error": rp.log["errors"][0][:200]})
            print(f"{i:3d} FAILED {rp.log['errors'][0][:100]}", flush=True)
            continue
        rt = txt_pipe.extract_text(C[t].text, filename="contract.txt")
        x, xt = rp.extraction, rt.extraction
        pdf = from_field_results({k: getattr(x.fields, k) for k in FIELDS})
        pdf_ws = {k: dataclasses.replace(p, quotes=[" ".join(q.split()) for q in p.quotes]) for k, p in pdf.items()}
        txt = from_field_results({k: getattr(xt.fields, k) for k in FIELDS})
        for name, parsed in (("pdf", pdf), ("pdf_ws", pdf_ws), ("txt", txt)):
            per[name][t] = score_doc(C[t], parsed)[0]
        rows.append({"title": t, "pages": x.document.page_count, "by_source": rp.log["read"]["by_source"],
                     "text_source": x.document.text_source, "calls": rp.log["calls"],
                     "new_calls": rp.log["calls"] - rp.log["cached_calls"], "input_tokens": rp.log["input_tokens"],
                     "review_pdf": x.review.status, "review_txt": xt.review.status,
                     "flags_pdf": sorted({f.code.value for f in x.review.flags})})
        if rows[-1]["new_calls"]:
            print(f"{i:3d} ok ({rows[-1]['new_calls']} calls)", flush=True)

    def summary(titles):
        out = {"docs": len(titles)}
        for name in per:
            s, v = Counts(), Counts()
            for t in titles:
                s += per[name][t].span
                v += per[name][t].value
            out[name] = {"span_f1": round(s.f1, 4), "span_recall": round(s.recall, 4), "value_f1": round(v.f1, 4)}
        sub = lambda n: {t: per[n][t] for t in titles}  # noqa: E731
        out["pdf_ws_vs_txt"] = {lvl: paired_bootstrap(sub("pdf_ws"), sub("txt"), lvl) for lvl in ("span", "value")}
        r = [x for x in rows if x["title"] in titles]
        out["review_rate_pdf"] = round(sum(x["review_pdf"] == "needs_review" for x in r) / len(r), 3) if r else None
        out["review_rate_txt"] = round(sum(x["review_txt"] == "needs_review" for x in r) / len(r), 3) if r else None
        return out

    done = [r["title"] for r in rows]
    with_images = [r["title"] for r in rows if r["by_source"]["multimodal"] + r["by_source"]["ocr"] + r["by_source"].get("blank", 0) + r["by_source"]["empty"]]
    native = [t for t in done if t not in with_images]
    rep = {"split": "validation", "contracts": len(val), "scored": len(done), "failed": failed,
           "all": summary(done), "native_only": summary(native), "with_image_pages": summary(with_images),
           "image_pages_read": {s: sum(r["by_source"][s] for r in rows) for s in ("multimodal", "ocr", "blank", "empty")},
           "unreadable_page_flags": sum("unreadable_pages" in r["flags_pdf"] for r in rows),
           "input_tokens_per_doc_pdf": round(sum(r["input_tokens"] for r in rows) / max(1, len(rows))),
           "docs": rows}
    OUT.write_text(json.dumps(rep, indent=1))
    print(json.dumps({k: v for k, v in rep.items() if k != "docs"}, indent=1))


if __name__ == "__main__":
    main()
