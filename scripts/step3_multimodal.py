"""Step 3, Part B: does a multimodal model (Gemini) read page images better than OCR?

Same dev contracts as Part A (data/interim/step3/sample.json). We pick pages that hold
CUAD gold clauses, render them as clean / scan / rotated images (same functions as Part A),
and transcribe each image with:
  tesseract, applevision            (local OCR, re-run here per page)
  gemini-3.8-flash, gemini-3.5-flash-lite   (Gemini API, free tier, temperature 0)

Every Gemini answer is cached in data/interim/step3/gemini_cache.jsonl, so a re-run (for
example after a free-tier rate-limit stop) only calls the API for missing pages.

Metrics per page, reference = native PDF text of that page:
  CER, WER, gold spans kept (fuzzy >= 90), "unsupported words" = share of output words that
  appear nowhere in the reference page (catches invented text as well as misreads),
  seconds per page, tokens per page, and what the call would cost on the paid tier.

Usage: python scripts/step3_multimodal.py [--pages 30] [--workers 3]
"""

from __future__ import annotations

import argparse
import io
import json
import os
import random
import re
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from step3_text_quality import OUT, VARIANTS, make_variant, norm, ocr  # noqa: E402

SEED = 7
CACHE = OUT / "gemini_cache.jsonl"
PROMPT = ("Transcribe all text on this page exactly as written, in reading order. "
          "Do not correct, summarize or add anything. Output only the text, no markdown.")
# Paid-tier list prices, USD per 1M tokens, read from ai.google.dev/gemini-api/docs/pricing on 2026-12-11.
MODELS = {
    "gemini-3.8-flash": {"thinking": "low", "in": 0.75, "out": 3.75},
    "gemini-3.5-flash-lite": {"thinking": "minimal", "in": 0.30, "out": 2.50},
}
_lock = threading.Lock()
_render_lock = threading.Lock()  # PDFium is not thread-safe


def clean_md(s: str) -> str:
    s = re.sub(r"^\s*#+\s*", "", s, flags=re.M)
    return s.replace("**", "").replace("__", "")


def words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", s.lower())


# ----------------------------------------------------------------------------- page sample
def pick_pages(n_pages: int):
    import pypdfium2 as pdfium
    from rapidfuzz import fuzz
    from docintel.data.cuad import load_contracts
    C = load_contracts()
    titles = json.loads((OUT / "sample.json").read_text())
    cand = []  # (title, page_idx, native_text, [span texts on this page])
    for t in titles:
        pdf = pdfium.PdfDocument(str(C[t].pdf_path))
        pages = [pdf[i].get_textpage().get_text_range() for i in range(len(pdf))]
        pdf.close()
        normed = [norm(p).lower() for p in pages]
        on_page: dict[int, list[str]] = {}
        for vals in C[t].spans.values():
            for s in vals:
                st = norm(s.text).lower()
                scores = [fuzz.partial_ratio(st, p) if len(st) <= len(p) else 0 for p in normed]
                best = max(range(len(pages)), key=scores.__getitem__)
                if scores[best] >= 90:           # spans crossing a page break are skipped
                    on_page.setdefault(best, []).append(s.text)
        for i, sp in on_page.items():
            cand.append((t, i, pages[i], sp))
    rng = random.Random(SEED)
    by_doc: dict[str, list] = {}
    for c in cand:
        by_doc.setdefault(c[0], []).append(c)
    picked = []
    while len(picked) < n_pages and any(by_doc.values()):  # round-robin over contracts
        for t in sorted(by_doc):
            if by_doc[t] and len(picked) < n_pages:
                picked.append(by_doc[t].pop(rng.randrange(len(by_doc[t]))))
    return C, picked


# ----------------------------------------------------------------------------- engines
def ocr_job(args):
    pdf_path, idx, variant, engine = args
    img = make_variant(pdf_path, idx, variant)
    t0 = time.perf_counter()
    text = ocr(img, engine)
    return {"text": text, "seconds": time.perf_counter() - t0}


def load_cache() -> dict:
    out = {}
    if CACHE.exists():
        for line in CACHE.read_text().splitlines():
            r = json.loads(line)
            if r.get("error") is None:
                out[(r["model"], r["title"], r["page"], r["variant"])] = r
    return out


def gemini_call(client, model: str, title: str, pdf_path: str, idx: int, variant: str) -> dict:
    from google.genai import types
    from google.genai.errors import ClientError, ServerError
    with _render_lock:
        img = make_variant(pdf_path, idx, variant)
        buf = io.BytesIO()
        img.save(buf, "PNG")
    cfg = types.GenerateContentConfig(
        temperature=0, thinking_config=types.ThinkingConfig(thinking_level=MODELS[model]["thinking"]))
    rec = {"model": model, "title": title, "page": idx + 1, "variant": variant}
    for attempt in range(6):
        t0 = time.perf_counter()
        try:
            r = client.models.generate_content(
                model=model, config=cfg,
                contents=[types.Part.from_bytes(data=buf.getvalue(), mime_type="image/png"), PROMPT])
            u = r.usage_metadata
            rec.update(text=r.text or "", seconds=round(time.perf_counter() - t0, 2),
                       finish=str(r.candidates[0].finish_reason) if r.candidates else None,
                       in_tok=u.prompt_token_count or 0, out_tok=(u.candidates_token_count or 0),
                       think_tok=(u.thoughts_token_count or 0), error=None, attempts=attempt + 1)
            break
        except (ClientError, ServerError) as e:
            code = getattr(e, "code", None)
            rec.update(error=f"{code}: {str(e)[:200]}", attempts=attempt + 1)
            if code == 429 and "per day" in str(e).lower():
                break                                   # daily quota gone: stop, keep cache
            time.sleep(min(90, 10 * 2 ** attempt))
    with _lock, CACHE.open("a") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


