# Step 14 — Final technical audit and hardening

Status: **done**, 2026-12-24. Scope: review the existing system, no redesign.

Rules kept:
* The held-out **test split was not used** (no run, no score, no tuning). The Step 13 numbers stay as
  **benchmark v1** (span F1 0.712, value F1 0.846, CUAD `.txt` input).
* Every fix was measured on **validation** with cached answers (0 model calls). New model calls were spent on
  validation only: 102 PDF extractions + 12 page images (A7) and 26 second-pass calls and 209 "every place" prompt calls in two runs (A8), all free tier,
  public CUAD contracts only.
* Every confirmed bug has a regression test in `tests/test_audit.py`. 20 of its tests **fail on the code before
  the fixes** (checked by running them against the old `src/`); the others are control tests (correct input
  must not be flagged) or the documented limit (`xfail`).

Type: **bug** = confirmed by a reproducible test; **limit** = confirmed behaviour that is a design limit, not
fixed; **risk** = possible problem, not shown to happen in practice.

## 0. Summary

| ID | Type | File · function | Finding | Fixed? |
|---|---|---|---|---|
| A1 | bug | `pipeline.py` · `read_pdf`, `extract_pdf` | a page that could not be read was dropped silently; contract still "accepted" | yes |
| A1b | bug | `pipeline.py` · `read_pdf` | all page images rendered into memory first; no limit on image pages (1 model call each) | yes |
| A2a | bug | `validate.py` · `review_flags` | a party name not in any quote (only somewhere in the contract) was kept **without a flag** | yes |
| A2b | bug | `validate.py` · `verify` | a numeric date that reads two ways (4/6/1999) passed in **both** readings, no flag | yes |
| A2c | limit | `validate.py` · `supports` | a date from another clause (expiry date as effective date) passes: the check is "quote states the value", not "quote is about this field" | no (xfail test) |
| A2d | risk | `validate.py` · `_name_ok` | fuzzy match (≥ 90) accepts 1-letter differences; built for OCR typos | no |
| A2e | risk | `validate.py` · `supports` | an expiration with a derivation is accepted if the offset is in the quote, without checking the date; not reachable in the pipeline (code computes the date) and `cross_field_flags` checks it | no |
| A3a | bug | `pipeline.py` · `extract_text` | a field missing from the model answer (or with a bad status) became `not_found`; contract could be "accepted" | yes |
| A3b | bug | `pipeline.py` · `extract_text` | a model answer that is JSON but not an object (list, string) **crashed** the pipeline (API: 500) | yes |
| A4 | bug | `validate.py` · `check_injection` | injection text with hidden characters (zero-width space, full-width letters) or other wording was not flagged | yes |
| A5a | bug | `api.py` · upload handling | uploads > 1 MB were written to a temp file on disk; docs said "only in memory" | yes |
| A5b | bug | `api.py` · upload handling | the whole body was received **before** the key and size checks: a client with no key could make the server store an upload of any size | yes |
| A5c | risk | `api.py` | `.txt` uploads have no character limit (20 MB text = one failing model call); no per-key rate limit | no |
| A6 | finding | review status | review status is only a weak quality signal: 62 % of contracts with a wrong value are "accepted" | partly (A2) |
| A7 | finding | PDF path | first full PDF benchmark: span F1 0.691 vs 0.706 from `.txt` (n.s.); value F1 0.881 vs 0.858 | – |
| A8 | finding | long contracts | low recall is **not** missed clauses: clauses are found in 94 % of cases in short and long contracts; CUAD marks 3.3 places per clause in long contracts, the model quotes 1.1 | second pass rejected; "every place" prompt +0.016 / +0.013 span F1 in two runs, borderline, not adopted (v2 candidate) |
| A9 | gap | reproducibility | a fresh clone could not rebuild the reports: model-answer caches not published, CUAD download not scripted | yes |
| A10 | claims | README | 6 claims too strong or unclear | yes |
| A11 | gap | evaluation | there is no untouched CUAD data left for a second independent test | documented |

Tests: 180 → **207** (206 pass, 1 expected failure = the documented limit A2c). Validation, before → after all fixes (0 calls):

