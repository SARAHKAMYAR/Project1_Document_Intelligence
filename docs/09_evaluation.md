# Step 9 — Evaluation and benchmarking

> **Note (Step 10):** Value numbers here use the old gold; with the fixed gold, value F1 rises by +0.007 for every config. Value intervals move by at most 0.001. Spans are unchanged, and no decision changes. Old reports: `reports/gold_v1/`. See [docs/10](10_error_analysis_robustness.md) §2.

Status: **done** (Gemma finished only 8 of 20 subset contracts on the free tier: §6). Measured 2026-12-19/20 on the **validation** split
(102 contracts, never used for design until this step). **Test set untouched.**

```bash
.venv/bin/python scripts/step9_driver.py          # all configs, resumes across daily quota resets
.venv/bin/python scripts/step9_eval.py report     # metrics + comparisons from cached answers (no calls)
```
Code: `src/docintel/evaluation/harness.py` (one harness: `Config` → run → measure → log).
Reports: `reports/step9_eval.json` (all metrics, per field, bootstrap), `reports/experiments.jsonl`
(one line per measured config: config, model, prompt version, split, contract-list hash, code hash,
results). Raw answers: `data/interim/step9/llm_cache.jsonl`.

## 1. Rules fixed before running

* Matching criteria: Step 1 §6 (official CUAD span rule, typed value rules) — unchanged.
* Selection on validation; dev was used for design (Steps 3–8). Final numbers come from test, once. (Done in Step 13: [docs/13 §6](13_monitoring.md) — span F1 0.712, value F1 0.846.)
* Every comparison is paired (same contracts) with a 95 % bootstrap interval over contracts.
* Noise floor measured, not assumed: the default config was run twice.
* Models with small daily quotas (3.5 Flash, Gemma) and the 3.4×-more-calls chunk run use a fixed
  20-contract subset (5 per length quartile, seed 9, `data/splits/step9_val_subset.json`), compared
  with the default on the same 20.

## 2. Models available on the free tier (one probe call each, 2026-12-18)

| Model | Result |
|---|---|
| gemini-3.5-flash-lite (default) | works; ≈ 250 requests / day measured |
| gemini-3.1-flash-lite | works; separate quota |
| gemini-3.5-flash | works; small daily quota |
| gemini-2.5-flash-lite | 404 "no longer available to new users" |
| gemma-4-31b-it (open weights) | strict JSON schema refused ("too many states") → runs with JSON mode + schema in the prompt; often 503 busy / 429 per-minute limit |

## 3. Main results (validation, 102 contracts)

| Config | Span P | Span R | **Span F1** | Value P | Value R | **Value F1** | Presence acc. |
|---|---|---|---|---|---|---|---|
| **default** (3.5 Flash-Lite, schema + few-shot, basic glossary, full doc, post-process, verify) | 0.797 | 0.633 | **0.706** | 0.846 | 0.855 | **0.850** | 0.911 |
| default, 2nd run (noise) | 0.791 | 0.635 | 0.704 | 0.850 | 0.862 | 0.856 | 0.919 |
| no glossary | 0.760 | 0.598 | 0.669 | 0.847 | 0.866 | 0.856 | 0.912 |
| zero-shot prompt | 0.768 | 0.616 | 0.684 | 0.881 | 0.864 | 0.873 | 0.899 |
| model 3.1 Flash-Lite | 0.738 | 0.627 | 0.678 | 0.869 | 0.873 | 0.871 | 0.894 |
| no verification | 0.797 | 0.633 | 0.706 | 0.836 | 0.867 | 0.851 | 0.911 |
| no post-processing, no verification | 0.798 | 0.638 | 0.709 | 0.835 | 0.870 | 0.852 | 0.911 |

Differences vs default (95 % CI; **bold** = interval excludes 0):

| Change | Span F1 | Value F1 |
|---|---|---|
| same config again (noise) | −0.017 … +0.013 | −0.005 … +0.015 |
| remove glossary | **−0.056 … −0.017** | −0.003 … +0.014 |
| zero-shot prompt | **−0.042 … −0.001** | −0.001 … +0.054 |
| 3.1 Flash-Lite | **−0.050 … −0.005** | −0.001 … +0.048 |
| remove verification | 0 | −0.006 … +0.007 |
| remove post-processing + verification | −0.001 … +0.007 | −0.005 … +0.008 |

