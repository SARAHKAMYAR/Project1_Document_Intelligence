# Step 11 — End-to-end pipeline, CLI and automated tests

Status: **done** (2026-12-20). Code: `src/docintel/pipeline.py`, `src/docintel/__main__.py`,
tests in `tests/test_pipeline.py`. Data used: validation (parity check, cached answers, 0 calls) and
4 **dev** PDFs (13 free calls, $0). **Test set untouched.**

## 1. What the pipeline does

```
contract.pdf
  1 read     native text per page; a page with < 20 characters is rendered and read from the image
             (Gemini -> Apple Vision -> Tesseract with orientation fix)              Steps 3-4
  2 clean    page numbers / footers removed, offset map kept                         Step 4
  3 extract  ONE call: whole document, schema + few-shot prompt, basic glossary      Steps 5, 6, 9
  4 repair   one correction call, only if the answer is unusable; kept only if better  Step 8
  5 process  every quote located in the original text, values normalized, pages added  Step 7
  6 verify   native text: remove unsupported values; OCR / image text: flag only     Steps 8, 10
             text addressed to an AI -> review flag                                  Step 10
  7 build    41-field ContractExtraction (15 in scope) + review status               Steps 1, 8
-> contract.json  (+ contract.log.json: calls, tokens, seconds, errors)
```

Command line:

```bash
PYTHONPATH=src .venv/bin/python -m docintel extract a.pdf b.pdf -o out --log
```

Exit code 0 = all processed, 1 = at least one document failed (it is reported, the others continue),
2 = bad usage. The few-shot examples were frozen into `src/docintel/resources/few_shot_examples.json`
(`scripts/step11_freeze_examples.py`), so the pipeline needs no CUAD data.

## 2. Is the pipeline the system we evaluated? — yes, exactly

The 102 validation contracts went through the pipeline with the Step 9 cache:

| Check | Result |
|---|---|
| all 15 fields identical to the Step 9 harness (status, value, evidence, offsets, pages) | **102 / 102** |
| review status identical | **102 / 102** |
| new API calls | 0 |
| few-shot examples / system prompt identical to the harness | yes / yes |

So every Step 9 and Step 10 number describes this pipeline, not a lab version of it.

## 3. Real PDFs end to end (4 dev contracts)

`scripts/step11_pdf_check.py` → `reports/step11_pdf_check.json`. The same contracts were also run from
the CUAD `.txt` for comparison.

| Contract | Pages | Read as | Input tokens | Seconds | Span F1 PDF / txt | Value F1 PDF / txt |
|---|---|---|---|---|---|---|
| CANOPETROLEUM sponsorship | 4 | 4 native | 5.4 k | 2.9 | 0.692 / 0.720 | 1.00 / 1.00 |
| ClickstreamCorp development | 11 | 11 native | 10.5 k | (cached) | 0.839 / 0.839 | 1.00 / 1.00 |
| FOUNDATIONMEDICINE collaboration | 74 | 72 native + **2 from image** | 42.4 k | 6.4 | 0.400 / 0.553 | 1.00 / 1.00 |
| CERES collaboration | 154 | 154 native | 81.9 k | 5.8 | 0.525 / 0.533 | 0.92 / 0.92 |
| **total** | | | | | **0.553 / 0.615** | **0.98 / 0.98** |

* Values: same quality from our own PDF reading as from CUAD's text (24 of 25 right in both).
* The 2 pages without a text layer (specimen instructions) were read by Gemini and their text reached
  the model. `text_source` = `multimodal`, so the verifier only flagged.
* Spans: 52 vs 59 right. Most of the gap is one contract, where the model found fewer license and audit
  clauses in the PDF text. Joining line breaks inside quotes changed nothing (checked), so it is not a
  scoring artifact. 4 contracts are too few to call it a trend; Step 13 monitoring should watch it.

### Bug found and fixed by this check

The first run gave FOUNDATIONMEDICINE span F1 **0.029**. The quotes were right, but the PDF uses
non-breaking spaces between words, and the official scorer splits words on normal spaces only, so
"Neither\xa0Party\xa0shall…" was one word. The reader now turns special spaces into normal spaces
(one character for one, so every offset stays valid; a test covers it).

| FOUNDATIONMEDICINE | Before fix | After fix |
|---|---|---|
| span F1 | 0.029 | 0.400 |
| input tokens | 91.6 k | **42.4 k** (non-breaking spaces cost many tokens) |

## 4. Failures are visible, never guessed

| Situation | What the pipeline does | Test |
|---|---|---|
| LLM call fails (quota, 503, timeout) | all 15 fields `not_processed` with the reason, `needs_review`, exit code 1 | `test_llm_failure_gives_not_processed_never_a_guess` |
| answer unusable (missing field, broken JSON) | one repair call; kept only if it has fewer problems | `test_unusable_answer_repaired_once`, `test_repair_kept_only_if_better` |
| value not supported by its quote (native text) | value removed → `ambiguous` + flag | `test_unsupported_value_removed_on_native_text` |
| same on OCR / image text | value kept + flag (Step 10 §8) | `test_page_without_text_layer_read_from_image_and_values_only_flagged` |
| all image readers fail on a page | page empty, error in the log, rest of the document processed | `test_all_image_readers_fail_...` |
| PDF with no text at all | no LLM call, `not_processed` | `test_pdf_without_any_text_makes_no_call` |
| broken PDF file | reported, next file continues, exit 1 | `test_cli_writes_json_and_exit_codes` |
| text addressed to an AI in the contract | `possible_prompt_injection` flag | `test_prompt_injection_in_contract_is_flagged` |

Blank image pages are cached too (an empty transcription is a valid answer), so a rerun costs nothing.

## 5. Automated tests

| | Count |
|---|---|
| tests (all) | **144 pass** |
| new in Step 11 (`tests/test_pipeline.py`) | 13: real PDF bytes (tiny PDF writer `tests/pdfgen.py`), fake LLM, no network |
| clean copy without CUAD data, cache or API key | 141 pass, 3 skip (need raw CUAD files) |
| lint (pyflakes) | clean |

`.github/workflows/tests.yml` runs lint + tests + a CLI smoke test on Ubuntu and macOS, Python 3.12 and 3.14.
**Not run yet**: the project has no git repository or GitHub remote. It was simulated locally (clean copy,
macOS, Python 3.14 only).

## 6. Packaging

`pyproject.toml` added (`pip install .` → `docintel` command; few-shot JSON included as package data).
macOS quirk found: inside a `.venv` on the Desktop, macOS marks the editable-install `.pth` file "hidden",
and Python 3.14 skips hidden `.pth` files, so `pip install -e .` silently does nothing. Workaround in
the README: `PYTHONPATH=src` or a normal install.

## 7. Limits

* Real-PDF check: 4 contracts, 2 image pages. It shows the path works, not how well it works at scale.
* A document with even one image page switches the whole document to verifier mode `flag`. This is
  simple and safe (more review, nothing deleted) but could be per-value later.
* OCR readers other than Gemini were tested in Steps 3–4 and 10, not again here.
* The free tier allows about 250 extraction calls per day: about 250 contracts per day.