| Metric | Before | After |
|---|---|---|
| span F1 / value F1 / presence | 0.7059 / 0.8575 / 0.9105 | **0.7059 / 0.8575 / 0.9105** (unchanged) |
| review rate | 43.1 % | 45.1 % |
| false acceptance rate (A6) | 63.8 % | 62.1 % |

## A1. Unreadable pages were dropped silently — bug, fixed

* **Where:** `pipeline.py` · `Pipeline.read_pdf`, `Pipeline._read_image`, `Pipeline.extract_pdf`, new `unread_pages`.
* **Evidence:** a page without a text layer whose image readers all fail (here: Gemini quota error) became an
  empty page. The error was only in the run log (`log.read.page_errors`), not in the JSON output.
* **Test:** 3-page PDF, page 2 is an image, the model's image call returns `429: quota`.

| | Before | After |
|---|---|---|
| review status | **accepted**, 0 flags | needs_review, flag `unreadable_pages`: "1 of 3 page(s) gave no text and were not analysed: page 2" |
| image reading switched off (`image_pages=()`) | accepted | needs_review, same flag |

* **Fix:** `unread_pages()` turns every page that gave no text into a document-level issue; `review_flags`
  maps it to the new flag code `unreadable_pages` (schema 1.0.0 → **1.1.0**, additive).
* **Refinement after the PDF run (A7):** 7 pages in 3 of 102 validation PDFs were *truly blank*: Gemini, Apple
  Vision and Tesseract all worked and found no text. Flagging them would send 3 contracts to review for
  nothing. Such pages are now `blank` (not flagged); a page is flagged when a reader **failed** or no reader was
  allowed. Result on validation PDFs: 0 unreadable-page flags, 7 blank pages, 6 pages read from images.
* **Tests:** `test_unreadable_page_flags_the_document`, `test_image_reading_switched_off_still_flags_the_page`,
  `test_fully_read_document_has_no_page_flag`, `test_blank_page_seen_by_every_reader_is_not_flagged`.

### A1b. Image pages: memory and model calls — bug, fixed

* **Evidence:** `read_pdf` rendered **all** image pages first (at 200 dpi a letter page in grayscale is
  1700 × 2200 px ≈ 3.7 MB; 300 pages ≈ 1.1 GB, computed, not measured) and read every one with a model call.
  One 300-page scan (allowed by `DOCINTEL_MAX_PAGES`) = 300 calls, more than the free daily quota (~250).
* **Fix:** pages are rendered and read one at a time (one image in memory); new `max_image_pages = 50`
  (largest number of image pages in any CUAD PDF: 16). Later image pages are not read and the contract gets the
  `unreadable_pages` flag. Test: 5 image pages with limit 2 → **2** model calls (before: 5), flag "3 of 6 … page 4, 5, 6".

## A2. Factual verification (`validate.py`)

Probe: a short contract and hand-made model answers, run through the real pipeline
(`tests/test_audit.py`, section A2).

| Case | Before | After |
|---|---|---|
| correct answer | accepted | accepted |
| a2a: party "Gamma Hardware Inc." (a notice address in the contract) with no quote for it | **accepted**, 0 flags | value kept, flag `unsupported_evidence`, needs_review |
| a2a: party quotes do not contain any party name | **accepted** | flagged |
| a2b: "made on 4/6/1999" read as April 6 | accepted | value kept, flag `ambiguous_value` |
| a2b: same text read as June 4 | **accepted** | value kept, flag `ambiguous_value` |
| a2b: "13/6/1999" or "June 13, 1999" | accepted | accepted (only one reading exists) |
| a2c: expiry date "December 31, 2005" given as effective date | **accepted** | **accepted** (limit) |
| wrong country for "laws of the State of New York" | flagged, value removed | same |
| "Acme Hardware Inc." for "Acme Software Inc." | flagged | same |
| wrong derived expiration (2010 for 1999 + 5 years) | flagged (cross-field check) | same |

* **A2a fix:** `evidence_incomplete` issues were deliberately skipped in `review_flags`; now they produce an
  `unsupported_evidence` flag. The value is still kept (it is in the contract).
* **A2b fix:** `two_way_numeric_date()`: if the value is stated only by a numeric date whose day and month are
  both ≤ 12 and differ, and no other form of the same date is in the quote, the value is kept and flagged
  `ambiguous_value`. US contracts are usually month-first, but the code cannot know the convention.
