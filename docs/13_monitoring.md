# Step 13 — Monitoring, quality regression and final test

Status: **done** (2026-12-20). Code: `src/docintel/monitoring.py`, `scripts/monitor_report.py`,
`scripts/regression.py`, `scripts/step13_final_test.py`; tests in `tests/test_monitoring.py`,
`tests/test_regression.py`.

## 1. What is monitored, and where

Every request writes **one JSON log line** (API) and updates in-memory metrics (`GET /metrics`, key needed;
`?format=prometheus` for a scraper). The same `Metrics` class turns saved log lines into a report
(`scripts/monitor_report.py`), so live and offline numbers cannot disagree (tested).

| Roadmap item | Metric(s) | Source |
|---|---|---|
| processing latency | p50 / p95 / max seconds (last 1,000 requests), seconds per request in the log | API timer |
| errors | requests by HTTP status and error code, error rate of valid requests | API |
| **retries** | attempts per model call, retries, error code of each failed attempt (`503`, `429`, …), wall time incl. waits | `llm.py` (new in Step 13) |
| token consumption | input / output tokens per request, **including page-image calls** (were not counted before) | `llm.py`, `pipeline.py` |
| cost | actual cost ($0, free tier) and the same traffic at paid list prices | `llm.est_cost_usd` |
| schema violations | answers with structure issues (wrong field, bad status, broken JSON) | `validate.check_structure` |
| unsupported extractions | values the verifier found not stated by their quote | `validate.verify` |
| rejected outputs | review rate, review flags by code, repairs; rejected requests by code | pipeline, API |
| confidential content | log lines hold only numbers, codes, a hash prefix; never text, file names or keys | tests (§4) |

Nothing new is installed for this: no Prometheus server, no log service. One process on one machine does not
need them. The Prometheus text format is there so a scraper can be added without code changes.

## 2. Normal values and alert rules

Normal values were measured, not guessed: the 102 validation contracts through the pipeline, from the answer
cache (0 calls).

| Metric | Normal (validation) | Alert when |
|---|---|---|
| answers with a schema issue | 11.8 % | > 25 % |
| unsupported values per document | 0.36 | > 0.75 |
| review rate | 43.1 % | > 65 % |
| error rate of valid requests | 0 / 102 failed calls (Step 9) | > 5 % |
| latency p95 | 2.5–41 s per contract (docs/12 §5) | > 60 s |
| retries per model call | – | > 0.5 |
| model quota error | – | any |
| tokens per document | 15.0 k | (reported, no alert) |
| cost per document at paid prices | $0.0073 | (reported, no alert) |

Rate alerts need at least 10 valid requests (fewer is noise). `monitor_report.py` exits with code 1 when an
alert fires, so a cron job or CI step can act on it.

## 3. Quality regression on a verified sample

`scripts/regression.py` runs the **real pipeline** on the 102 validation contracts and scores it against the
CUAD expert labels. Baseline: `reports/regression_baseline.json`.

| | Baseline = Step 9 default (docs/09) |
|---|---|
| span F1 | 0.7059 |
| value F1 | 0.8575 |
| presence accuracy | 0.9105 |
| review rate | 0.4314 |

It fails when total F1 drops > 0.01, any field's F1 drops > 0.05, or the review rate rises > 0.05.
By default it uses only cached answers (0 calls, ~2 s), so every code change in reading, post-processing or
validation is measured exactly and for free. A prompt or model change makes cache misses; the check then
stops and asks for `--allow-calls` (102 free calls).

Does it catch problems? A test plants a bug (party names lost while parsing): the check reports value F1
and `value_f1_by_field[parties]`. Writing that test found a hole in the check itself: a field that stops
producing answers has F1 `None`, and `None` was skipped. It now counts as 0.

**In production** (not done here, no production traffic): CUAD gold exists only for CUAD. The procedure for
new contracts: each week a reviewer checks a random sample of accepted documents (e.g. 10) field by field;
the agreement rate is tracked like the metrics above, and disagreements become new regression cases.

