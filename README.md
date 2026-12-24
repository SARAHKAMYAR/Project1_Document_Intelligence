# Contract Intelligence

[![tests](https://github.com/SARAHKAMYAR/contract-intelligence/actions/workflows/tests.yml/badge.svg)](https://github.com/SARAHKAMYAR/contract-intelligence/actions/workflows/tests.yml)
![Python 3.12 | 3.14](https://img.shields.io/badge/python-3.12%20%7C%203.14-blue)
![Test span F1 0.712 (CUAD txt)](https://img.shields.io/badge/test%20span%20F1%20(txt)-0.712-informational)
![Test value F1 0.846 (CUAD txt)](https://img.shields.io/badge/test%20value%20F1%20(txt)-0.846-informational)

**Evidence-backed extraction from legal contracts**: PDF → validated JSON, measured on CUAD.

Turns commercial contracts (PDF) into **validated, evidence-backed JSON**: 15 key fields of the
[CUAD v1](https://www.atticusprojectai.org/cuad) dataset (CC BY 4.0), each with the exact quote, its character
offsets and page, a normalized value (dates, durations, parties, jurisdictions) and a review status.

Built in 13 measured steps plus a final audit ([docs/14](docs/14_audit.md)). **Every number in this repository was
measured**; the reports behind them are in `reports/`, and each step's doc says how to rebuild them. Model cost of
the whole project: $0, because it ran on the Gemini **free tier** (daily quota; Google may use the inputs). At paid
prices the same pipeline costs about $7 per 1,000 contracts.

![Demo: the CLI turns a CUAD contract PDF into JSON](docs/demo.gif)

*Real run on a public CUAD contract (Clickstream / InfinixSoft development agreement, 11 pages); output not edited.
Rebuild: `python scripts/make_demo_gif.py <contract.pdf>`.*

## Results (held-out CUAD test set, 102 contracts, measured once = benchmark v1)

Input for these numbers: CUAD's own `.txt` files, not the PDFs. The PDF path is measured separately below.

| Metric | Test | 95 % CI | Validation (used for selection) |
|---|---|---|---|
| clause span F1 (official CUAD rule, Jaccard ≥ 0.5) | **0.712** | 0.681 – 0.743 | 0.706 |
| normalized value F1 (dates, parties, law, terms) | **0.846** | 0.813 – 0.876 | 0.858 |
| clause present / absent accuracy | 0.928 | | 0.911 |
| documents sent to human review | 50 % | | 43 % |
| cost at paid list prices / actual | $6.96 per 1,000 contracts / $0 | | |
| time per contract (API, measured) | median 3–6 s, longest seen 41 s | | |

Validation numbers lie inside the test intervals, so there is no sign of a large overfit to the selection set
([docs/13 §6](docs/13_monitoring.md)). One test run cannot prove there is none: validation was reused for many
decisions. The 15 fields are not equally good: test span F1 ranges from 0.40 (warranty duration) to 0.87
(parties); 9 of the 15 fields are below 0.65 ([docs/13 §6](docs/13_monitoring.md)). Error analysis: 77 % of span "errors" put the quote in the right place
but with different boundaries than the CUAD annotator, and a manual review found only 9 of 25 sampled "wrong
values" to be real model errors ([docs/10](docs/10_error_analysis_robustness.md)).

### PDF input (validation, 102 real CUAD PDFs, [docs/14 A7](docs/14_audit.md))

| Input | Span F1 | Value F1 | Review rate |
|---|---|---|---|
| CUAD `.txt` (as in the table above) | 0.706 | 0.858 | 45 % |
| original PDF through the full pipeline | 0.691 (Δ −0.036 … +0.006, n.s.) | 0.881 | 46 % |

Scanned contracts: no real scans in CUAD; simulated scans lose span F1 −0.19 and value F1 −0.09
([docs/10 §6](docs/10_error_analysis_robustness.md)).

## How it works

```
PDF ─► read ─────────► clean ──► extract ──────────► repair? ──► locate + ──► verify ─────────► JSON
       native text     page      ONE model call      only if     normalize    value stated by    41 CUAD fields
       per page;       numbers,  whole document,     answer is   quote →      its quote? native  (15 in scope),
       image pages →   footers   schema + few-shot   unusable    offsets,     text: else remove; evidence, pages,
       Gemini / OCR    removed   prompt + glossary   (1 retry)   pages        OCR text: flag     review flags
```

| Decision | Choice | Evidence |
|---|---|---|
| text source | native PDF text; pages without text layer read from the image by Gemini, then Apple Vision / Tesseract | 99.7 % of gold spans kept by native text; Gemini 100 % on scanned/rotated pages ([docs/03](docs/03_text_extraction.md)) |
| model | gemini-3.5-flash-lite, temperature 0, strict JSON schema | +0.028 span F1 vs 3.1 Flash-Lite (significant); Gemma 4 31B lower spans and 39× slower; 3.8 Flash: 20 free calls/day ([docs/09](docs/09_evaluation.md)) |
| prompt | schema + few-shot (14 examples from dev) | +0.022 span F1 vs schema only (significant) ([docs/05](docs/05_prompt_engineering.md), [docs/09](docs/09_evaluation.md)) |
| context | short legal glossary | +0.037 span F1 (significant) for +3.7 % tokens; longer glossaries add nothing ([docs/06](docs/06_context_engineering.md)) |
| chunking | none: whole document in one call | every contract fits; chunks gave no significant gain at 1.6–2.6× tokens ([docs/04](docs/04_preprocessing_chunking.md), [docs/09](docs/09_evaluation.md)) |
| post-processing | locate every quote in the original text; normalize values | every kept quote has exact offsets + page; a quote not found in the text is dropped, never invented (1 of 244 in Step 7); ≤ 0.003 span F1 cost ([docs/07](docs/07_postprocessing.md), [docs/09](docs/09_evaluation.md)) |
| verification | values not stated by their quote → `ambiguous` + review flag | removes 4 % of values (13 wrong, 9 right); nothing silently lost ([docs/08](docs/08_validation.md)) |
| repair | one correction call only for unusable answers | repairing everything found no new correct values ([docs/08](docs/08_validation.md)) |
| OCR input | verify in "flag" mode (keep + review) | fresh dev scans: value F1 0.812 → 0.829 ([docs/10](docs/10_error_analysis_robustness.md)) |
| not used | RAG, vector DB, fine-tuning, agents, queue, database | no measured need: contracts fit the context; the model quota, not the server, limits throughput ([docs/12](docs/12_api.md)) |

## Install

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q          # 214 tests; no key or data needed (CUAD-data tests skip)
cp .env.example .env                   # then put your free Gemini key in GEMINI_API_KEY
```

> **Data notice:** on the free tier Google may use the inputs. Use only public or non-confidential
> contracts, or a paid-tier key.

## Use

Command line:

```bash
PYTHONPATH=src .venv/bin/python -m docintel extract contract.pdf -o out --log
```

HTTP API in a container ([docs/12](docs/12_api.md): limits, error codes, storage policy):

```bash
docker build -t docintel .
export DOCINTEL_API_KEYS=$(openssl rand -hex 16)     # your own random key; short or example keys are refused
docker run --rm -p 127.0.0.1:8000:8000 --env-file .env -e DOCINTEL_API_KEYS docintel
curl -F file=@contract.pdf -H "X-API-Key: $DOCINTEL_API_KEYS" localhost:8000/v1/extract
curl -H "X-API-Key: $DOCINTEL_API_KEYS" localhost:8000/metrics        # monitoring: latency, tokens, retries, alerts
```

Shortened response (full schema: `schema/contract_extraction.schema.json`, example: `examples/`):

```json
{"document": {"text_source": "native_pdf", "page_count": 4, "source_sha256": "…"},
 "fields": {
   "governing_law": {"status": "found", "value": [{"country": "US", "subdivision": "New York"}],
                     "evidence": [{"id": "e1", "text": "governed by the laws of the State of New York",
                                   "char_start": 1834, "char_end": 1879, "page": 2}]},
   "cap_on_liability": {"status": "not_found", "value": null, "evidence": []}},
 "review": {"status": "needs_review", "flags": [{"field": "effective_date", "code": "ambiguous_value"}]}}
```

Errors are JSON too: `{"error": {"code": "file_too_large", "message": "…"}, "request_id": "…"}`
(400/401/413/415/422/429/503).

## Reproduce

Data and cached model answers (CUAD from Zenodo, answers from this repo's GitHub release; both checksum-checked):

```bash
.venv/bin/python scripts/fetch_data.py                # CUAD v1 + benchmark-cache-v3 (all model answers)
.venv/bin/python scripts/prepare_data.py              # optional: rebuild gold values (already in git)
```

Benchmarks (with the cached answers, re-runs make 0 model calls):

```bash
.venv/bin/python scripts/step9_eval.py report         # configuration comparison (validation)
.venv/bin/python scripts/regression.py                # quality regression check, 0 calls
.venv/bin/python scripts/step13_final_test.py report  # final test numbers (benchmark v1)
.venv/bin/python scripts/audit_pdf_eval.py            # PDF vs txt benchmark (validation)
docker logs docintel 2>&1 | .venv/bin/python scripts/monitor_report.py   # monitoring report + alerts
```

Every step has its own script `scripts/stepN_*.py`; the doc of each step lists the exact commands.

## Monitoring and privacy

Per request: latency, model calls, retries (with error codes), tokens, cost, schema issues, unsupported values,
review flags. Alerts fire at about 2× the normal values measured on validation. Logs and metrics contain no
contract text, no file names and no keys; uploads are processed in memory and never stored. Key and size are
checked before the upload is read (until the audit, files over 1 MB were spooled to a temp file:
[docs/14 A5](docs/14_audit.md)) ([docs/13](docs/13_monitoring.md), [docs/12 §4](docs/12_api.md)).

## Limits

* 15 of the 41 CUAD categories are extracted; English US-style commercial contracts. No contract amount and no
  term-as-duration: CUAD has no gold for them ([docs/01](docs/01_task_definition.md)).
* Clause recall drops in long contracts (0.82 shortest quarter → 0.51 longest). The clause itself is found in
  94 % of cases at every length; CUAD marks it in 3.3 places in long contracts and the model quotes about one.
  A selective second pass did not help; a stronger "quote every place" prompt gave +0.016 and +0.013 span F1
  in two runs (pooled 95 % range 0.000 … +0.027, borderline). It is kept for a v2 prompt, not adopted in v1 ([docs/14 A8](docs/14_audit.md)).
* "accepted" is not a guarantee: 62 % of validation contracts with a wrong value were accepted, mostly values
  stated in their own quote but taken from the wrong clause or party ([docs/14 A6](docs/14_audit.md)).
* No second untouched test set: all 510 CUAD contracts are used; the test split stays as benchmark v1.
* Scanned input: span F1 −0.19, value F1 −0.09 (simulated scans, [docs/10 §6](docs/10_error_analysis_robustness.md)).
* Prompt injection: one tested attack failed (0/20 hijacks). A text detector flags known phrasings (also with
  hidden characters) for review, and code drops any value its quote does not state. Attacks that make the model
  *leave out* a clause cannot be caught this way; stronger attacks were not tested.
* Free tier: about 250 contracts per day; one process, in-memory metrics.
* CI runs on GitHub on every push: tests on Ubuntu + macOS, Python 3.12 + 3.14, and a Docker check; all pass.

## Steps

| Step | Topic | Doc |
|---|---|---|
| 1 | Task definition and output schema | [docs/01](docs/01_task_definition.md) |
| 2 | Data exploration and preparation | [docs/02](docs/02_data_preparation.md) |
| 3 | Text extraction methods | [docs/03](docs/03_text_extraction.md) |
| 4 | Preprocessing and chunking | [docs/04](docs/04_preprocessing_chunking.md) |
| 5 | Prompt engineering | [docs/05](docs/05_prompt_engineering.md) |
| 6 | Context engineering (glossary) | [docs/06](docs/06_context_engineering.md) |
| 7 | Post-processing and aggregation | [docs/07](docs/07_postprocessing.md) |
| 8 | Schema validation and factual verification | [docs/08](docs/08_validation.md) |
| 9 | Evaluation and benchmarking (validation) | [docs/09](docs/09_evaluation.md) |
| 10 | Error analysis and robustness | [docs/10](docs/10_error_analysis_robustness.md) |
| 11 | End-to-end pipeline, CLI, tests | [docs/11](docs/11_pipeline.md) |
| 12 | API, security, container, CI | [docs/12](docs/12_api.md) |
| 13 | Monitoring, regression check, final test | [docs/13](docs/13_monitoring.md) |
| 14 | Final technical audit and hardening | [docs/14](docs/14_audit.md) |
| 15 | Release-readiness check, v1.0.0 | [docs/15](docs/15_release.md) |

## Layout

```
src/docintel/pipeline.py     # end-to-end: PDF -> text -> one model call -> checked JSON
src/docintel/api.py          # HTTP API: /v1/extract, /health, /metrics, /v1/schema
src/docintel/monitoring.py   # metrics + alert rules (live and from logs)
src/docintel/__main__.py     # command line
src/docintel/llm.py          # Gemini client: cache, retries, pacing, timeouts, cost
src/docintel/schema.py       # Pydantic output contract + cross-field checks
src/docintel/categories.py   # 41 CUAD categories -> field keys, value types
src/docintel/preprocess.py   # cleaning with offset map, page mapping
src/docintel/prompts.py      # prompts, response schema, answer parser
src/docintel/glossary.py     # legal glossary context
src/docintel/postprocess.py  # evidence locating, normalizing, merging
src/docintel/validate.py     # schema checks, factual verification, repair, injection flag
src/docintel/normalize.py    # dates, durations, names, jurisdictions
src/docintel/resources/      # frozen few-shot examples (pipeline runs without CUAD)
src/docintel/data/           # CUAD loader, gold-value parser, splits
src/docintel/evaluation/     # span + value scorers, bootstrap, experiment harness
scripts/                     # one script per step + regression / monitoring tools
reports/                     # every number used in the docs (generated)
schema/  examples/           # exported JSON Schema, field registry, example output
tests/                       # pytest suite (214 tests; test_audit.py = audit regressions)
Dockerfile  .github/         # container, CI workflow
```

## License

Code: [MIT](LICENSE). CUAD data and the gold labels derived from it (`data/processed/`, `data/raw/CUAD_v1_README.txt`)
stay under CUAD's own license, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) (The Atticus Project).