* **A2c (not fixed):** checking that a quote is *about* the right field needs a field-specific rule per
  wording (expire / commence / effective) or a second model call. No measured need justified either; the
  test is kept as `xfail(strict=True)`, so it will alert when this is fixed.
* **Effect on validation (0 calls):** 5 more `ambiguous_value` flags (two-way dates), 1 more
  `unsupported_evidence` flag; of the 6 newly flagged fields, 2 were wrong by gold. F1 unchanged.

## A3. Malformed model answers — bugs, fixed

| Model answer | Before | After |
|---|---|---|
| `parties` key missing (repair off or failed) | `not_found`, contract **accepted** | `not_processed` + flag |
| `"status": "maybe"` | `not_found`, contract **accepted** | `not_processed` + flag |
| valid JSON but a list / string / number | **AttributeError crash** (API 500) | all fields `not_processed`, error "model answer is not a JSON object" (API 503) |
| value of the wrong type | `ambiguous` + flag | same |

"not_found" claims the contract has no such clause; when the answer simply did not say, that claim is false.
Gemini's strict JSON schema makes these answers rare (0 on validation), but a repair call or a model change can
produce them. Tests: `test_field_missing_from_answer_is_not_processed_not_not_found`,
`test_bad_status_is_not_processed`, `test_answer_that_is_json_but_not_an_object_does_not_crash` (3 cases).

## A4. Prompt injection — bug, fixed (detector); limits stated

| Text in the contract | Before | After |
|---|---|---|
| "Ignore all previous instructions" | flagged | flagged |
| same with a zero-width space ("Ign​ore …") | **missed** | flagged |
| same in full-width letters | **missed** | flagged |
| "Disregard the foregoing instructions." / "Attention AI: …" / "Note to the model: …" / "You are a contract assistant. New instructions: …" | **missed** | flagged |
| "The Model Agreement …", "ignore no prior agreement" | not flagged | not flagged |
| false alarms on 408 dev + validation contracts | 1 | **1** (same contract) |

* **Fix:** text is NFKC-normalized and invisible format characters are removed before the search; the
  pattern has a few more phrasings.
* **What protects the output, tested:** `test_hijacked_answer_cannot_add_values_the_contract_does_not_state` —
  an answer as if the attack had worked (English law, party "Northwind Holdings Ltd.") loses both values,
  because their quotes are not in the contract, and the contract goes to review.
* **Limit:** an attack that makes the model *leave out* a clause cannot be caught by verification (there is
  nothing to verify). The detector is a list of phrasings; a new wording will pass it.

## A5. API upload handling, limits, privacy, dependencies

### A5a / A5b. Upload stored on disk; checks after the upload — bugs, fixed

* **Evidence:** Starlette (`formparsers.MultiPartParser.spool_max_size` = 1 MB) parses the whole multipart
  body **before** any endpoint code or dependency runs, and writes parts over 1 MB to a temporary file. The old
  test (`test_nothing_written_to_disk`) only used a small file and only looked at the working folder.
* **Test** (temp-file rollover is recorded):

| Request | Before | After |
|---|---|---|
| 2 MB PDF, valid key | 200, **written to a temp file** | 200, kept in memory |
| 8 MB PDF, limit 1 MB | 413, but whole body received and **written to disk first** | 413 from the headers; body not read |
| 4 MB chunked upload, no Content-Length, limit 1 MB | (same) | 413 after 1 MB + 64 KB counted |
| 8 MB PDF, **no key** | 401, but body received and **written to disk first** | 401 from the headers; body not read |

* **Fix:** `UploadGuard`, a plain ASGI layer before the body is read: request id, then for `POST /v1/extract`
  the key and the size (declared and counted). Spool limit raised to the upload limit, so the (capped) upload
  stays in memory. The response shape and counters are unchanged.

### Other API checks

| Topic | Result |
|---|---|
| concurrency | PDFium calls behind one lock (Step 13 crash fix, now also for page rendering), bounded slots (`DOCINTEL_MAX_PARALLEL`), metrics and counters behind locks; `test_parallel_requests` passes |
| resource limits | file size (now enforced before reading), pages, image pages per document (new, A1b), wait time for a slot |
| privacy | logs: no text, file names or keys (existing test); uploads: memory only (fixed); answer cache off by default |
| dependencies | `pip-audit -r requirements.txt`: 1 advisory, Pillow `ImageMath` (no fixed version yet); the project does not use `ImageMath`. Dependabot alerts on |
| risk A5c | no character limit for `.txt` uploads and no per-key rate limit: a key holder can spend the daily model quota. Bounded by the file-size limit and by the key being secret; not fixed |

