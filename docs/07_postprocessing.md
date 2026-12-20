# Step 7 — Post-processing and aggregation

> **Note (Step 10):** Value numbers here use the old gold; with the fixed gold, value F1 rises by at most +0.006. Spans are unchanged, and no decision changes. Old reports: `reports/gold_v1/`. See [docs/10](10_error_analysis_robustness.md) §2.

Status: **done**. Measured 2026-12-18 on **dev** only (same 20-contract sample as Step 6).

```bash
.venv/bin/python scripts/step7_postprocess.py      # gold check + full doc + 63 chunk calls (cached)
```
Code: `src/docintel/postprocess.py`; tests: `tests/test_postprocess.py`. Report: `reports/step7_postprocess.json`.

## 1. What the module does

| Stage | Rule | Why |
|---|---|---|
| Locate | quote -> span of the **original** contract text: exact, then normalized (quotes, dashes, spaces), then fuzzy (≥ 85, widened to whole words) | evidence must be verbatim with offsets + page (Step 4: ~10 % near-copies) |
| Split | a quote joined with `[...]` / `...` becomes one span per piece | the model glues pieces; a glued quote is not in the contract |
| Reject | quotes that cannot be located are **dropped**, never invented; a field with no locatable quote becomes `not_processed` | no unsupported answers |
| Deduplicate | same span or ≥ 80 % inside a longer kept span | chunk overlap repeats clauses |
| Normalize | country names -> ISO (`United States` -> `US`), canonical state names, whitespace; party names deduplicated **only if identical** (ignoring case) | deterministic, no meaning change |
| Merge parts | lists (parties, governing law): union. Single values: equal or compatible (partial date that agrees with a full date) merge; different values -> `conflicting` with all candidates + evidence, or `prefer_first` for preamble fields (title, parties, dates) with the alternatives in the note | nothing dropped silently |
| Derive | expiration "N years from effective date" computed after merging, with merged anchor dates | anchor may be in another chunk |

## 2. Normalization never changes meaning (checked on all CUAD gold values)

Every gold value of all 510 contracts went through `normalize_value()` and was scored again.

| Gold values | Still correct | Gold list repeats a name | Broken |
|---|---|---|---|
| 2,834 | 2,828 | 6 | **0** |

The first version broke 10: it merged party names with `normalize_name`, which treats
"Adaptimmune **LLC**" and "Adaptimmune **Limited**", or the person "Kathy Ireland" and the company
"Kathy Ireland, Inc.", as one. They are different legal entities -> only identical names merge now.
Impossible dates (Feb 30) are already rejected by the schema.

## 3. Full document: raw answers vs post-processed (Step 6 default, 20 contracts)

| | Span P | Span R | Span F1 | Value F1 |
|---|---|---|---|---|
| raw model quotes | 0.807 | 0.580 | 0.675 | 0.762 |
| post-processed (verifiable evidence) | 0.80 | 0.57 | 0.664 | 0.762 |

* Quotes located: 236 exact, 1 normalized, 6 fuzzy; **1 not found** (dropped). 4 duplicates removed.
* All evidence spans: offsets exact (`text == original[start:end]`) and page known (237 / 237).
* Cost of verifiable evidence: −0.011 span F1 (95 % CI −0.027 … +0.002, inside the run-to-run noise
  of Step 6). Causes: quotes the model paraphrased (not in the contract) and page footers inside a
  clause in the original text. First version lost 0.018; splitting `[...]` quotes and whole-word
  fuzzy edges recovered most of it.

## 4. Full document vs section chunks (4k tokens + 400 overlap, merged)

| 20 contracts | Span P | Span R | Span F1 | Value F1 | Input tok / doc | Output tok / doc | s / doc |
|---|---|---|---|---|---|---|---|
| full document | 0.80 | 0.57 | 0.664 | 0.762 | 13.1 k | 1.3 k | 6.3 |
| chunks, merged | 0.78 | 0.74 | 0.759 | 0.856 | 20.7 k | 3.0 k | 14.1 |

Again the 45-party contract (Teleglobe) decides the lead: the chunk containing its signature list
lists all parties. **Without it (19 contracts; `part3_chunks.without_outlier` in reports/step7_postprocess.json):**

| 19 contracts | Span P | Span R | Span F1 | Value P | Value F1 |
|---|---|---|---|---|---|
| full document | 0.81 | 0.65 | 0.724 | 0.91 | **0.900** |
| chunks, merged | 0.76 | 0.72 | 0.742 | 0.84 | 0.856 |
| chunks − full (95 % CI) | | | −0.017 … +0.053 | | −0.094 … +0.010 |

* Chunks find **more clauses** (recall +0.07; license grant, exclusivity, audit gain most) but add
  **more false alarms** (precision −0.05) and **worse values** (a chunk sees the term without the
  start date, or a renewal clause without the main term).
* Merge statistics: 17 duplicate spans removed, 3 conflicts (2 titles, 1 agreement date); `flag`
  and `prefer_first` score the same (±0.002).
* Cost: ×1.6 input tokens, ×2.3 output tokens, ×2.2 time.

## 5. Decision

* **Post-processing always on**: every answer now carries verified evidence (offsets + page) for
  −0.011 F1 that is within noise.
* **Full document stays the default.** Chunks gain is not proven for clauses and hurts values, at
  ~2× cost. A hybrid (values from full document, clause spans from chunks) is a candidate to test in
  Step 9 with more contracts — not adopted now.
* Merge policy for chunked mode: `prefer_first` for preamble fields (title, parties, dates), `flag`
  (status `conflicting`, all candidates kept) for everything else.

Limits: 20 dev contracts, one model, Step 6 showed ≈ 0.02 F1 run-to-run noise.