## 4. Bugs found by this step

| Bug | Found by | Effect | Fix | Proof |
|---|---|---|---|---|
| **PDFium is not thread-safe**: two parallel PDF requests crashed the process (segfault) | a crash in about 1 of 2 full test runs | the API server would die under parallel uploads (Step 12's parallel test passed by luck) | one process-wide lock around every PDFium call; page-image model calls stay outside it | harder parallel test (12 requests × 40 pages): **4 / 4 crashes without the lock, 8 / 8 passes with it** |
| page-image calls not counted in tokens / calls | writing the metrics | under-reported cost for scanned pages | counted | test |
| tokens and retries of a **failed** request dropped from the log | writing the metrics | failures looked free | recorded before the error answer | test |
| regression check skipped a field whose F1 became `None` | planted-bug test | a field that died completely would pass | `None` counts as 0 | test |
| `/metrics` without a key was logged as an *extract* request | container check | inflated request count | log event named by endpoint (made after the final test run, §6) | test + container |

## 5. Confidential content and logs

Checked by tests and in the container: log lines and metrics contain no contract text, no file names, no API
keys (Step 12 §4). The new fields are numbers and error codes only: Google's quota name (e.g.
`GenerateContentInputTokensPerModelPerMinute-FreeTier`) and HTTP status codes.

## 6. Final evaluation on the held-out test set (once)

`scripts/step13_final_test.py` → `reports/step13_final_test.json`. The 102 CUAD **test** contracts were run
**once** through the product pipeline with the configuration frozen in Step 9 (docs/09 §8), CUAD `.txt`
input (as for validation). Rules kept: test was not opened before; no setting was chosen on it; the code
fingerprint was recorded before the run and is the same in the report (`1788111972f1`; a later `report` keeps it and adds its own as `report_code_fingerprint` — only `api.py` changed since). 102 / 102 answered,
0 failed calls, 102 free calls, $0.

| | Validation (selection) | **Test (final)** | Test 95 % CI (bootstrap over contracts) |
|---|---|---|---|
| clause span F1 (official CUAD rule) | 0.706 | **0.712** | 0.681 – 0.743 |
| span precision / recall | 0.797 / 0.633 | 0.809 / 0.636 | |
| normalized value F1 | 0.858 | **0.846** | 0.813 – 0.876 |
| value precision / recall | 0.855 / 0.861 | 0.842 / 0.850 | |
| presence accuracy (clause there or not) | 0.911 | 0.928 | |
| review rate | 43.1 % | 50.0 % | |
| answers with schema issues / unsupported values per doc | 11.8 % / 0.36 | 14.7 % / 0.28 | |
| tokens per contract / paid-tier cost per 1,000 | 15.0 k / $7.33 | 14.1 k / **$6.96** | |

**Both validation numbers lie inside the test intervals**: the selection on validation did not overfit.
The review rate is higher on test (50 %) but below the alert level (65 %).

Per field (test): best spans parties 0.87, document name 0.86, governing law 0.85; weakest effective date
0.43, audit rights 0.46, exclusivity 0.47, notice to terminate 0.49. Best values governing law 0.98, renewal
term 0.96, agreement date 0.91; weakest document name 0.76 and effective date 0.77. Warranty duration span
F1 is 0.40 on test vs 0.17 on validation: only a few contracts have this clause, so both numbers are noisy.

Note: the `/metrics` logging fix in §4 was made **after** this run. It changes only `api.py` (the
fingerprint therefore differs now); the regression check confirms extraction output is unchanged.

## 7. Limits

* Monitoring is in-process: counters reset on restart; percentiles cover the last 1,000 requests.
* Alert thresholds come from one validation run (102 contracts) and four PDFs; adjust them after real traffic.
* Quality monitoring on new (non-CUAD) contracts needs human review (§3); none was done here.
* The final numbers are for CUAD-style US commercial contracts in English, read from clean text.
  Scanned input is worse (docs/10 §6: span F1 −0.19).