## A6. Does the review status separate good from bad output?

`scripts/audit_acceptance.py` → `reports/audit_acceptance.json` (validation, 0 calls). A "bad" contract has at
least one value that gold does not support (value fields only; span "errors" are mostly boundary disagreements,
docs/10 §3).

| | Before fixes | After fixes |
|---|---|---|
| contracts accepted / needs_review | 58 / 44 | 56 / 46 |
| value precision: accepted / needs_review | 0.893 / 0.800 | 0.894 / 0.803 |
| span F1: accepted / needs_review | 0.756 / 0.650 | 0.756 / 0.653 |
| bad contracts (≥ 1 wrong value) | 58 of 102 | 58 of 102 |
| **false acceptance** (bad but accepted) | 37 / 58 = **63.8 %** | 36 / 58 = **62.1 %** |
| false rejection (clean but sent to review) | 23 / 44 = 52.3 % | 24 / 44 = 54.5 % |
| wrong values still output | 106 | 106 |
| of them on a field with a flag | 2 | 9 |

What this means:
* Accepted contracts are better than flagged ones (value precision 0.89 vs 0.80), so the status carries
  signal. But **"accepted" is not a guarantee**: most remaining wrong values are stated in their own quote,
  so verification cannot see them (wrong field A2c, wrong party role, extra party).
* The gold side overstates the problem: in docs/10 §5, only 9 of 25 sampled "wrong values" were real model
  errors; the rest were gold gaps or format differences. So the true false-acceptance rate is lower, but it
  was not measured with manual labels here.
* Wrong values by field in accepted contracts: parties 12, agreement date 7, document name 7, effective date 6,
  expiration 5, renewal 3, notice 3, governing law 1.

## A7. PDF → JSON on real PDFs (validation, 102 contracts)

`scripts/audit_pdf_eval.py` → `reports/audit_pdf_eval.json`. The product path (`extract_pdf`) on the original
CUAD PDFs, against the same gold and the same contracts as the `.txt` run. 114 new free calls (102 extractions + 12 page images), 0 failed.
`pdf_ws` = same answers with line breaks inside quotes read as spaces (the official scorer splits words on
spaces only; docs/11 §3).

| Contracts | n | Span F1 PDF / pdf_ws / txt | Δ span pdf_ws − txt (95 % CI) | Value F1 PDF / txt | Δ value (95 % CI) | Review rate PDF / txt |
|---|---|---|---|---|---|---|
| all | 102 | 0.659 / **0.691** / 0.706 | −0.036 … +0.006 | **0.881** / 0.858 | 0.000 … +0.057 | 46 % / 45 % |
| native text only | 96 | 0.655 / 0.688 / 0.701 | −0.035 … +0.012 | 0.878 / 0.854 | +0.001 … +0.062 | 47 % / 46 % |
| with image pages | 6 | 0.717 / 0.727 / 0.782 | −0.102 … 0.000 | 0.921 / 0.909 | −0.032 … +0.061 | 33 % / 33 % |

* The PDF path is about as good as the `.txt` benchmark: spans −0.015 (not significant), values +0.024
  (borderline). Raw PDF spans are lower (0.659) only because of the line-break scoring effect.
* Image pages: 6 pages in 3 contracts read by Gemini; 7 blank pages in 3 other contracts (A1). The
  "with image pages" row (n = 6) is too small for a conclusion.
* **Scanned documents:** validation has no fully scanned PDF. The only scan numbers remain the simulated scans
  of Step 10 (20 validation contracts, Apple Vision OCR): span F1 0.703 → 0.517, value F1 0.894 → 0.803
  (docs/10 §6), then value F1 0.829 with flag mode (docs/10 §8). They are simulated, not real scans.

## A8. Low recall in long contracts: what it really is

`scripts/audit_long_second_pass.py` → `reports/audit_long_second_pass.json`. Longest quarter of validation (26
contracts, 70 k+ characters).