# ----------------------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=30)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--no-calls", action="store_true",
                    help="rebuild the report from cache only (pages missing from the cache stay missing)")
    a = ap.parse_args()

    from dotenv import load_dotenv
    from google import genai
    from rapidfuzz import fuzz
    from rapidfuzz.distance import Levenshtein
    load_dotenv(ROOT / ".env")

    C, pages = pick_pages(a.pages)
    print(f"{len(pages)} pages from {len({p[0] for p in pages})} contracts, "
          f"{sum(len(p[3]) for p in pages)} gold spans", flush=True)

    # local OCR
    jobs = [(str(C[t].pdf_path), i, v, e) for t, i, _, _ in pages for v in VARIANTS for e in ("tesseract", "applevision")]
    with ProcessPoolExecutor(6) as ex:
        ocr_out = list(ex.map(ocr_job, jobs))
    outputs = {}
    for (pdf_path, i, v, e), r in zip(jobs, ocr_out):
        t = next(p[0] for p in pages if str(C[p[0]].pdf_path) == pdf_path)
        outputs[(e, t, i + 1, v)] = r

    # Gemini (cached)
    cache = load_cache()
    client = None if a.no_calls else genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    todo = [(m, t, i, v) for m in MODELS for t, i, _, _ in pages for v in VARIANTS if (m, t, i + 1, v) not in cache]
    if a.no_calls:
        print(f"--no-calls: {len(todo)} uncached pages skipped", flush=True)
        todo = []
    print(f"Gemini calls needed: {len(todo)} (cached: {len(cache)})", flush=True)
    done = 0
    with ThreadPoolExecutor(a.workers) as ex:
        futs = [ex.submit(gemini_call, client, m, t, str(C[t].pdf_path), i, v) for m, t, i, v in todo]
        for f in futs:
            r = f.result()
            done += 1
            if r.get("error"):
                print(f"  ERROR {r['model']} {r['title'][:30]} p{r['page']} {r['variant']}: {r['error'][:120]}", flush=True)
            if done % 20 == 0:
                print(f"  {done}/{len(todo)}", flush=True)
    cache = load_cache()
    for k, r in cache.items():
        outputs[k] = r

    # score
    rows = []
    for t, i, ref, spans in pages:
        R = norm(ref)
        ref_words = set(words(R))
        for (eng, tt, pg, v), r in outputs.items():
            if tt != t or pg != i + 1:
                continue
            H = norm(clean_md(r["text"]))
            hw = words(H)
            low = H.lower()
            rows.append({
                "engine": eng, "variant": v, "title": t, "page": pg,
                "cer": Levenshtein.normalized_distance(R, H), "wer": Levenshtein.normalized_distance(R.split(), H.split()),
                "spans": len(spans), "kept": sum(fuzz.partial_ratio(norm(s).lower(), low) >= 90 for s in spans),
                "unsupported": (sum(w not in ref_words for w in hw) / len(hw)) if hw else 0.0,
                "seconds": r["seconds"], "in_tok": r.get("in_tok"), "out_tok": r.get("out_tok"),
                "think_tok": r.get("think_tok"), "finish": r.get("finish"),
            })
    with (OUT / "multimodal_pages.jsonl").open("w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    n_expected = len(pages)
    summary = {"pages": len(pages), "contracts": len({p[0] for p in pages}),
               "gold_spans": sum(len(p[3]) for p in pages), "results": {}}
    for eng in ("tesseract", "applevision", *MODELS):
        for v in VARIANTS:
            rr = [r for r in rows if r["engine"] == eng and r["variant"] == v]
            if not rr:
                continue
            cer = sorted(r["cer"] for r in rr)
            rec = {"pages_done": len(rr), "complete": len(rr) == n_expected,
                   "cer_mean": round(sum(cer) / len(cer), 4), "cer_median": round(cer[len(cer) // 2], 4),
                   "wer_mean": round(sum(r["wer"] for r in rr) / len(rr), 4),
                   "spans_kept": round(sum(r["kept"] for r in rr) / sum(r["spans"] for r in rr), 4),
                   "unsupported_words": round(sum(r["unsupported"] for r in rr) / len(rr), 4),
                   "s_per_page": round(sum(r["seconds"] for r in rr) / len(rr), 2)}
            if eng in MODELS:
                p = MODELS[eng]
                tin = sum(r["in_tok"] for r in rr) / len(rr)
                tout = sum(r["out_tok"] + r["think_tok"] for r in rr) / len(rr)
                rec.update(in_tok_per_page=round(tin), out_tok_per_page=round(tout),
                           paid_usd_per_1000_pages=round((tin * p["in"] + tout * p["out"]) / 1e6 * 1000, 2),
                           not_stop=sum(1 for r in rr if r["finish"] and "STOP" not in r["finish"]))
            summary["results"][f"{eng}_{v}"] = rec
    (OUT / "multimodal_summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
