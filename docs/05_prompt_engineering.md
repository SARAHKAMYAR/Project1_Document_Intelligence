# Step 5 — Prompt Engineering

> **Note (Step 10):** Value numbers here use the old gold; with the fixed gold, value F1 rises by at most +0.005. Spans are unchanged, and no decision changes. Old reports: `reports/gold_v1/`. See [docs/10](10_error_analysis_robustness.md) §2.

Status: **done** (choice to be confirmed on validation in Step 9). Measured 2026-12-18 on **dev** only.

```bash
.venv/bin/python scripts/step5_prompts.py --docs 20     # 120 free Gemini calls, cached
```
Code: `src/docintel/prompts.py` (strategies, JSON Schemas, example builder, answer parser),
`src/docintel/llm.py` (cached Gemini client), tests in `tests/test_prompts.py`.

## 1. Setup

* Model Gemini 3.5 Flash-Lite, temperature 0, whole cleaned document in one call (Step 4 default).
* 15 fields: 9 value fields (document name, parties, 3 dates, renewal, notice, governing law,
  warranty duration) + 6 clause fields (anti-assignment, license grant, cap on liability,
  termination for convenience, audit rights, exclusivity).
* 20 dev contracts, 5 from each length quartile (seed 5). 40 other dev contracts form the
  **example pool**; the eval contracts never appear in examples.
* All strategies return the same JSON keys and types (Gemini structured output), so they are
  scored the same way: quotes with the official CUAD matcher, values with the typed scorer.

| Strategy | What the model gets | Instruction size |
|---|---|---|
| zero_shot | field names + CUAD one-line descriptions; bare JSON Schema | 2.1 k chars |
| few_shot | zero_shot + 14 worked examples (real dev excerpts + gold answers) | 9.7 k |
| schema_guided | detailed definitions, normalization and status rules, schema with descriptions | 4.3 k |
| schema_few_shot | schema_guided + the same 14 examples | 12.0 k |

Examples are picked automatically (closest to 250 chars). Two CUAD label problems showed up and
are filtered: excerpts with hidden text (`a duration of * years` is labelled *Perpetual*) and
document titles made of two glued names.

## 2. Normalization test — same meaning, different words

10 tiny synthetic contracts (effective date March 3, 2021) state the end of the term in different
ways: the 5 roadmap expressions ("12 months", "valid for one year", "a period of twelve months",
"until one year after signing", "a one-year agreement") plus "three (3) years from the Effective
Date", "twenty-four (24) months", "the second anniversary thereof", a fixed date and "in perpetuity".
The model returns `derivation {anchor, offset}`; **our code computes the date** (deterministic).

| zero_shot | few_shot | schema_guided | schema_few_shot |
|---|---|---|---|
| 10 / 10 | **7 / 10** | 10 / 10 | 10 / 10 |

few_shot failed by **copying the example**: its only expiration example is "perpetual", so it
answered `kind: perpetual` while also giving the right offset. Examples without rules can mislead.

## 3. Results on 20 dev contracts

| Strategy | Span P | Span R | **Span F1** | Value P | Value R | **Value F1** | Presence acc. | Invalid fields | Input tok/doc | s/doc |
|---|---|---|---|---|---|---|---|---|---|---|
| zero_shot | 0.73 | 0.57 | 0.639 | 0.86 | 0.86 | 0.862 | 0.893 | 2 / 300 | 13.1 k | 6.6 |
| few_shot | 0.77 | 0.56 | 0.647 | 0.84 | 0.82 | 0.830 | 0.883 | 0 / 300 | 14.9 k | 6.5 |
| schema_guided | 0.76 | 0.57 | 0.648 | 0.86 | 0.87 | 0.863 | 0.897 | 2 / 300 | 13.7 k | 6.3 |
| **schema_few_shot** | **0.79** | 0.56 | **0.657** | **0.88** | **0.88** | **0.881** | **0.913** | 3 / 300 | 15.6 k | 5.4 |

Paired bootstrap over contracts (2,000 resamples), 95 % interval of the F1 difference:

| Comparison | Span F1 | Value F1 |
|---|---|---|
| few_shot − zero_shot | −0.03 … +0.05 | −0.07 … +0.00 (worse in 97 %) |
| schema_guided − zero_shot | −0.03 … +0.04 | −0.03 … +0.03 |
| schema_few_shot − zero_shot | −0.02 … +0.05 | −0.01 … +0.05 (better in 93 %) |
| schema_few_shot − schema_guided | −0.03 … +0.05 | −0.00 … +0.05 (better in 94 %) |

## 4. Findings

1. **Format first.** Before a deterministic country fix, zero_shot wrote "United States" / "U.S.A."
   instead of ISO codes in 18 of 20 governing-law answers → value F1 **0.78**. With the fix
   (`prompts._country`, now part of parsing) it reaches **0.86**, equal to schema_guided. The
   detailed rules mostly bought format, which a 5-line rule also buys.
2. **More text is not automatically better.** schema_guided (2× the instructions) = zero_shot.
   few_shot alone is *worse* on values (imitation, §2).
3. **Rules + examples together** give the best point estimate on every metric (value F1 0.88,
   span precision 0.79, presence 0.91) at +19 % input tokens and no extra time — but the gain
   is **not proven** on 20 contracts (intervals touch 0).
4. **Quote length drives span scores for dates.** Gold date spans are short ("June 21, 1999");
   a full sentence fails Jaccard ≥ 0.5. Agreement-date span F1: 0.44 (zero_shot) → 0.74 with
   examples that show short quotes. The value was right in both cases.
5. **Span recall is the weak point (≈ 0.56 for all prompts).** Prompt wording does not move it;
   Step 4 showed section chunks raise it, Step 6 (context) is the next lever.

## 5. Decision

* Default prompt: **schema_few_shot** (`step5-v1`) — best on every measured number, rules prevent
  the example-copying failure, cost +19 % input tokens (free tier: $0).
* Keep zero_shot as the cheap baseline for ablations in Step 9.
* Country-name normalization is a deterministic post-processing rule (moves to Step 7 module).
* Confirm the choice on **validation** together with the Step 4 chunking choice.

Limits: 20 contracts, 15 of 41 fields, one model, one run per prompt (temperature 0).