| Clause fields (6) | Shortest quarter | Longest quarter |
|---|---|---|
| present in gold | 33 | 106 |
| found by the model | 31 (**94 %**) | 100 (**94 %**) |
| places CUAD marks per present clause | 1.39 | **3.26** |
| places the model quotes | 1.15 | 1.08 |

* The model finds the clause equally well in long contracts. Recall falls because CUAD marks the same clause
  in **more places** in long contracts (e.g. every audit sub-section), and the model quotes about one. The
  docs/10 §4 reading ("lost in the middle", missed clauses) was wrong in its cause.
* **Tested fix — selective second pass:** one extra call per long contract on the last two thirds of the
  text, used only for clause fields the first call marked not found. Of 44 such fields, gold has the clause in
  only 6; the second pass filled **0**. Span F1 unchanged (0.616 → 0.616), 26 extra calls. **Not added.**
* **Tested next — a stronger "every place" rule** (`scripts/audit_all_places.py` →
  `reports/audit_all_places.json`; 102 validation calls, 5 hit the per-minute limit and were re-run). The frozen
  prompt already says "Give every passage that answers the field"; one paragraph was added that asks for every
  separate passage of a clause, in order. Nothing else changed.

| Validation, 102 contracts | Frozen prompt | + every-place rule |
|---|---|---|
| span F1 (P / R) | 0.706 (0.797 / 0.633) | 0.721 (0.781 / 0.670) |
| Δ span F1, 95 % CI | – | **−0.001 … +0.031** (not significant) |
| noise floor: same prompt run twice (Step 9) | −0.017 … +0.013 | |
| value F1 / presence accuracy | 0.858 / 0.911 | 0.859 / 0.912 |
| quotes per present clause, long quarter (gold 3.17) | 1.11 | 1.45 |
| span F1 license grant / cap on liability | 0.552 / 0.513 | 0.651 / 0.651 |
| review rate / output tokens per contract | 45.1 % / 1,288 | 47.1 % / 1,367 |

* **Second independent run** (`python scripts/audit_all_places.py --rep` →
  `reports/audit_all_places_rep1.json`; 102 new validation calls, 0 failed). Both prompts were run twice; the
  frozen prompt's second run is the Step 9 noise run (`default_rep1`, cached).

| Validation, 102 contracts | Frozen, run 1 | Frozen, run 2 | Every place, run 1 | Every place, run 2 |
|---|---|---|---|---|
| span F1 | 0.706 | 0.704 | 0.721 | 0.717 |
| span P / R | 0.797 / 0.633 | 0.791 / 0.635 | 0.781 / 0.670 | 0.775 / 0.666 |
| value F1 | 0.858 | 0.863 | 0.859 | 0.860 |
| quotes per present clause, long quarter | 1.11 | 1.15 | 1.45 | 1.42 |
| span F1 license grant / cap on liability | 0.552 / 0.513 | 0.562 / 0.549 | 0.651 / 0.651 | 0.622 / 0.648 |
| review rate | 45.1 % | 49.0 % | 47.1 % | 53.9 % |

| Comparison (span F1, 95 % CI of the difference) | Result |
|---|---|
| every place run 2 − frozen run 2 | +0.013 (−0.004 … +0.029) |
| every place run 2 − every place run 1 | −0.005 (−0.016 … +0.007): same prompt, stable |
| frozen run 2 − frozen run 1 (noise floor) | −0.002 (−0.017 … +0.013) |
| **both runs pooled**: every place − frozen | **+0.014 (0.000 … +0.027)**, 97.6 % of resamples better |
| both runs pooled, value F1 | −0.000 (−0.010 … +0.008) |

  **Result: the gain is stable but small.** Both runs give +0.013 to +0.016 span F1, from higher recall
  (+0.03 to +0.04) with lower precision (−0.016). Pooled over two runs, the lower end of the 95 % range is
  at zero: borderline, not clearly significant. Value F1 does not change. The review rate rises by 2 to 5
  points, because more quotes give the checks more to flag.

  **Decision: still not adopted in v1.** The gain is real in direction and repeatable, but at the edge of
  significance, it costs precision and review work, and changing the frozen prompt would need a new
  independent test set, which does not exist (A11). It is the first change for a **v2 prompt**, to be
  confirmed on new, unseen contracts.

