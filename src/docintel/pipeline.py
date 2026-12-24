"""End-to-end pipeline (Step 11): contract PDF (or text) -> validated, evidence-backed ContractExtraction.

Stages and the step that decided each one:
  1. read      native PDF text per page; a page without a text layer is read from its image
               (Gemini, fallback Apple Vision, then Tesseract with orientation fix)        Steps 3-4
  2. clean     remove page numbers / footers, keep an offset map                            Step 4
  3. extract   ONE call, whole document, schema + few-shot prompt, basic glossary           Steps 5, 6, 9
  4. repair    one correction call only if the answer is unusable                           Step 8
  5. process   locate every quote in the original text, normalize values, add pages         Step 7
  6. verify    remove values the evidence does not state (native text) or only flag them
               (OCR / image text); flag text addressed to an AI                             Steps 8, 10
  7. build     full 41-field schema object + review status                                  Steps 1, 8

The configuration is the one frozen in Step 9 (docs/09 §8). Nothing here was tuned on the test set.
"""
from __future__ import annotations

import dataclasses
import hashlib
import io
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .glossary import context
from .llm import DEFAULT_MODEL, ROOT, Gemini, est_cost_usd
from .postprocess import Locator, process
from .preprocess import clean
from .prompts import FIELDS, PROMPT_VERSION, Example, instructions, parse_answer, response_schema
from .categories import BY_KEY
from .schema import VALUE_PY_TYPES, ContractExtraction, FieldResult, RunInfo, Status
from .validate import (REPAIR_VERSION, Issue, build_extraction, check_injection, check_structure, repair_message,
                       repairable, verify)

PIPELINE_VERSION = "step11-v1"
RESOURCES = Path(__file__).parent / "resources"
DEFAULT_CACHE = ROOT / "data/interim/pipeline/llm_cache.jsonl"
TRANSCRIBE_PROMPT = ("Transcribe all text on this page exactly as written, in reading order. "
                     "Do not correct, summarize or add anything. Output only the text, no markdown.")   # Step 3
IMAGE_READERS = ("gemini", "applevision", "tesseract")
NATIVE_SOURCES = ("native_pdf", "cuad_txt")
PDFIUM_LOCK = threading.Lock()                     # every pypdfium2 call in the process goes through this lock
# PDF text layers often use non-breaking / thin spaces between words. One-for-one replacement keeps every
# offset valid; without it the official scorer sees "Neither\xa0Party" as one word (found in Step 11).
SPACES = str.maketrans({c: " " for c in "\xa0\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000"})

log = logging.getLogger("docintel")


@dataclass(frozen=True)
class PipelineConfig:
    model: str = DEFAULT_MODEL
    strategy: str = "schema_few_shot"
    context: str = "basic"
    image_pages: tuple[str, ...] = IMAGE_READERS   # readers tried in order for pages without a text layer; () = skip
    min_page_chars: int = 20                       # fewer native characters -> the page counts as an image
    render_dpi: int = 200
    max_image_pages: int = 50                      # model/OCR reads per document (CUAD max: 16); later image pages
                                                   # are not read and the document is flagged (audit fix)
    repair: bool = True
    cache: Path | None = DEFAULT_CACHE              # None: no disk cache (API default)
    cache_version: str = "step9-v1"                # part of the cache key; "step9-v1" = same answers as the evaluation


@dataclass
class Page:
    number: int
    text: str
    source: str                                    # native | multimodal | ocr | blank | empty
    engine: str | None = None
    error: str | None = None
    usage: dict | None = None                      # model usage when the page was read from its image


@dataclass
class Result:
    extraction: ContractExtraction
    log: dict = field(default_factory=dict)

    def to_json(self, **kw) -> str:
        return self.extraction.model_dump_json(**kw)


def load_examples(path: Path = RESOURCES / "few_shot_examples.json") -> list[Example]:
    return [Example(**e) for e in json.loads(path.read_text())["examples"]]