**Subset (20 contracts) — chunking, bigger model, hybrid:**

| Config | Span F1 | Value F1 | Δ span (CI) | Δ value (CI) | Input / output tokens per doc |
|---|---|---|---|---|---|
| default | 0.703 | 0.887 | – | – | 14.1 k / 1.3 k |
| section chunks, merged | 0.717 | 0.871 | −0.023 … +0.054 | −0.035 … +0.003 | 23.0 k / 3.2 k |
| values full + clauses chunks (hybrid) | 0.706 | 0.887 | −0.024 … +0.038 | 0 | 37.2 k / 4.5 k |
| model 3.5 Flash | 0.707 | 0.873 | −0.036 … +0.044 | −0.039 … +0.008 | 14.1 k / 1.5 k |

## 4. Answers to the roadmap questions

| Question | Answer (evidence) |
|---|---|
| Best extraction approach? | One whole-document call with structured output. Chunks and hybrid: no significant gain, value F1 lower, 1.6–2.6× tokens. |
| Best model? | **3.5 Flash-Lite** for clause spans (beats 3.1 Flash-Lite by 0.028, significant). 3.1 Flash-Lite gives slightly better values (n.s.) and is 28 % cheaper. 3.5 Flash: no gain on 20 contracts. Gemma 4 31B (open weights): lower spans on the 8 contracts it finished, 39× slower (§6). |
| Best preprocessing / chunking? | Native text + Step 4 cleaning + full document (Steps 3–4, confirmed here). |
| Best prompting strategy? | schema + few-shot: better spans (+0.022, significant), especially date quotes (agreement date span F1 0.67 vs 0.47). Zero-shot gives better values for parties and agreement dates (+0.023, n.s.). |
| How much context? | The **basic** glossary: +0.037 span F1 (significant) for +3.7 % input tokens; Step 6 showed detailed/selective add nothing. |
| How much does validation improve reliability? | It removes every value the evidence does not state: 4.0 % of found values (22 removed: 13 wrong, 9 right). Value precision 0.836 → 0.846, recall 0.867 → 0.855, F1 unchanged. Removed values become `ambiguous` with evidence and go to review, so nothing is silently lost. Evidence location (post-processing) costs ≤ 0.003 span F1 and gives exact offsets + pages. |
| Best performance–cost trade-off? | Default: $7.33 per 1,000 contracts (paid list price) at 0.706 / 0.850. 3.1 Flash-Lite: $5.26 at 0.678 / 0.871 — choose it only if values matter more than clause spans. |

## 5. Reliability, cost, time (validation, 102 contracts)

| Config | Valid JSON | Raw answers without structural issue | Unsupported values before verification | Documents to review | s / doc (LLM) | $ / 1,000 docs (paid tier) |
|---|---|---|---|---|---|---|
| default | 100 % | 88.2 % | 4.0 % | 43.1 % | 3.9 | 7.33 |
| default 2nd run | 100 % | 85.3 % | 3.3 % | 46.1 % | 3.2 | 7.34 |
| no glossary | 100 % | 86.3 % | 3.5 % | 41.2 % | 3.1 | 7.05 |
| zero-shot | 100 % | 73.5 % | 3.8 % | 49.0 % | 3.7 | 6.80 |
| 3.1 Flash-Lite | 100 % | 81.4 % | 3.6 % | 39.2 % | 2.8 | 5.26 |
| no verification | 100 % | 88.2 % | – | 32.4 % | 3.9 | 7.33 |

* Final outputs: **408 / 408** full `ContractExtraction` objects (4 configs × 102) pass the schema.
* Our own code (cleaning, locating, verifying): **≈ 4 ms per contract** on a laptop CPU; all heavy
  compute is the API call. Actual spend: **$0** (free tier). Prices: official list, read 2026-12-18
  (3.5 Flash-Lite $0.30 / $2.50, 3.1 Flash-Lite $0.25 / $1.50 per 1M input / output tokens;
  3.5 Flash not listed → no estimate).
