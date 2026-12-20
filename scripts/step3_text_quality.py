"""Step 3, Part A: how much text do we lose before any AI is used?

Compares, on the same dev contracts and pages:
  native      text layer inside the PDF (pypdfium2)
  tesseract   OCR, Tesseract 5 (local, free)
  applevision OCR, macOS Vision framework via ocrmac (local, free)
OCR runs on three page images:
  clean    200 dpi grayscale render
  scan     simulated scan: 150 dpi, 1.5 deg tilt, blur, noise, JPEG q=40
  rotated  clean page turned 90 degrees (orientation not corrected here: that is Step 4)

Metrics (reference = native page text, which equals CUAD's TXT — see docs/02 §11):
  CER / WER per page, gold-span survival per contract (a CUAD gold span "survives" if
  rapidfuzz partial_ratio >= 90 against the extracted text), seconds per page, peak memory.

Output: data/interim/step3/pages.jsonl, spans.jsonl, text/<method>/<title>.txt, summary.json
Usage:  python scripts/step3_text_quality.py [--docs 12] [--workers 6]
"""

from __future__ import annotations

import argparse
import io
import json
import os
import random
import re
import resource
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ["PATH"] = "/opt/homebrew/bin:" + os.environ.get("PATH", "")

OUT = ROOT / "data/interim/step3"
VARIANTS = ("clean", "scan", "rotated")
ENGINES = ("tesseract", "applevision")
MAX_PAGES = 60
SEED = 3


def norm(s: str) -> str:
    s = s.replace("\xa0", " ").replace("\r", "\n")
    s = re.sub(r"-\n(?=\w)", "", s)        # join hyphenated line breaks
    return re.sub(r"\s+", " ", s).strip()


# ----------------------------------------------------------------------------- images
def render(pdf_path: str, idx: int, dpi: int):
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(pdf_path)
    try:
        return pdf[idx].render(scale=dpi / 72, grayscale=True).to_pil()
    finally:
        pdf.close()


def make_variant(pdf_path: str, idx: int, variant: str):
    from PIL import Image, ImageFilter
    import numpy as np
    if variant == "clean":
        return render(pdf_path, idx, 200)
    if variant == "rotated":
        return render(pdf_path, idx, 200).rotate(90, expand=True, fillcolor=255)
    img = render(pdf_path, idx, 150)                      # simulated scan
    rng = np.random.default_rng(idx)
    img = img.rotate(1.5, expand=True, fillcolor=255, resample=Image.BICUBIC)
    img = img.filter(ImageFilter.GaussianBlur(0.7))
    arr = np.asarray(img, dtype=np.float32)
    arr = arr * 0.85 + 25 + rng.normal(0, 10, arr.shape)  # lower contrast + noise
    img = Image.fromarray(np.clip(arr, 0, 255).astype("uint8"))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=40)
    return Image.open(io.BytesIO(buf.getvalue()))


def ocr(img, engine: str) -> str:
    if engine == "tesseract":
        import pytesseract
        return pytesseract.image_to_string(img)
    from ocrmac import ocrmac
    return "\n".join(t for t, _, _ in ocrmac.OCR(img, recognition_level="accurate").recognize())


def page_job(args):
    title, pdf_path, idx, variant, engine, ref = args
    from rapidfuzz.distance import Levenshtein
    t0 = time.perf_counter()
    img = make_variant(pdf_path, idx, variant)
    t1 = time.perf_counter()
    text = ocr(img, engine)
    t2 = time.perf_counter()
    r, h = norm(ref), norm(text)
    cer = Levenshtein.normalized_distance(r, h) if r else None
    wer = Levenshtein.normalized_distance(r.split(), h.split()) if r else None
    return {"title": title, "page": idx + 1, "variant": variant, "engine": engine,
            "render_s": round(t1 - t0, 3), "ocr_s": round(t2 - t1, 3),
            "ref_chars": len(r), "out_chars": len(h), "cer": cer, "wer": wer,
            "maxrss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20, 1),
            "text": text}