class Pipeline:
    def __init__(self, cfg: PipelineConfig = PipelineConfig(), llm: Gemini | None = None):
        self.cfg = cfg
        self.llm = llm if llm is not None else Gemini(cfg.cache, cfg.model)
        self.base = instructions(cfg.strategy, load_examples() if "few_shot" in cfg.strategy else [])
        self.schema = response_schema(cfg.strategy)

    # ------------------------------------------------------------------ 1. read
    def read_pdf(self, data: bytes) -> list[Page]:
        import pypdfium2 as pdfium
        pages: list[Page | None] = []
        with PDFIUM_LOCK:                                  # PDFium is not thread-safe (crashed under load, Step 13)
            pdf = pdfium.PdfDocument(data)
        try:
            with PDFIUM_LOCK:
                for i in range(len(pdf)):
                    page = pdf[i]
                    tp = page.get_textpage()
                    text = tp.get_text_range().replace("\r\n", "\n").replace("\r", "\n").translate(SPACES)
                    tp.close()
                    page.close()
                    if len(text.strip()) >= self.cfg.min_page_chars or not self.cfg.image_pages:
                        pages.append(Page(i + 1, text, "native" if text.strip() else "empty"))
                    else:
                        pages.append(None)
            todo = [i for i, p in enumerate(pages) if p is None]
            for n, i in enumerate(todo):
                if n >= self.cfg.max_image_pages:
                    pages[i] = Page(i + 1, "", "empty", None, f"not read: limit of {self.cfg.max_image_pages} image pages")
                    continue
                with PDFIUM_LOCK:                          # one page image in memory at a time (audit fix:
                    page = pdf[i]                          # all images were rendered first, ~3.7 MB each)
                    img = page.render(scale=self.cfg.render_dpi / 72, grayscale=True).to_pil()
                    page.close()
                pages[i] = self._read_image(i + 1, img)    # model / OCR calls outside the lock
        finally:
            with PDFIUM_LOCK:
                pdf.close()
        return pages

    def _read_image(self, number: int, img) -> Page:
        errors, blank = [], 0                                     # blank: a reader worked and found no text
        for reader in self.cfg.image_pages:
            try:
                if reader == "gemini":
                    buf = io.BytesIO()
                    img.save(buf, "PNG")
                    r = self.llm.transcribe(self.cfg.cache_version, TRANSCRIBE_PROMPT, buf.getvalue(), meta={"page": number})
                    if not r.error and not (r.text or "").strip():
                        blank += 1
                        raise RuntimeError("no text")
                    if r.error:
                        raise RuntimeError(r.error)
                    return Page(number, r.text, "multimodal", "gemini", usage=_usage(r))
                if reader == "applevision":
                    from ocrmac import ocrmac                     # macOS only
                    text = "\n".join(t for t, _, _ in ocrmac.OCR(img, recognition_level="accurate").recognize())
                    if text.strip():
                        return Page(number, text, "ocr", "applevision")
                    blank += 1
                    raise RuntimeError("no text")
                if reader == "tesseract":
                    import pytesseract
                    try:                                          # orientation fix first (Step 4: on)
                        osd = pytesseract.image_to_osd(img, config="--psm 0")
                        rot = int(re.search(r"Rotate: (\d+)", osd).group(1))
                        if rot:
                            img = img.rotate(-rot, expand=True, fillcolor=255)
                    except Exception:                             # too little text to detect: read as is
                        pass
                    text = pytesseract.image_to_string(img)
                    if text.strip():
                        return Page(number, text, "ocr", "tesseract")
                    blank += 1
                    raise RuntimeError("no text")
                raise ValueError(f"unknown image reader {reader!r}")
            except Exception as e:                                # next reader
                errors.append(f"{reader}: {type(e).__name__}: {str(e)[:120]}")
        if errors and blank == len(errors):                       # every reader worked and agreed: a blank page
            return Page(number, "", "blank", None, None)
        return Page(number, "", "empty", None, "; ".join(errors) or "no image reader configured")

    # ------------------------------------------------------------------ public entry points
    def extract_pdf(self, pdf: str | Path | bytes, *, filename: str | None = None,
                    document_id: str | None = None) -> Result:
        t0 = time.perf_counter()
        data = Path(pdf).read_bytes() if not isinstance(pdf, (bytes, bytearray)) else bytes(pdf)
        filename = filename or (Path(pdf).name if not isinstance(pdf, (bytes, bytearray)) else "document.pdf")
        pages = self.read_pdf(data)
        text, starts = "", []
        for p in pages:
            if text:
                text += "\n\n"
            starts.append(len(text))
            text += p.text
        srcs = {p.source for p in pages if p.source not in ("empty", "blank")}
        text_source = "native_pdf" if srcs <= {"native"} else ("ocr" if "ocr" in srcs else "multimodal")
        res = self.extract_text(text, filename=filename, source_bytes=data, text_source=text_source,
                                page_starts=starts, page_count=len(pages), document_id=document_id,
                                read_issues=unread_pages(pages))
        res.log["read"] = {"pages": len(pages), "by_source": {s: sum(p.source == s for p in pages) for s in
                                                                ("native", "multimodal", "ocr", "blank", "empty")},
                           "page_errors": {p.number: p.error for p in pages if p.error}}
        img = [p.usage for p in pages if p.usage]
        res.log["image_calls"] = len(img)
        for u in img:                                              # page-image calls count too
            res.log["calls"] += 1
            res.log["cached_calls"] += u["cached"]
            res.log["input_tokens"] += u["in_tok"]
            res.log["output_tokens"] += u["out_tok"]
            _add_usage(res.log, u)
        res.log["est_cost_usd"] = est_cost_usd(self.cfg.model, res.log["input_tokens"], res.log["output_tokens"])
        res.log["seconds_total"] = round(time.perf_counter() - t0, 3)
        if not text.strip():
            log.warning("doc %s: no readable text", res.log["document_id"])   # never file names or text in logs
        return res

    def extract_text(self, text: str, *, filename: str, source_bytes: bytes | None = None,
                     text_source: str = "cuad_txt", page_starts: list[int] | None = None,
                     page_count: int | None = None, document_id: str | None = None,
                     read_issues: list[Issue] | None = None) -> Result:
        t0 = time.perf_counter()
        source_bytes = source_bytes if source_bytes is not None else text.encode()
        document_id = document_id or hashlib.sha256(source_bytes).hexdigest()[:16]
        lg: dict = {"document_id": document_id, "pipeline_version": PIPELINE_VERSION, "text_source": text_source,
                    "calls": 0, "cached_calls": 0, "input_tokens": 0, "output_tokens": 0, "llm_seconds": 0.0,
                    "attempts": 0, "retries": 0, "retry_errors": [], "llm_wall_seconds": 0.0,
                    "repaired": False, "errors": []}
        cl = clean(text)
        ctx = context(self.cfg.context, cl.text)
        system = self.base + ("\n\n" + ctx if ctx else "")
        issues: list[Issue] = list(read_issues or [])
        raw = None
        if not cl.text.strip():
            lg["errors"].append("no readable text")
        else:
            r = self._call(lg, self.cfg.cache_version, system, cl.text, document_id)
            if r.error:
                lg["errors"].append(f"extraction call failed: {r.error[:600]}")   # keep the quotaId Google adds at the end
            else:
                raw = r.data
                struct = check_structure(raw)
                todo = repairable(struct)
                if todo and self.cfg.repair:                       # Step 8: unusable answers only, one try
                    r2 = self._call(lg, REPAIR_VERSION, system, repair_message(cl.text, raw, todo), document_id)
                    if not r2.error and len(repairable(check_structure(r2.data))) < len(todo):
                        raw, struct, lg["repaired"] = r2.data, check_structure(r2.data), True
                issues += struct
                if not isinstance(raw, dict):                      # audit fix: a JSON list/string crashed here
                    lg["errors"].append("model answer is not a JSON object")
                    raw = None

        t1 = time.perf_counter()
        if raw is None:                                            # nothing usable: say so, never guess
            fields = {k: _not_processed(k, lg["errors"][-1] if lg["errors"] else "not processed") for k in FIELDS}
        else:
            loc = Locator(text, cl, page_starts)
            fields, merged = process([parse_answer(raw, resolve=False)], loc, "prefer_first")
            for i in issues:                   # audit fix: a field the answer left out (or gave a bad status) was
                if i.code in ("missing_field", "bad_status") and i.field in fields:   # reported as not_found
                    fields[i.field] = _not_processed(i.field, f"model answer: {i.message}")
            mode = "remove" if text_source in NATIVE_SOURCES else "flag"     # Step 10 §8
            v = verify(fields, text, {k: m.unlocated_quotes for k, m in merged.items()}, mode=mode)
            fields = v.fields
            issues += v.issues
            lg["verify_mode"] = mode
        issues += check_injection(text)
        run = RunInfo(pipeline_version=PIPELINE_VERSION, model=self.cfg.model, prompt_version=PROMPT_VERSION,
                      context_config=self.cfg.context, created_at=_now())
        ext = build_extraction(fields, issues, document_id=document_id, source_filename=filename,
                               source_bytes=source_bytes, text=text, text_source=text_source, run=run,
                               page_count=page_count)
        lg.update(local_seconds=round(time.perf_counter() - t1 + (t1 - t0 - lg["llm_seconds"]), 3),
                  review=ext.review.status, flags=len(ext.review.flags),
                  issues={i.code: sum(j.code == i.code for j in issues) for i in issues},
                  schema_issues=sum(i.layer == "structure" for i in issues),       # answer broke the schema
                  unsupported_values=sum(i.layer == "fact" for i in issues),       # value not stated by its quote
                  flags_by_code={c: sum(f.code.value == c for f in ext.review.flags)
                                 for c in sorted({f.code.value for f in ext.review.flags})},
                  est_cost_usd=est_cost_usd(self.cfg.model, lg["input_tokens"], lg["output_tokens"]))
        log.info("doc %s: %s, %d flags, %d calls (%d cached)", document_id, ext.review.status, len(ext.review.flags),
                 lg["calls"], lg["cached_calls"])
        return Result(ext, lg)

    def _call(self, lg: dict, version: str, system: str, user: str, document_id: str):
        r = self.llm.generate(version, system, user, self.schema, meta={"document_id": document_id})
        lg["calls"] += 1
        lg["cached_calls"] += r.cached
        lg["input_tokens"] += r.in_tok
        lg["output_tokens"] += r.out_tok
        lg["llm_seconds"] = round(lg["llm_seconds"] + r.seconds, 3)
        _add_usage(lg, _usage(r))
        return r


