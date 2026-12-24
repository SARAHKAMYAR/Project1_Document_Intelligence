# Step 12 — API, security and deployment

Status: **done** (2026-12-20). Code: `src/docintel/api.py`, `Dockerfile`, `.github/workflows/tests.yml`,
tests in `tests/test_api.py`. Measurements: `scripts/step12_api_check.py` → `reports/step12_api_check.json`.
Data: 4 public CUAD **dev** PDFs (about 25 free model calls in total, $0). **Test set untouched.**

## 1. The service

| Endpoint | Key needed | What it does |
|---|---|---|
| `POST /v1/extract` (multipart field `file`) | yes, header `X-API-Key` | PDF or UTF-8 `.txt` → `ContractExtraction` JSON (same pipeline as Step 11) |
| `GET /health` | no | status, versions, request counts, quota state, data notice |
| `GET /v1/schema` | no | the output JSON Schema (equal to `schema/contract_extraction.schema.json`, tested) |

Response headers: `X-Request-ID`, `X-Processing-Seconds`, `X-LLM-Calls`, `X-Review-Status`.

```bash
docker build -t docintel .
export DOCINTEL_API_KEYS=$(openssl rand -hex 16)     # your own random key; short or example keys are refused
docker run --rm -p 127.0.0.1:8000:8000 --env-file .env -e DOCINTEL_API_KEYS docintel
curl -F file=@contract.pdf -H "X-API-Key: $DOCINTEL_API_KEYS" localhost:8000/v1/extract
```

## 2. Infrastructure: only what the numbers ask for

| Component | Used? | Why (evidence) |
|---|---|---|
| FastAPI + uvicorn, one process | yes | a request takes 2.5–13 s (§5); synchronous handling is enough |
| job queue / workers (Celery, Redis…) | **no** | the free model quota (~250 extractions/day, per-minute token limit) is the bottleneck, not the server; a queue would wait on the same quota |
| database / file storage | **no** | nothing has to be kept (§4) |
| concurrency limit | yes: 2 documents at a time, others wait ≤ 30 s, then `503 busy` | 4 parallel large PDFs hit the per-minute token quota (§5) |
| container | yes | reproducible run; CI builds it |

## 3. Input checks and error answers

Every error has the same JSON shape: `{"error": {"code", "message"}, "request_id"}`. Measured against the
running container:

| Request | HTTP | `code` |
|---|---|---|
| no key / wrong key | 401 | `unauthorized` |
| no `file` field | 400 | `bad_request` |
| empty file | 400 | `empty_file` |
| named `.pdf`, not a PDF (checked by the bytes `%PDF-`, not the name) | 415 | `not_a_pdf` |
| `.docx` or another format | 415 | `unsupported_format` |
| `.txt` not UTF-8 | 415 | `bad_text_encoding` |
| broken / password-protected PDF | 422 | `unreadable_pdf` / `encrypted_pdf` |
| no readable text | 422 | `no_readable_text` |
| > 20 MB (25 MB sent; rejected after reading 20 MB + 1 byte, 0.13 s) | 413 | `file_too_large` |
| > 300 pages | 413 | `too_many_pages` |
| model quota used up | 429 + `Retry-After` | `model_quota_exhausted` |
| model call failed | 503 + `Retry-After` | `model_unavailable` |
| all slots busy | 503 + `Retry-After` | `busy` |
| anything unexpected | 500 | `internal_error` (no stack trace, no document text) |

Limits: largest CUAD PDF is 3.5 MB and 154 pages, so 20 MB / 300 pages leave room. All are set by environment
variables (`DOCINTEL_MAX_MB`, `DOCINTEL_MAX_PAGES`, `DOCINTEL_MAX_PARALLEL`, `DOCINTEL_WAIT_SECONDS`).

A model failure is an **error**, not a 200 with empty fields: a client could otherwise store "nothing found".
After a daily-quota error the service stops calling the model for 15 minutes (it answers 429 at once).

## 4. Protecting documents and keys