# ----------------------------------------------------------------------------- sample
def pick_sample(n_docs: int):
    from docintel.data.cuad import load_contracts
    split = json.loads((ROOT / "data/splits/dev_val_test.json").read_text())
    prof = json.loads((ROOT / "data/interim/pdf_profile.json").read_text())
    C = load_contracts()
    pool = [t for t in split["dev"] if t not in split["exclude_from_examples"]]
    pool.sort(key=lambda t: (prof[t]["pages"], t))
    q = len(pool) // 4
    quartiles = [pool[:q], pool[q:2 * q], pool[2 * q:3 * q], [t for t in pool[3 * q:] if prof[t]["pages"] <= MAX_PAGES]]
    rng = random.Random(SEED)
    per = n_docs // 4
    titles = [t for qs in quartiles for t in sorted(rng.sample(qs, per))]
    return C, prof, titles


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", type=int, default=12)
    ap.add_argument("--workers", type=int, default=6)
    a = ap.parse_args()

    import pypdfium2 as pdfium
    from rapidfuzz import fuzz

    C, prof, titles = pick_sample(a.docs)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "sample.json").write_text(json.dumps(titles, indent=1, ensure_ascii=False))
    print(f"sample: {len(titles)} dev contracts, {sum(prof[t]['pages'] for t in titles)} pages", flush=True)

    # native text per page (also timed)
    native: dict[str, list[str]] = {}
    native_s = 0.0
    for t in titles:
        t0 = time.perf_counter()
        pdf = pdfium.PdfDocument(str(C[t].pdf_path))
        native[t] = [pdf[i].get_textpage().get_text_range() for i in range(len(pdf))]
        pdf.close()
        native_s += time.perf_counter() - t0
    n_pages = sum(len(v) for v in native.values())

    jobs = [(t, str(C[t].pdf_path), i, v, e, native[t][i])
            for t in titles for i in range(len(native[t])) for v in VARIANTS for e in ENGINES]
    print(f"{len(jobs)} OCR jobs on {a.workers} workers", flush=True)
    results, t0 = [], time.time()
    with ProcessPoolExecutor(a.workers) as ex:
        for k, r in enumerate(ex.map(page_job, jobs, chunksize=4), 1):
            results.append(r)
            if k % 100 == 0:
                print(f"  {k}/{len(jobs)} ({time.time() - t0:.0f}s)", flush=True)
    wall = time.time() - t0

    # assemble per-document texts
    texts = {("native", "pdf"): {t: "\n".join(native[t]) for t in titles}}
    for v in VARIANTS:
        for e in ENGINES:
            pages = sorted((r for r in results if r["variant"] == v and r["engine"] == e), key=lambda r: (r["title"], r["page"]))
            texts[(e, v)] = {t: "\n".join(r["text"] for r in pages if r["title"] == t) for t in titles}
    for (e, v), d in texts.items():
        folder = OUT / "text" / f"{e}_{v}"
        folder.mkdir(parents=True, exist_ok=True)
        for t, s in d.items():
            (folder / f"{t}.txt").write_text(s, encoding="utf-8")

    # gold-span survival
    span_rows = []
    for (e, v), d in texts.items():
        for t in titles:
            doc = norm(d[t]).lower()
            spans = [s for vals in C[t].spans.values() for s in vals]
            ok = sum(fuzz.partial_ratio(norm(s.text).lower(), doc) >= 90 for s in spans)
            span_rows.append({"method": f"{e}_{v}", "title": t, "spans": len(spans), "survived": ok})

    with (OUT / "pages.jsonl").open("w") as f:
        for r in results:
            f.write(json.dumps({k: v for k, v in r.items() if k != "text"}) + "\n")
    with (OUT / "spans.jsonl").open("w") as f:
        for r in span_rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    summary = {"docs": len(titles), "pages": n_pages, "workers": a.workers, "ocr_wall_s": round(wall, 1),
               "native_s_per_page": round(native_s / n_pages, 4), "methods": {}}
    for (e, v) in texts:
        m = f"{e}_{v}"
        sr = [r for r in span_rows if r["method"] == m]
        rec = {"span_survival": round(sum(r["survived"] for r in sr) / sum(r["spans"] for r in sr), 4)}
        if e != "native":
            pr = [r for r in results if r["engine"] == e and r["variant"] == v and r["cer"] is not None]
            cers = sorted(r["cer"] for r in pr)
            rec.update(pages_scored=len(pr), cer_mean=round(sum(cers) / len(cers), 4),
                       cer_median=round(cers[len(cers) // 2], 4),
                       wer_mean=round(sum(r["wer"] for r in pr) / len(pr), 4),
                       ocr_s_per_page=round(sum(r["ocr_s"] for r in pr) / len(pr), 3),
                       peak_rss_mb=max(r["maxrss_mb"] for r in pr))
        summary["methods"][m] = rec
    (OUT / "summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
