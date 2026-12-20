"""Step 11: end-to-end check on real PDFs (dev contracts only). Scores the CLI output (read from the PDF by
the pipeline) and the same contracts from the CUAD .txt against gold. Writes reports/step11_pdf_check.json.
Usage: python -m docintel extract data/interim/step11/pdfs/* -o data/interim/step11/out --log
       python scripts/step11_pdf_check.py
"""
from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.evaluation.report import from_field_results, score_doc  # noqa: E402
from docintel.evaluation.spans import Counts  # noqa: E402
from docintel.pipeline import Pipeline  # noqa: E402
from docintel.prompts import FIELDS  # noqa: E402
from docintel.schema import ContractExtraction  # noqa: E402

OUT = ROOT / "data/interim/step11/out"


def main():
    C = load_contracts()
    dev = set(json.loads((ROOT / "data/splits/dev_val_test.json").read_text())["dev"])
    pipe = Pipeline()
    tot = {s: {"span": Counts(), "value": Counts()} for s in ("pdf", "pdf_ws", "txt")}
    docs = []
    for f in sorted(OUT.glob("*.json")):
        if f.name.endswith(".log.json"):
            continue
        x = ContractExtraction.model_validate_json(f.read_text())
        lg = \
            json.loads((OUT / f"{f.stem}.log.json").read_text())
        t = next(k for k in C if C[k].pdf_path and C[k].pdf_path.name == x.document.source_filename)
        assert t in dev, "dev contracts only"
        r = pipe.extract_text(C[t].text, filename=t + ".txt")
        row = {"title": t, "pages": x.document.page_count, "by_source": lg["read"]["by_source"],
               "text_source": x.document.text_source, "input_tokens": lg["input_tokens"],
               "seconds_total": lg["seconds_total"], "review": x.review.status}
        pdf = from_field_results({k: getattr(x.fields, k) for k in FIELDS})
        # pdf_ws: same answers, line breaks inside quotes read as spaces. The official scorer splits words on
        # " " only, and PDF text has a break at every printed line ("INCIDENTAL\nOR" = one word).
        pdf_ws = {k: dataclasses.replace(p, quotes=[" ".join(q.split()) for q in p.quotes]) for k, p in pdf.items()}
        for name, parsed in (("pdf", pdf), ("pdf_ws", pdf_ws),
                             ("txt", from_field_results({k: getattr(r.extraction.fields, k) for k in FIELDS}))):
            ds, _, _ = score_doc(C[t], parsed)
            tot[name]["span"] += ds.span
            tot[name]["value"] += ds.value
            row[name] = {"span_f1": round(ds.span.f1, 3), "value_f1": round(ds.value.f1, 3)}
        docs.append(row)
    rep = {"contracts": len(docs), "split": "dev",
           "total": {n: {k: {"f1": round(c.f1, 3), "tp": c.tp, "fp": c.fp, "fn": c.fn} for k, c in v.items()}
                     for n, v in tot.items()},
           "docs": docs}
    (ROOT / "reports/step11_pdf_check.json").write_text(json.dumps(rep, indent=1))
    print(json.dumps(rep["total"]))
    for d in docs:
        print(d["title"][:30], d["pages"], d["by_source"], d["pdf"], d["pdf_ws"], d["txt"], d["seconds_total"])


if __name__ == "__main__":
    main()
