"""Step 4, image side (OCR fallback path only): orientation correction and scan enhancement.

Same 30 dev pages as Step 3 Part B.
  1. Orientation: Tesseract OSD on each page turned 0/90/180/270 degrees -> accuracy, seconds.
  2. Fix + read: rotated pages, corrected with OSD, then OCR -> gold spans kept vs no fix.
  3. Enhancement on simulated scans: binarize (autocontrast + median + Otsu threshold),
     contrast (autocontrast only), contrast_upscale (autocontrast + 2x Lanczos), then OCR -> CER / spans kept, with vs without enhancement.
Output: reports/step4_images.json
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
os.environ["PATH"] = "/opt/homebrew/bin:" + os.environ.get("PATH", "")

from step3_multimodal import pick_pages  # noqa: E402
from step3_text_quality import make_variant, norm, ocr  # noqa: E402

ENGINES = ("tesseract", "applevision")


def detect_rotation(img) -> tuple[int | None, float]:
    """Degrees to rotate (counter-clockwise, PIL convention) to make the page upright."""
    import pytesseract
    try:
        osd = pytesseract.image_to_osd(img, config="--psm 0")
    except pytesseract.TesseractError:
        return None, 0.0
    rot = int(re.search(r"Rotate: (\d+)", osd).group(1))
    conf = float(re.search(r"Orientation confidence: ([\d.]+)", osd).group(1))
    return rot, conf


ENHANCE = ("binarize", "contrast", "contrast_upscale")


def enhance(img, mode: str = "binarize"):
    from PIL import Image, ImageFilter, ImageOps
    import numpy as np
    if mode == "contrast":
        return ImageOps.autocontrast(img.convert("L"), cutoff=1)
    if mode == "contrast_upscale":
        g = ImageOps.autocontrast(img.convert("L"), cutoff=1)
        return g.resize((g.width * 2, g.height * 2), Image.LANCZOS)
    g = ImageOps.autocontrast(img.convert("L"), cutoff=1).filter(ImageFilter.MedianFilter(3))
    a = np.asarray(g)
    hist = np.bincount(a.ravel(), minlength=256).astype(float)          # Otsu threshold
    w = np.cumsum(hist); m = np.cumsum(hist * np.arange(256))
    between = (m[-1] * w - m * w[-1]) ** 2 / np.maximum(w * (w[-1] - w), 1)
    t = int(np.argmax(between))
    return Image.fromarray(((a > t) * 255).astype("uint8"))


def job(args):
    kind, pdf_path, idx, angle, engine, mode = args
    out = {"kind": kind, "pdf": pdf_path, "idx": idx, "angle": angle, "engine": engine, "mode": mode}
    if kind == "osd":
        img = make_variant(pdf_path, idx, "clean").rotate(angle, expand=True, fillcolor=255)
        t0 = time.perf_counter()
        rot, conf = detect_rotation(img)
        out.update(rot=rot, conf=conf, seconds=time.perf_counter() - t0)
    elif kind == "fix":
        img = make_variant(pdf_path, idx, "rotated")              # turned 90 deg in Step 3
        t0 = time.perf_counter()
        rot, _ = detect_rotation(img)
        if rot:
            img = img.rotate(-rot, expand=True, fillcolor=255)     # tesseract 'Rotate' is clockwise
        out.update(rot=rot, text=ocr(img, engine), seconds=time.perf_counter() - t0)
    elif kind == "enh":
        img = enhance(make_variant(pdf_path, idx, "scan"), mode)
        t0 = time.perf_counter()
        out.update(text=ocr(img, engine), seconds=time.perf_counter() - t0)
    return out


def main() -> None:
    from rapidfuzz import fuzz
    from rapidfuzz.distance import Levenshtein
    C, pages = pick_pages(30)
    info = {(str(C[t].pdf_path), i): (ref, spans) for t, i, ref, spans in pages}
    jobs = [("osd", p, i, a, None, None) for p, i in info for a in (0, 90, 180, 270)]
    jobs += [("fix", p, i, 0, e, None) for p, i in info for e in ENGINES]
    jobs += [("enh", p, i, 0, e, m) for p, i in info for e in ENGINES for m in ENHANCE]
    with ProcessPoolExecutor(6) as ex:
        res = list(ex.map(job, jobs, chunksize=2))

    rep: dict = {"pages": len(info)}
    osd = [r for r in res if r["kind"] == "osd"]
    # page rotated by +a (counter-clockwise) needs a clockwise turn of a -> tesseract says Rotate: a
    ok = [r["rot"] == r["angle"] for r in osd]
    rep["orientation"] = {
        "checks": len(osd), "correct": sum(ok), "failed_no_answer": sum(r["rot"] is None for r in osd),
        "accuracy": round(sum(ok) / len(osd), 4),
        "by_angle": {a: sum(o for o, r in zip(ok, osd) if r["angle"] == a) for a in (0, 90, 180, 270)},
        "seconds_per_page": round(sum(r["seconds"] for r in osd) / len(osd), 3)}

    def score(rows):
        cer, kept, n = [], 0, 0
        for r in rows:
            ref, spans = info[(r["pdf"], r["idx"])]
            h = norm(r["text"])
            cer.append(Levenshtein.normalized_distance(norm(ref), h))
            kept += sum(fuzz.partial_ratio(norm(s).lower(), h.lower()) >= 90 for s in spans)
            n += len(spans)
        return {"cer_mean": round(sum(cer) / len(cer), 4), "spans_kept": round(kept / n, 4),
                "s_per_page": round(sum(r["seconds"] for r in rows) / len(rows), 2)}

    for e in ENGINES:
        rep[f"fix_{e}"] = score([r for r in res if r["kind"] == "fix" and r["engine"] == e])
        for m in ENHANCE:
            rep[f"enh_{m}_{e}"] = score([r for r in res if r["kind"] == "enh" and r["engine"] == e and r["mode"] == m])
    # baselines from Step 3 Part B (same pages, same images, no fix / no enhancement)
    base = json.loads((ROOT / "data/interim/step3/multimodal_summary.json").read_text())["results"]
    rep["baseline_step3"] = {k: {"cer_mean": v["cer_mean"], "spans_kept": v["spans_kept"]}
                             for k, v in base.items() if k.split("_")[0] in ENGINES and k.split("_")[1] in ("rotated", "scan")}
    (ROOT / "reports/step4_images.json").write_text(json.dumps(rep, indent=1))
    print(json.dumps(rep, indent=1))


if __name__ == "__main__":
    main()
