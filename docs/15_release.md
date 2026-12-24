# Step 15 — Release-readiness check for v1.0.0

Status: **done**, 2026-12-24. Scope: check every issue found before (docs/14) again with fresh evidence.
No new features and no prompt changes. Only confirmed release blockers would have been fixed; none were found.
Model calls in this step: **0** (every check ran with a guard that stops the process on any real model call).

## 1. Status of every known issue

Fixed = fixed and covered by a test. Partially fixed = improved, a measured gap remains (documented).
Unresolved = not fixed; documented as a limit or risk.

| ID | Issue | Status | Code | Evidence now |
|---|---|---|---|---|
| A1 | unreadable page dropped silently | **Fixed** | `pipeline.py` · `unread_pages`, `read_pdf` | `test_audit.py` unreadable-page tests pass; PDF benchmark: 0 unreadable flags, 7 blank pages correctly not flagged |
| A1b | no limit on image pages, all rendered in memory | **Fixed** | `pipeline.py` · `PipelineConfig.max_image_pages`, `read_pdf` | image-page limit test (6 pages, limit 3 → 2 model calls, flag "3 of 6") passes |
| A2a | party not in any quote kept without flag | **Fixed** | `validate.py` · `review_flags` | test passes |
| A2b | two-way numeric date (4/6/1999) not flagged | **Fixed** | `validate.py` · `two_way_numeric_date`, `verify` | test passes in both readings |
| A2c | date from the wrong clause passes the check | **Unresolved** (limit) | `validate.py` · `supports` | strict `xfail` test; README limits |
| A2d | fuzzy name match accepts 1-letter differences | **Unresolved** (risk, by design for OCR) | `validate.py` · `_name_ok` | documented docs/14 |
| A2e | expiration offset not re-checked in `supports` | **Unresolved** (risk, not reachable in the pipeline) | `validate.py` · `supports` | `cross_field_flags` covers it |
| A3a | missing field / bad status became `not_found` | **Fixed** | `pipeline.py` · `extract_text` | test passes; now `not_processed` + review |
| A3b | non-object JSON answer crashed the pipeline | **Fixed** | `pipeline.py` · `extract_text` | 3 test cases pass |
| A4 | injection text with hidden characters missed | **Fixed** (detector); omissions not covered | `validate.py` · `check_injection` | 6 evasion tests pass; 1 false alarm in 408 contracts |
| A5a | uploads > 1 MB written to disk | **Fixed** | `api.py` · `Service.__init__` (spool size) | test passes |
| A5b | body read before key and size checks | **Fixed** | `api.py` · `UploadGuard` | 401 / 413 before reading; chunked upload cut at limit; tests pass |
| A5c | no character limit for `.txt`, no per-key rate limit | **Unresolved** (risk) | `api.py` | bounded by `DOCINTEL_MAX_MB` (20) and `DOCINTEL_MAX_PARALLEL` (2); docs/12 |
| A6 | "accepted" is a weak quality signal | **Partially fixed** | `validate.py` · `review_flags` | false acceptance rate 63.8 % → **62.1 %** (36/58), accepted value precision 0.894; README limits |
| A7 | no PDF benchmark | **Fixed** (measured) | `scripts/audit_pdf_eval.py` | 102 validation PDFs, 0 failed: span F1 0.691 (PDF) vs 0.706 (txt), value F1 0.881 vs 0.858 |
| A8 | low recall in long contracts | **Unresolved** (limit, cause found) | prompt (frozen) | clause found 94 % at every length; quotes 1.1 vs 3.3 gold places; every-place prompt +0.014 pooled, borderline, kept for v2 |
| A9 | fresh clone could not rebuild reports | **Fixed** | `scripts/fetch_data.py` | see §2 |
| A10 | README claims too strong | **Fixed** | `README.md` | checked again against reports in this step |
| A11 | no untouched data for a second test | **Unresolved** (data limit) | – | test split stays benchmark v1 |
| R1 | version numbers disagreed (pyproject 0.12.0, package 0.1.0) | **Fixed** in this step | `pyproject.toml`, `__init__.py` | both 1.0.0; new `tests/test_version.py` |
| R2 | Pillow 13.0.0 advisory CVE-2026-137940 (ImageMath) | **Unresolved** (no fixed version) | `requirements.txt` | the project never uses `ImageMath`; Dependabot watches it |

