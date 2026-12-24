# Changelog

## 1.0.1 — 2026-12-24

Patch for two bugs found by the v1.0.0 smoke test ([docs/15 §4](docs/15_release.md)). No feature, model or
prompt change; benchmark v1 unchanged.

* API: missing or weak `DOCINTEL_API_KEYS` now stop the server at startup, as documented (before: it started
  and answered 500 to every request).
* A missing `GEMINI_API_KEY` now fails at once with a clear error (before: retried for about 5.5 minutes).

## 1.0.0 — 2026-12-24

First stable release. Benchmark v1 (CUAD test split, `.txt` input): span F1 0.712, value F1 0.846.

* Release-readiness check of every known issue ([docs/15](docs/15_release.md)); no release blockers.
* Version numbers aligned (pyproject and package were 0.12.0 and 0.1.0); test added.
* Audit follow-up: second run of the "every place" prompt; gain stable but borderline, not adopted
  ([docs/14 A8](docs/14_audit.md)). Cache release `benchmark-cache-v3`.

## 0.12.0 — 2026-12-24 (audit, [docs/14](docs/14_audit.md))

* Unreadable pages now flag the document (`unreadable_pages`, schema 1.1.0); image-page limit.
* Factual checks: party without a quote and two-way numeric dates are flagged.
* A missing field or bad status in the model answer becomes `not_processed`; a non-object answer no
  longer crashes.
* Injection detector handles hidden characters and more wording.
* API: uploads stay in memory; key and size are checked before the body is read.
* PDF benchmark on 102 validation PDFs; reproducible fresh clone (`scripts/fetch_data.py`); README claims corrected.

## Before 0.12.0

Steps 1–13: task definition, data, extraction, prompts, validation, evaluation, pipeline, API, monitoring
and the single final test run. See the Steps table in the README.
