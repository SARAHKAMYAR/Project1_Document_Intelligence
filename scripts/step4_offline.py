"""Step 4, offline part (no LLM): cleaning, page mapping and chunk-boundary loss on dev contracts.

Output: reports/step4_offline.json
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.chunking import CHARS_PER_TOKEN, chunk, section_units  # noqa: E402
from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.evaluation.spans import official_jaccard  # noqa: E402
from docintel.preprocess import clean, page_starts  # noqa: E402

SIZES = (1000, 2000, 4000, 8000)
OVERLAP_SHARE = 0.10


def q(a, p):
    a = sorted(a)
    return a[int(p * (len(a) - 1))]


def main() -> None:
    import pypdfium2 as pdfium
    C = load_contracts()
    split = json.loads((ROOT / "data/splits/dev_val_test.json").read_text())
    dev = split["dev"]
    rep: dict = {"contracts": len(dev)}

    # ------------------------------------------------------------- 1. cleaning
    t0 = time.time()
    cleaned = {t: clean(C[t].text) for t in dev}
    orig_chars = sum(C[t].n_chars for t in dev)
    rules: dict[str, int] = {}
    for c in cleaned.values():
        for k, v in c.rules.items():
            rules[k] = rules.get(k, 0) + v
    touched, jac = 0, []
    for t in dev:
        cl = cleaned[t]
        for vals in C[t].spans.values():
            for s in vals:
                a, b = cl.to_clean(s.start), cl.to_clean(s.end)
                new = cl.text[a:b]
                if " ".join(new.split()) != " ".join(s.text.split()):
                    touched += 1
                    jac.append(official_jaccard(s.text, new))
    n_spans = sum(len(v) for t in dev for v in C[t].spans.values())
    rep["cleaning"] = {
        "seconds": round(time.time() - t0, 1),
        "chars_removed_share": round(sum(c.removed_chars for c in cleaned.values()) / orig_chars, 4),
        "rules_applied": rules,
        "gold_spans": n_spans,
        "gold_spans_changed_beyond_whitespace": touched,
        "changed_spans_min_jaccard": round(min(jac), 3) if jac else None,
        "changed_spans_below_0_5": sum(j < 0.5 for j in jac),
    }
    print(json.dumps(rep["cleaning"], indent=1), flush=True)

    # ------------------------------------------------------------- 2. page mapping
    found = total = ordered_docs = 0
    for t in dev:
        pdf = pdfium.PdfDocument(str(C[t].pdf_path))
        pages = [pdf[i].get_textpage().get_text_range() for i in range(len(pdf))]
        pdf.close()
        st = page_starts(C[t].text, pages)
        textful = [s for s, p in zip(st, pages) if sum(ch.isalnum() for ch in p) >= 12]
        total += len(textful)
        found += sum(s is not None for s in textful)
        k = [s for s in st if s is not None]
        ordered_docs += k == sorted(k)
    rep["page_mapping"] = {"pages_with_text": total, "pages_located": found,
                           "located_share": round(found / total, 4), "docs_in_reading_order": ordered_docs}
    print(json.dumps(rep["page_mapping"], indent=1), flush=True)

    # ------------------------------------------------------------- 3. structure
    n_sec = [len(section_units(cleaned[t].text)) for t in dev]
    rep["structure"] = {"docs_with_3plus_sections": sum(n >= 3 for n in n_sec),
                        "sections_per_doc_median": q(n_sec, .5)}
    toks = [len(cleaned[t].text) / CHARS_PER_TOKEN for t in dev]
    rep["tokens"] = {"median": round(q(toks, .5)), "p90": round(q(toks, .9)), "max": round(max(toks)),
                     "docs_over": {str(s): sum(x > s for x in toks) for s in SIZES}}

    # ------------------------------------------------------------- 4. chunk boundary loss
    grid = []
    configs = [("full", 0, 0)] + [(s, n, o) for s in ("fixed", "paragraph", "section") for n in SIZES
                                   for o in (0, int(n * OVERLAP_SHARE))]
    for strat, size, ov in configs:
        n_chunks = cut = too_long = 0
        chunk_chars = 0
        for t in dev:
            cl = cleaned[t]
            ch = chunk(cl.text, strat, size, ov)
            n_chunks += len(ch)
            chunk_chars += sum(c.end - c.start for c in ch)
            for vals in C[t].spans.values():
                for s in vals:
                    a, b = cl.to_clean(s.start), cl.to_clean(s.end)
                    if strat != "full" and (b - a) > size * CHARS_PER_TOKEN:
                        too_long += 1
                    if not any(c.start <= a and b <= c.end for c in ch):
                        cut += 1
        clean_chars = sum(len(cleaned[t].text) for t in dev)
        row = {"strategy": strat, "size": size, "overlap": ov,
               "chunks_per_doc": round(n_chunks / len(dev), 2),
               "text_tokens_vs_full": round(chunk_chars / clean_chars, 3),
               "spans_cut": cut, "spans_cut_share": round(cut / n_spans, 4), "spans_longer_than_chunk": too_long}
        grid.append(row)
        print(row, flush=True)
    rep["chunking"] = grid

    out = ROOT / "reports/step4_offline.json"
    out.write_text(json.dumps(rep, indent=1))
    print("wrote", out)


if __name__ == "__main__":
    main()
