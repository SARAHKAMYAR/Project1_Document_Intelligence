"""HTTP API (Step 12): POST a contract, get the validated ContractExtraction JSON back.

Run:  PYTHONPATH=src uvicorn docintel.api:app --host 127.0.0.1 --port 8000
      (container: see Dockerfile)

Settings (environment variables):
  DOCINTEL_API_KEYS      comma-separated client keys; requests need header "X-API-Key". Required unless
  DOCINTEL_AUTH=off      (local development only; the server then logs a warning at start).
  DOCINTEL_MAX_MB        upload limit, default 20 (largest CUAD PDF: 3.5 MB)
  DOCINTEL_MAX_PAGES     page limit, default 300 (largest CUAD PDF: 154 pages)
  DOCINTEL_MAX_PARALLEL  documents processed at the same time, default 2 (free-tier per-minute limits)
  DOCINTEL_WAIT_SECONDS  how long a request waits for a free slot before 503, default 30
  DOCINTEL_CACHE         path of an answer cache; unset = no cache, nothing written to disk
  GEMINI_API_KEY         model key (from the environment or .env; never logged, never returned)

Storage policy (docs/12_api.md §4): the uploaded file and the extracted text live only in memory for the
duration of the request; nothing is written to disk unless DOCINTEL_CACHE is set; logs hold no contract text
and no file names, only a hash prefix, sizes, timings, counts and status codes.
Audit fix (2026-12): Starlette reads the whole multipart body before any endpoint code runs and writes parts
over 1 MB to a temporary file on disk. UploadGuard now checks the key and the size on the headers and on the
byte stream BEFORE the body is read, and uploads stay in memory (spool limit raised to the upload limit).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, Header, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.formparsers import MultiPartParser

from .llm import DEFAULT_MODEL
from .monitoring import Metrics, alerts, prometheus
from .pipeline import PDFIUM_LOCK, PIPELINE_VERSION, Pipeline, PipelineConfig
from .schema import ContractExtraction

API_VERSION = "1.0.0"
QUOTA_COOLDOWN = 900            # after a daily-quota error, try the model again at most every 15 min
USAGE_FIELDS = ("calls", "cached_calls", "image_calls", "attempts", "retries", "retry_errors", "input_tokens",
                "output_tokens", "llm_wall_seconds", "est_cost_usd", "repaired")
DATA_NOTICE = ("Free-tier Gemini: Google may use inputs to improve its products. "
               "Send only public or non-confidential contracts, or configure a paid-tier key.")

log = logging.getLogger("docintel.api")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict | None = None, detail: str | None = None):
        self.status, self.code, self.message, self.headers = status, code, message, headers or {}
        self.detail = detail          # server log only (e.g. which quota); never document text


def _env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


MULTIPART_OVERHEAD = 64 * 1024   # form boundaries and part headers on top of the file itself
MIN_KEY_LENGTH = 16
PLACEHOLDER_KEYS = {"change-me", "changeme", "your-key", "secret", "password", "test", "api-key"}


class Service:
    """Holds settings, the pipeline and the concurrency limit. One per app."""

    def __init__(self, pipeline: Pipeline | None = None):
        self.keys = [k.strip() for k in os.environ.get("DOCINTEL_API_KEYS", "").split(",") if k.strip()]
        self.auth = os.environ.get("DOCINTEL_AUTH", "on").lower() != "off"
        if self.auth and not self.keys:
            raise RuntimeError("set DOCINTEL_API_KEYS (or DOCINTEL_AUTH=off for local development)")
        weak = [k for k in self.keys if len(k) < MIN_KEY_LENGTH or k.lower() in PLACEHOLDER_KEYS]
        if self.auth and weak:
            raise RuntimeError(f"DOCINTEL_API_KEYS: every key needs at least {MIN_KEY_LENGTH} characters and must not "
                               "be an example value; make one with: openssl rand -hex 16")
        if not self.auth:
            log.warning("authentication is OFF - local development only")
        self.max_bytes = _env_int("DOCINTEL_MAX_MB", 20) * 1024 * 1024
        self.max_pages = _env_int("DOCINTEL_MAX_PAGES", 300)
        self.wait = _env_int("DOCINTEL_WAIT_SECONDS", 30)
        self.slots = threading.BoundedSemaphore(_env_int("DOCINTEL_MAX_PARALLEL", 2))
        cache = os.environ.get("DOCINTEL_CACHE")
        self.pipeline = pipeline or Pipeline(PipelineConfig(cache=Path(cache) if cache else None))
        self.quota_hit_at: float | None = None
        self.started = time.time()
        self.counts = {"requests": 0, "ok": 0, "rejected": 0, "failed": 0}
        self.metrics = Metrics()
        self._lock = threading.Lock()
        # keep uploads in memory: the body is capped by UploadGuard, so this bounds memory, not disk
        MultiPartParser.spool_max_size = max(MultiPartParser.spool_max_size, self.max_bytes + MULTIPART_OVERHEAD)

    def count(self, kind: str):
        with self._lock:
            self.counts[kind] += 1

    def key_ok(self, key: str | None) -> bool:
        return not self.auth or (bool(key) and any(hmac.compare_digest(key, k) for k in self.keys))

    def reject(self, event: str, status: int, code: str, **extra):
        """Count and log a request refused before the pipeline ran (never the key, never document text)."""
        if event == "extract":                                    # only extract requests are counted
            self.count("requests")
            self.count("rejected")
        rec = {**({"request_id": extra.pop("request_id")} if extra.get("request_id") else {}),
               "event": event, "status": status, "error": code, **extra}
        self.metrics.record(rec)
        log.info(json.dumps(rec))


class _TooLarge(Exception):
    pass


async def _send_error(send, status: int, code: str, message: str, rid: str, headers: dict | None = None):
    body = json.dumps({"error": {"code": code, "message": message}, "request_id": rid}).encode()
    hdrs = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
            (b"x-request-id", rid.encode()), (b"connection", b"close")]
    hdrs += [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    await send({"type": "http.response.start", "status": status, "headers": hdrs})
    await send({"type": "http.response.body", "body": body})


def _setup_logging():
    """uvicorn configures only its own loggers; without this the request records are dropped."""
    root = logging.getLogger("docintel")
    if not root.handlers:
        h = logging.StreamHandler()
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        root.addHandler(h)
        root.setLevel(os.environ.get("DOCINTEL_LOG_LEVEL", "INFO"))


def create_app(service: Service | None = None) -> FastAPI:
    _setup_logging()

    @asynccontextmanager
    async def lifespan(_app):
        svc()                             # check settings at startup: bad keys stop the server (v1.0.1 fix)
        yield

    app = FastAPI(title="Contract Intelligence API", version=API_VERSION, lifespan=lifespan,
                  description="Contract PDF -> validated, evidence-backed JSON (15 CUAD fields). " + DATA_NOTICE)
    app.state.service = service           # built at startup, not at import, so importing needs no settings

    def svc() -> Service:
        if app.state.service is None:
            app.state.service = Service()
        return app.state.service

    # ------------------------------------------------------------------ errors: one JSON shape for all
    def error_response(request: Request, status: int, code: str, message: str, headers: dict | None = None):
        rid = getattr(request.state, "request_id", None)
        return JSONResponse({"error": {"code": code, "message": message}, "request_id": rid}, status_code=status,
                            headers={**(headers or {}), **({"X-Request-ID": rid} if rid else {})})

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, e: ApiError):
        return error_response(request, e.status, e.code, e.message, e.headers)

    @app.exception_handler(RequestValidationError)
    async def _bad_request(request: Request, e: RequestValidationError):
        return error_response(request, 400, "bad_request", "send the contract as multipart form field 'file'")

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, e: Exception):      # never leak a stack trace or document text
        log.error(json.dumps({"request_id": getattr(request.state, "request_id", None),
                              "event": "unexpected_error", "type": type(e).__name__}))
        return error_response(request, 500, "internal_error", "unexpected error; see server log by request_id")

    class UploadGuard:
        """Pure ASGI, runs before the request body is read: request id, then for POST /v1/extract the key and
        the size (Content-Length, and the real byte count for chunked uploads). Without it a client with no key
        could make the server receive and store an upload of any size (audit fix)."""

        def __init__(self, inner):
            self.inner = inner

        async def __call__(self, scope, receive, send):
            if scope["type"] != "http":
                return await self.inner(scope, receive, send)
            rid = uuid.uuid4().hex[:16]
            scope.setdefault("state", {})["request_id"] = rid
            if scope["path"] != "/v1/extract" or scope["method"] != "POST":
                return await self.inner(scope, receive, send)
            s = svc()
            h = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
            if not s.key_ok(h.get("x-api-key")):
                s.reject("extract", 401, "unauthorized", key_sent=bool(h.get("x-api-key")))
                return await _send_error(send, 401, "unauthorized", "missing or wrong X-API-Key header", rid)
            limit, too_big = s.max_bytes + MULTIPART_OVERHEAD, \
                f"file is larger than {s.max_bytes // (1024 * 1024)} MB"
            try:
                declared = int(h.get("content-length") or 0)
            except ValueError:
                declared = 0
            if declared > limit:
                s.reject("extract", 413, "file_too_large", request_id=rid, bytes_declared=declared)
                return await _send_error(send, 413, "file_too_large", too_big, rid)
            seen, over = 0, False

            async def counted_receive():
                nonlocal seen, over
                msg = await receive()
                if msg["type"] == "http.request":
                    seen += len(msg.get("body", b""))
                    if seen > limit:
                        over = True
                        raise _TooLarge()                         # stop reading here
                return msg

            async def guarded_send(msg):
                if not over:                                      # the app's own reply to the abort is dropped
                    await send(msg)
            try:
                await self.inner(scope, counted_receive, guarded_send)
            except _TooLarge:
                pass
            if over:
                s.reject("extract", 413, "file_too_large", request_id=rid, bytes_received=seen)
                await _send_error(send, 413, "file_too_large", too_big, rid)

    app.add_middleware(UploadGuard)

    def check_key(request: Request, x_api_key: str | None = Header(default=None)):
        s = svc()
        if not s.key_ok(x_api_key):
            event = "extract" if request.url.path == "/v1/extract" else request.url.path.strip("/")
            s.reject(event, 401, "unauthorized", key_sent=bool(x_api_key))    # never the key itself
            raise ApiError(401, "unauthorized", "missing or wrong X-API-Key header")

    # ------------------------------------------------------------------ endpoints
    @app.get("/health")
    def health():
        s = svc()
        return {"status": "ok", "api_version": API_VERSION, "pipeline_version": PIPELINE_VERSION,
                "model": s.pipeline.cfg.model if s.pipeline else DEFAULT_MODEL,
                "uptime_seconds": round(time.time() - s.started), "counts": s.counts,
                "model_quota_exhausted": s.quota_hit_at is not None, "data_notice": DATA_NOTICE}

    @app.get("/metrics", dependencies=[Depends(check_key)])
    def metrics(format: str = "json"):
        snap = svc().metrics.snapshot()
        if format == "prometheus":
            return Response(prometheus(snap), media_type="text/plain; version=0.0.4")
        return {"metrics": snap, "alerts": alerts(snap)}

    @app.get("/v1/schema")
    def schema():
        return output_schema()

    @app.post("/v1/extract", dependencies=[Depends(check_key)])
    def extract(request: Request, file: UploadFile = File(...)):
        s = svc()
        rid = request.state.request_id
        t0 = time.perf_counter()
        s.count("requests")
        rec: dict = {"request_id": rid, "event": "extract"}
        try:
            data, kind = _read_upload(file, s.max_bytes)
            rec.update(doc=hashlib.sha256(data).hexdigest()[:12], bytes=len(data), kind=kind)
            if kind == "pdf":
                rec["pages"] = _check_pdf(data, s.max_pages)
            _check_quota(s)
            if not s.slots.acquire(timeout=s.wait):
                raise ApiError(503, "busy", "all processing slots are busy; retry later", {"Retry-After": "30"})
            try:
                name = os.path.basename(file.filename or f"document.{kind}")
                if kind == "pdf":
                    res = s.pipeline.extract_pdf(data, filename=name)
                else:
                    res = s.pipeline.extract_text(data.decode("utf-8"), filename=name, source_bytes=data,
                                                  text_source="cuad_txt")
            finally:
                s.slots.release()
            # usage is recorded also when the model failed: tokens and retries were spent
            rec.update({k: res.log.get(k) for k in USAGE_FIELDS})
            _raise_for_pipeline_errors(s, res.log)
            x = res.extraction
            s.count("ok")
            rec.update(status=200, review=x.review.status, flags=len(x.review.flags),
                       text_source=x.document.text_source,
                       **{k: res.log.get(k) for k in ("schema_issues", "unsupported_values", "flags_by_code")})
            return Response(res.to_json(), media_type="application/json", headers={
                "X-Request-ID": rid, "X-Processing-Seconds": f"{time.perf_counter() - t0:.3f}",
                "X-LLM-Calls": str(res.log["calls"]), "X-Review-Status": x.review.status})
        except ApiError as e:
            s.count("rejected" if e.status < 500 and e.status != 429 else "failed")
            rec.update(status=e.status, error=e.code, **({"detail": e.detail} if e.detail else {}))
            raise
        finally:
            rec["seconds"] = round(time.perf_counter() - t0, 3)
            s.metrics.record(rec)
            log.info(json.dumps(rec))

    return app


def output_schema() -> dict:
    """Same JSON Schema as schema/contract_extraction.schema.json (scripts/export_schema.py), built from the
    model so an installed package needs no repository files."""
    s = ContractExtraction.model_json_schema()
    s["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    s["$id"] = "contract_extraction.schema.json"
    return s


# ---------------------------------------------------------------------- checks
def _read_upload(file: UploadFile, max_bytes: int) -> tuple[bytes, str]:
    data = file.file.read(max_bytes + 1)                 # never read more than the limit + 1 byte
    if len(data) > max_bytes:
        raise ApiError(413, "file_too_large", f"file is larger than {max_bytes // (1024 * 1024)} MB")
    if not data:
        raise ApiError(400, "empty_file", "the uploaded file is empty")
    name = (file.filename or "").lower()
    if data.startswith(b"%PDF-"):                        # trust the bytes, not the name or content type
        return data, "pdf"
    if name.endswith(".pdf"):
        raise ApiError(415, "not_a_pdf", "file is named .pdf but is not a PDF")
    if name.endswith(".txt"):
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise ApiError(415, "bad_text_encoding", "text files must be UTF-8") from None
        return data, "txt"
    raise ApiError(415, "unsupported_format", "supported formats: PDF, UTF-8 .txt")


def _check_pdf(data: bytes, max_pages: int) -> int:
    import pypdfium2 as pdfium
    with PDFIUM_LOCK:                                    # PDFium is not thread-safe
        try:
            pdf = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as e:
            msg = str(e).lower()
            if "password" in msg:
                raise ApiError(422, "encrypted_pdf", "the PDF is password-protected") from None
            raise ApiError(422, "unreadable_pdf", "the PDF could not be opened") from None
        try:
            n = len(pdf)
        finally:
            pdf.close()
    if n == 0:
        raise ApiError(422, "unreadable_pdf", "the PDF has no pages")
    if n > max_pages:
        raise ApiError(413, "too_many_pages", f"the PDF has {n} pages; the limit is {max_pages}")
    return n


def _check_quota(s: Service):
    llm = s.pipeline.llm
    if s.quota_hit_at is not None:
        if time.time() - s.quota_hit_at < QUOTA_COOLDOWN:
            raise ApiError(429, "model_quota_exhausted", "the model's daily quota is used up; retry later",
                           {"Retry-After": str(QUOTA_COOLDOWN)})
        s.quota_hit_at = None                            # try again; the next error sets it back
        if hasattr(llm, "daily_quota_hit"):
            llm.daily_quota_hit = False


def _raise_for_pipeline_errors(s: Service, lg: dict):
    """An answer we could not get is an error for the client, not an empty extraction to store."""
    errs = lg.get("errors") or []
    if not errs:
        return
    if errs == ["no readable text"]:
        raise ApiError(422, "no_readable_text", "no text could be read from the document")
    raw = " ".join(errs)
    m = re.search(r"quotaId\W+([A-Za-z0-9_-]+)", raw)
    detail = (m.group(1) if m else re.sub(r"[^0-9A-Za-z_ ]", "", raw.split(":")[0])[:40]) or None
    e = raw.lower()
    if "quota" in e or "429" in e or "resource_exhausted" in e:
        if "per day" in e or "daily" in e or "perday" in e:
            s.quota_hit_at = time.time()
        raise ApiError(429, "model_quota_exhausted", "the model quota is used up; retry later",
                       {"Retry-After": "60"}, detail)
    raise ApiError(503, "model_unavailable", "the model call failed; retry later", {"Retry-After": "30"}, detail)


app = create_app()