| Topic | Policy | How it is checked |
|---|---|---|
| **storage** | uploaded file and text exist **only in memory** during the request; nothing is written to disk | tests: the working folder stays empty; a 2 MB upload is not spooled to a temp file (`tests/test_audit.py`) |
| **upload size, key** | checked on the headers and the byte stream **before** the body is read: no key → 401, too large (Content-Length or counted bytes) → 413 | `tests/test_audit.py` (8 MB upload, chunked 4 MB upload, no key) |
| answer cache | **off** in the API (`DOCINTEL_CACHE` unset). Cached answers contain contract quotes; the cache is for experiments on public CUAD data only | `Gemini(cache=None)` writes nothing |
| **deletion** | nothing is stored, so there is nothing to delete; the response goes only to the caller | – |
| **logs** | one JSON line per request: request id, hash prefix of the file, bytes, pages, status, timings, calls, tokens, review status, quota name. **No contract text, no file names, no keys** | test with a secret file name and party names; container log checked: 0 file or party names |
| client access | `X-API-Key`, compared in constant time; the server **refuses to start** without keys (unless `DOCINTEL_AUTH=off` for local use) | tests |
| model key | only from the environment at run time; `.env` excluded from the image (`.dockerignore`); never logged or returned | image checked: no `.env`, no key in the image environment |
| container | non-root user (uid 10001), only `src/` and `schema/` copied, health check | `id` inside the image |
| **model provider** | free-tier Gemini: Google may use inputs. `/health` and the API description say so. **Confidential contracts need a paid-tier key** (Google does not train on paid-tier data) or a self-hosted model | documented; not solvable at $0 |

A privacy bug was found by the tests: the pipeline's own log line printed the file name
(`SecretCo_merger.pdf`). File names often contain company names; it now logs the document hash.

**Correction (audit, [docs/14](14_audit.md) A5):** the "only in memory" row above was not true for files over
1 MB. Starlette reads the whole multipart body before any endpoint code runs and writes parts over 1 MB to a
temporary file on disk; it also did this before the key and size checks, so a client with no key could make the
server store an upload of any size. The old test only checked the working folder with a small file. Fixed with
a guard that runs before the body is read; uploads now stay in memory up to the size limit.

## 5. Latency, resources, reliability (running container, 4 dev PDFs, no cache)

Two runs, the same day. Run 1 numbers were printed before the report file was overwritten by run 2 (after a
logging fix); the report file holds run 2.

| PDF | Pages | Run 1 alone | Run 2 alone | Run 2, 4 at once |
|---|---|---|---|---|
| CANOPETROLEUM | 4 | 3.5 s | 2.9 s | 2.5 s |
| ClickstreamCorp | 11 | 3.9 s | 2.5 s | 3.4 s |
| FOUNDATIONMEDICINE (2 image pages) | 74 | 13.4 s | 8.5 s | **429** after 17.7 s |
| CERES | 154 | 5.6 s | **41.1 s** | 8.5 s |
| median of successful | | 4.7 s | 5.7 s | 3.4 s |

| Resource | Value |
|---|---|
| memory idle / peak | 51 MiB / **139 MiB** (peak in run 1: 132 MiB) |
| CPU peak | 45–57 % of one core (PDF reading; the model runs at Google) |
| image size | 518 MB (python:3.14-slim + tesseract) |
| server overhead (client time − server time) | ≤ 0.03 s |

> **Note (Step 13):** these parallel runs passed by luck. PDFium is not thread-safe and parallel PDF uploads
> could crash the server; fixed in Step 13 with a lock ([docs/13 §4](13_monitoring.md)).

Reliability: 30 requests over the two runs (8 valid + 7 invalid each): **14 / 16 valid requests answered 200**, 2 got 429, and
**14 / 14 invalid requests got the correct error code**. No crash, no 500, health check stayed "healthy".

* **The 429s**: both times the 4th large PDF in the parallel round (about 280 k input tokens within a
  minute). Most likely the free per-minute input-token quota (Step 9 saw the same). The quota name was not
  logged in that run because the pipeline cut error messages at 200 characters; fixed, covered by a test,
  but not yet seen on a real 429.
* **The 41 s request** (CERES, run 2) was 5–9 s in the other runs. The cause is not recorded: model retries
  are not counted in the log yet. → Step 13 (monitor retries).
* **Throughput limit** = the model quota, not the server: ~250 extractions per day on the free tier.

## 6. CI/CD

`.github/workflows/tests.yml`:
1. **test** (Ubuntu + macOS, Python 3.12 + 3.14): lint, all tests, CLI smoke test.
2. **docker** (after test): build the image, start it without a model key, `/health` must be ok,
   a request without a key must get 401.

The docker job's commands were run locally against the built image: both checks pass. Update: the project is now on
GitHub and the workflow runs on every push; its first run passed (4 test jobs + docker). There is no deploy step
("CD"): there is no server to deploy to at $0. The image is the deployable unit.

## 7. Limits

* One process, in-memory counters: `/health` counts reset on restart. Enough for one machine.
* API keys in an environment variable: fine for a few clients; many clients would need a key store.
* No TLS in the container: put it behind a reverse proxy (or a platform that adds HTTPS) before exposing
  it beyond `127.0.0.1`.
* Latency was measured on 4 contracts, 2 runs; the free model's speed varies by day.
