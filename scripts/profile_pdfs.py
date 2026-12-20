"""Profile every CUAD PDF: pages, text layer, rotation, size.

A page "has text" if pypdf extracts >= MIN_CHARS non-space characters from it.
A document is "scanned" if fewer than half of its pages have text.
Output: data/interim/pdf_profile.json (one record per contract).

Usage: python scripts/profile_pdfs.py
"""

from __future__ import annotations

import json
import logging
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pypdf import PdfReader  # noqa: E402

from docintel.data.cuad import load_contracts  # noqa: E402

MIN_CHARS = 50
logging.getLogger("pypdf").setLevel(logging.ERROR)


def profile(path: Path) -> dict:
    rec: dict = {"bytes": path.stat().st_size}
    try:
        r = PdfReader(str(path))
        chars, rotations = [], []
        for page in r.pages:
            try:
                txt = page.extract_text() or ""
            except Exception:  # noqa: BLE001 - one bad page should not stop the profile
                txt = ""
            chars.append(sum(not c.isspace() for c in txt))
            rotations.append(int(page.get("/Rotate", 0) or 0) % 360)
        n = len(chars)
        with_text = sum(c >= MIN_CHARS for c in chars)
        rec.update(pages=n, pages_with_text=with_text, pdf_text_chars=sum(chars),
                   rotated_pages=sum(x != 0 for x in rotations),
                   scanned=with_text < n / 2, error=None)
    except Exception as e:  # noqa: BLE001
        rec.update(pages=None, pages_with_text=None, pdf_text_chars=None, rotated_pages=None,
                   scanned=None, error=f"{type(e).__name__}: {e}"[:200])
    return rec


def main() -> None:
    contracts = load_contracts()
    out, t0 = {}, time.time()
    for i, (title, c) in enumerate(sorted(contracts.items()), 1):
        rec = profile(c.pdf_path)
        rec["txt_chars"] = sum(not ch.isspace() for ch in c.text)
        out[title] = rec
        if i % 50 == 0:
            print(f"{i}/{len(contracts)} done ({time.time() - t0:.0f}s)", flush=True)
    dest = ROOT / "data/interim/pdf_profile.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(f"wrote {dest} in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
