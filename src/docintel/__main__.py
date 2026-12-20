"""Command line: python -m docintel extract CONTRACT.pdf [...] [-o OUT_DIR]

Writes one <name>.json (ContractExtraction, schema/contract_extraction.schema.json) per input and prints one
line per document. Exit code: 0 all processed, 1 at least one document could not be processed, 2 bad usage.
Needs GEMINI_API_KEY in .env (free tier). Answers are cached, so a second run costs nothing.
Use only public or non-confidential contracts with the free tier: Google may use free-tier inputs.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .pipeline import IMAGE_READERS, Pipeline, PipelineConfig


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="docintel", description="Contract PDF -> validated JSON (15 CUAD fields).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("extract", help="extract fields from contract PDFs (or .txt files)")
    ex.add_argument("files", nargs="+", type=Path)
    ex.add_argument("-o", "--out", type=Path, default=Path("out"), help="output folder (default: ./out)")
    ex.add_argument("--image-pages", default=",".join(IMAGE_READERS),
                    help="readers for pages without a text layer, in order; 'none' to skip "
                         f"(default: {','.join(IMAGE_READERS)})")
    ex.add_argument("--no-repair", action="store_true", help="never make the correction call")
    ex.add_argument("--log", action="store_true", help="also write <name>.log.json with timings, calls and tokens")
    ex.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING, format="%(levelname)s %(message)s")

    readers = () if a.image_pages.strip().lower() == "none" else tuple(r.strip() for r in a.image_pages.split(",") if r.strip())
    bad = [r for r in readers if r not in IMAGE_READERS]
    if bad:
        ap.error(f"unknown image reader(s): {bad}; choose from {IMAGE_READERS}")
    missing = [f for f in a.files if not f.is_file()]
    if missing:
        ap.error(f"file(s) not found: {[str(m) for m in missing]}")

    pipe = Pipeline(PipelineConfig(image_pages=readers, repair=not a.no_repair))
    a.out.mkdir(parents=True, exist_ok=True)
    failed = 0
    for f in a.files:
        try:
            if f.suffix.lower() == ".pdf":
                res = pipe.extract_pdf(f)
            else:
                res = pipe.extract_text(f.read_text(errors="replace"), filename=f.name, source_bytes=f.read_bytes(),
                                        text_source="cuad_txt" if f.suffix.lower() == ".txt" else "ocr")
        except Exception as e:                                    # broken PDF etc.: report and go on
            failed += 1
            print(f"FAILED  {f.name}: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        (a.out / f"{f.stem}.json").write_text(res.to_json(indent=1))
        if a.log:
            (a.out / f"{f.stem}.log.json").write_text(json.dumps(res.log, indent=1, ensure_ascii=False, default=str))
        x = res.extraction
        found = sum(getattr(x.fields, k).status.value == "found" for k in type(x.fields).model_fields)
        if res.log["errors"]:
            failed += 1
        print(f"{x.review.status:12s} {f.name}  found {found} fields, {len(x.review.flags)} flags, "
              f"source {x.document.text_source}, {res.log['calls']} calls ({res.log['cached_calls']} cached)"
              + (f"  ERRORS: {res.log['errors']}" if res.log["errors"] else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