* `not_processed` fields: 0.5 % (failed calls or no locatable quote).

## 6. Open-weights model (Gemma 4 31B)

Goal: check whether a free open-weights model can replace Gemini 3.5 Flash-Lite. Same prompt, glossary
and pipeline. Gemma refuses the strict schema ("too many states"), so the schema is written into the
prompt (JSON mode). Run on the 20-contract subset (`gemma_partial` in reports/step9_eval.json).

**Only 8 of 20 contracts finished, and that cannot be fixed on the free tier:**

| Reason | Contracts | Can waiting help? |
|---|---|---|
| finished | 8 | – |
| `429` quota `GenerateContentInputTokensPerModelPerMinute-FreeTier` | 9 | **No.** About 15 K input tokens per minute; these contracts alone are larger (largest that worked: 13.8 K) |
| `503` "high demand" (server busy) after 6 tries, on 3 passes and 2 days | 3 | Maybe, later |

So the 8 finished contracts are the **shorter** ones. Comparing with the subset numbers would not be
fair, so both models are scored **on the same 8 contracts**:

| Same 8 contracts | Span F1 | Value F1 | Raw schema compliance | Input / output tokens per doc | Seconds per doc |
|---|---|---|---|---|---|
| default (3.5 Flash-Lite) | **0.810** | 0.942 | 87.5 % | 7.6 k / 1.2 k | **3.5** |
| Gemma 4 31B | 0.738 | **0.950** | 100 % | 10.8 k / 3.2 k | 136.7 |
| Gemma − default (95 % CI) | −0.147 … +0.004 (better in 3 %) | +0.000 … +0.026 (n.s.) | | | |

* Clause spans: Gemma is lower (0.072); the interval just touches 0, so with 8 contracts this is a strong
  hint, not a proof. Values: the same within noise (one false positive fewer).
* Gemma is **39× slower** per contract (answers take 100–215 s) and uses more tokens (schema in the prompt,
  longer answers).
* Engineering lessons, now in `llm.py`: a call with no timeout once hung for 13 hours, so every call
  now has a time limit. Gemma calls run one at a time, ≥ 65 s apart. A per-minute-token 429 is retried
  only once, because waiting cannot fix a request that is too large on its own.

**Decision:** Gemma is not used. On the free tier it cannot process about half of the contracts, it is
much slower, and it shows no gain. Open weights would matter for private contracts (self-hosting);
that was not measured here.

## 7. Changes made during this step (transparent)

* The verifier removed 20 *right* values in the first validation run, because validation contained
  date/duration forms dev did not: blank days `November ___, 2006`, `March 18. 2021`,
  `one (1) twelve-month period` (read as 1 month), `the fifth (5th) anniversary`. Fixed as general
  readers (not per contract). Re-checked on gold for both splits: false alarms dev 2.9 → **2.1 %**,
  validation 4.5 → **2.8 %**; detection unchanged (98.8 % / 98.7 %). After the fix verification
  removes 13 wrong vs 9 right values. Because validation errors drove this fix, the test set is the
  only unbiased check of the verifier.
* The Step 7 "hybrid" idea was tested and dropped (§3).

## 8. Decision — configuration frozen for the final test

| Setting | Value |
|---|---|
| Text | native PDF text → Step 4 cleaning (OCR / multimodal fallback per Step 3) |
| Model | gemini-3.5-flash-lite, temperature 0, thinking "minimal", strict JSON schema |
| Prompt | schema + few-shot (`step5-v1` instructions, dev example pool) |
| Context | basic glossary |
| Chunking | full document, one call |
| Post-processing | on (evidence offsets + pages, normalization) |
| Verification | on (unsupported values → `ambiguous` + review flag); repair only for unusable answers |

Next weak spots for Step 10 (on dev / validation only): value recall of the few-shot prompt
(parties), low-F1 clause types (warranty duration 0.17, exclusivity 0.40, audit rights 0.45,
cap on liability 0.51), and 43 % review rate.