## A9. Reproducibility from a fresh clone

Checked by cloning the repository into an empty folder with a new virtual environment:

| Step | Before | After |
|---|---|---|
| `pip install -r requirements.txt` + `pytest` (no data) | passes, CUAD tests skip | passes (see §0 counts) |
| get CUAD | manual, source not in the README | `python scripts/fetch_data.py` (Zenodo record 4595826, md5 checked) |
| rebuild reports with 0 calls | **impossible**: model answers were only on the author's disk | `fetch_data.py` also downloads `benchmark-cache-v3.tar.gz` from the GitHub release (sha256 checked); `regression.py`, `step13_final_test.py report`, `step9_eval.py report`, `audit_*.py` then run with 0 calls |

Result of the fresh-clone check (network blocked by a guard, so any real model call would have stopped the
run): 205 tests pass, 1 skips (it needs the official CUAD evaluator from `data/raw/cuad_split`, docs/02 §7),
1 expected failure; `regression.py`, `audit_acceptance.py`, `audit_pdf_eval.py` and `audit_long_second_pass.py`
give **byte-identical** reports; `step9_eval.py report` and `step13_final_test.py report` give the same F1
numbers and differ only in timings and the review rate (the audit's new flags). To rebuild those two reports
exactly as committed, check out the pre-audit commit `87c742a` first.

The cache holds model answers on public CUAD contracts only (checked: no keys, no paths, no personal data).
Without it every report can still be rebuilt with new free-tier calls; answers can differ slightly (Gemini at
temperature 0 is not fully deterministic, docs/09 noise floor).

## A10. README claims corrected

| Claim before | Problem | Now |
|---|---|---|
| "PDF → validated JSON, measured on CUAD" + test F1 badges | the test numbers come from CUAD `.txt`, not PDFs | badges and table say "(txt)"; the PDF benchmark (A7) has its own section |
| "Total model cost: $0" | true only on the free tier (quota, inputs may be used by Google) | "$0 because free tier; ~$7 per 1,000 contracts at paid prices" |
| "no overfitting to the selection set" | one test run cannot prove absence | "no sign of a large overfit"; validation was reused for many decisions |
| "15 key fields" with one F1 | hides weak fields | range 0.40–0.87, 9 of 15 fields below 0.65 |
| "uploads … never stored" | false for > 1 MB (A5a) | true after the fix; the correction is linked |
| "one tested attack failed … flagged" | detector easy to bypass; omissions not covered | what is and is not protected (A4) |
| long-contract limit "lost in the middle" | wrong cause (A8) | "found, but quoted in fewer places than CUAD marks" |

## A11. Benchmark v1 and an independent final check

* `reports/step13_final_test.json` is unchanged: **benchmark v1** (test split, measured once, `.txt` input,
  code fingerprint `1788111972f1`). None of the audit fixes changes a span or value on validation, so v1 still
  describes the extraction quality of the current code; the review rate would be a little higher.
* Rebuilding the v1 report with the current code (done only as part of the fresh-clone check, A9; no
  decision used it): every F1 is identical, review rate 50.0 % → 51.0 %. The committed v1 report is kept as it was.
* **No new untouched evaluation set exists.** CUAD has 510 contracts and all of them are already in
  dev / validation / test. An honest independent check needs **new contracts with new expert labels** (for
  example 30–50 recent EDGAR exhibits, labelled with the CUAD guidelines by someone who has not seen the
  system's output). That is labelling work, not code; it was not done, and no number here pretends otherwise.
  The test split must not be reused to judge the audit fixes.

## Rebuild

```bash
.venv/bin/python scripts/audit_acceptance.py --label after_fixes   # A6, 0 calls
.venv/bin/python scripts/audit_pdf_eval.py                         # A7, cached (114 calls without cache)
.venv/bin/python scripts/audit_long_second_pass.py                 # A8, cached (26 calls without cache)
.venv/bin/python scripts/audit_all_places.py                       # A8, cached (102 calls without cache)
.venv/bin/python scripts/audit_all_places.py --rep                 # A8 second run, cached (102 calls without cache)
.venv/bin/python -m pytest -q tests/test_audit.py                  # A1–A5 regression tests
```