Release blockers found: **none**. Every "Unresolved" item is a documented limit or a risk with a bound.

## 2. Checks run in this step

| Check | Result |
|---|---|
| test suite (project venv, Python 3.14) | **207 passed, 1 xfailed** (A2c) |
| pyflakes `src scripts tests` | clean |
| pip-audit `requirements.txt` | 1 advisory (R2), no fix available |
| CI on GitHub, last 5 runs | all success (tests on Ubuntu + macOS, Python 3.12 + 3.14, Docker build + API smoke test) |
| **fresh clone** of commit 168053b (new folder, new venv, no `.env`) | `pip install` OK; `fetch_data.py`: CUAD md5 OK, cache v3 sha256 OK; **205 passed, 1 skipped, 1 xfailed** |
| fresh clone, reports rebuilt with network guard | 0 model calls. `regression`, `audit_acceptance`, `audit_pdf_eval`, `audit_long_second_pass`, `audit_all_places` (both runs): **byte-identical**. `step9_eval` / `step13_final_test report`: same F1 values, only the review rate differs (the audit's new flags, documented in docs/14 A9) |
| PDF end-to-end (102 validation PDFs, cached, guard on) | report byte-identical to the committed one; 0 failed documents |
| regression check (validation) | span F1 0.7059, value F1 0.8575, presence 0.9105, review rate 0.451, 0 cache misses: **no regression** |
| false acceptance (validation) | FAR 0.621, FRR 0.545, accepted value precision 0.894 (byte-identical report) |
| secrets | no key in any tracked file or in git history; `.env` git-ignored, mode 600 |

The skipped test in the fresh clone needs the official CUAD evaluator from `data/raw/cuad_split`
(docs/02 §7), which `fetch_data.py` does not download.

## 3. Release v1.0.0

* Version 1.0.0 in `pyproject.toml` and `docintel.__version__`. The API version was already 1.0.0. Schema
  1.1.0, pipeline `step11-v1` and prompt `step5-v1` are unchanged.
* Benchmark v1 (test split, CUAD `.txt`): span F1 0.712, value F1 0.846 (docs/13). It is not re-run.
* Model answers for every report: release `benchmark-cache-v3`.
* Changes are listed in [CHANGELOG.md](../CHANGELOG.md).

## 4. Smoke test of v1.0.0 and patch v1.0.1

A fresh clone of the `v1.0.0` tag was checked end to end: install, tests (206 pass after the data download),
benchmark rebuild with 0 model calls (test span F1 0.712, value F1 0.846), the API run locally (health, schema,
401 / 415 / 413 checks, a full PDF extraction from the cache) and the Docker image (non-root user, no `.env`,
healthy). It found **no release blocker**, but two confirmed bugs in how the API handles setup mistakes. Both
failed safely (no access, no data or secret leaked).

| ID | Bug (v1.0.0) | Fix (v1.0.1) | Test | Before → after (Docker) |
|---|---|---|---|---|
| R3 | `api.py` · `create_app`: the service was built at the first request, so a server with missing or weak `DOCINTEL_API_KEYS` **started** and answered 500 to every request, `/health` included. The docs said it "refuses to start". | the service is built in the app's startup (`lifespan`) | `test_release_fixes.py`: missing, short and example keys stop the startup; a good key starts | runs, every request 500 → **exits at start** (code 3) with the message "every key needs at least 16 characters …" |
| R4 | `llm.py` · `Gemini._client_`: a missing `GEMINI_API_KEY` raised `KeyError`, which was retried like a network error (6 attempts, waits 10 + 20 + 40 + 80 + 90 + 90 s) | new `MissingKeyError`, not retried, in `generate` and `transcribe` | `test_release_fixes.py`: 1 attempt, 0 seconds of waiting | extract answered 503 after **5 min 30 s** → 503 after **0.2 s**, 1 attempt |

After the fixes: 213 tests pass + 1 xfail; pyflakes clean; validation regression unchanged (span F1 0.7059,
value F1 0.8575, review rate 0.451, 0 cache misses). The API contract did not change, so `API_VERSION` stays
1.0.0; the package version is 1.0.1.