def unread_pages(pages: list[Page]) -> list[Issue]:
    """Audit fix: a page that gave no text (all image readers failed, quota, or image reading switched off)
    used to be dropped silently, and the contract could still be "accepted". Now it is a document-level
    review flag that names the pages. "blank" pages (every image reader worked and found no text; 7 pages in
    3 of 102 validation PDFs) are not flagged; a page is flagged when a reader failed or none was allowed."""
    bad = [p.number for p in pages if p.source == "empty"]
    if not bad:
        return []
    shown = ", ".join(map(str, bad[:20])) + (" …" if len(bad) > 20 else "")
    return [Issue("document", "read", "unreadable_pages",
                  f"{len(bad)} of {len(pages)} page(s) gave no text and were not analysed: page {shown}")]


def _usage(r) -> dict:
    return {"cached": bool(r.cached), "in_tok": r.in_tok, "out_tok": r.out_tok, "attempts": r.attempts,
            "wall_seconds": r.wall_seconds, "retry_errors": list(r.retry_errors)}


def _add_usage(lg: dict, u: dict):
    lg["attempts"] += u["attempts"]
    lg["retries"] += max(0, u["attempts"] - 1)
    lg["retry_errors"] += u["retry_errors"]
    lg["llm_wall_seconds"] = round(lg["llm_wall_seconds"] + u["wall_seconds"], 3)


def _not_processed(key: str, why: str) -> FieldResult:
    return FieldResult[VALUE_PY_TYPES[BY_KEY[key].value_type]](status=Status.NOT_PROCESSED,
                                                              note=f"not processed: {why}"[:300])


def _now():
    import datetime as dt
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def with_overrides(cfg: PipelineConfig, **kw) -> PipelineConfig:
    return dataclasses.replace(cfg, **{k: v for k, v in kw.items() if v is not None})
