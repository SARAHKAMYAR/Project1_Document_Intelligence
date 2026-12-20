# Step 6 — Context Engineering (legal glossary)

> **Note (Step 10):** Value numbers here use the old gold; with the fixed gold, value F1 rises by at most +0.006. Spans are unchanged, and no decision changes. Old reports: `reports/gold_v1/`. See [docs/10](10_error_analysis_robustness.md) §2.

Status: **done**. Measured 2026-12-18 on **dev** only.

```bash
.venv/bin/python scripts/step6_context.py              # 4 context configs x 20 contracts (80 calls, cached)
.venv/bin/python scripts/step6_repeat.py --configs none basic   # noise check (second run, 40 calls)
```
Code: `src/docintel/glossary.py` (19 entries + `context()`), `src/docintel/evaluation/report.py`
(shared scoring + paired bootstrap), tests in `tests/test_glossary.py`.

## 1. The glossary

One entry per extracted field (15, aligned 1:1 with CUAD categories) + 4 concepts CUAD does **not**
annotate. Each entry: definition, other wordings, a short example (written for the glossary, not
copied from CUAD), "not this" disambiguation rules, and trigger patterns for selective use.

| Concept from the roadmap | In CUAD? | Glossary role |
|---|---|---|
| Governing law | yes (`governing_law`) | field entry |
| Renewal term | yes (`renewal_term`) | field entry |
| Termination | partly: only *for convenience* and *notice to terminate renewal* | field entries + "termination for cause" as disambiguation |
| Force majeure | **no** | disambiguation only; scoring would need our own annotations |
| Indemnification | **no** | disambiguation only ("shifts liability, is not a cap"); needs own annotations |
| Confidentiality | **no** | disambiguation only |

## 2. Evidence used to write it (dev contracts outside the eval sample)

* Error analysis of the Step 5 best prompt: false "termination for convenience" on sentences that
  *forbid* it or describe non-renewal; termination rights quoted as expiration; quotes that stop
  before "except ..." in anti-assignment clauses.
* Wording counts on 286 design contracts: **44 %** of CUAD *Cap on Liability* spans exclude damage
  types (consequential, indirect…), only 25 % state an amount; only **7 %** of *Termination for
  Convenience* spans contain "convenience" (34 % "at any time", 82 % "notice").

## 3. Setup

Fresh sample: 20 dev contracts (5 per length quartile, seed 6), none from the Step 5 eval set, the
example pool, or the design analysis. Prompt = Step 5 default (schema_few_shot), plus:

| Config | Context added | Chars | Input tokens / doc |
|---|---|---|---|
| none | – | 0 | 12.6 k |
| basic | one-line definition per field | 2.3 k | 13.1 k (+4 %) |
| detailed | all 19 full entries | 9.3 k | 14.7 k (+17 %) |
| selective | full entries whose trigger matches the contract (keyword rule, no vector DB) | 6.5 k avg | 14.1 k (+12 %) |

## 4. Results (20 contracts)

| Config | Span P | Span R | **Span F1** | **Value F1** | Presence | s / doc |
|---|---|---|---|---|---|---|
| none | 0.78 | 0.54 | 0.640 | 0.750 | 0.900 | 5.7 |
| basic | 0.81 | 0.58 | 0.675 | 0.762 | 0.910 | 6.3 |
| detailed | **0.84** | **0.69** | **0.758** | **0.907** | 0.917 | 6.1 |
| selective | 0.80 | 0.58 | 0.672 | 0.755 | 0.903 | 5.9 |

**But one contract decides the "detailed" lead.** *Teleglobe* (APCN 2 cable agreement) has
**45 parties**. With detailed context the model listed all 45; with none / basic / selective it said
"ambiguous — parties are in Schedule A" and listed 0. Selective context contained the *same* parties
entry and still failed, so the win is not caused by the glossary text.

Without Teleglobe (19 contracts; `without_outlier` in reports/step6_context.json):

| Config | Span F1 | Value F1 | Span F1 vs none (95 % CI) |
|---|---|---|---|
| none | 0.694 | 0.884 | – |
| basic | **0.737** | **0.900** | **+0.007 … +0.076** (better in 99 %) |
| detailed | 0.737 | 0.894 | −0.005 … +0.093 |
| selective | 0.731 | 0.892 | +0.000 … +0.073 |

Biggest field gains from the glossary (span F1, none → basic): renewal term 0.43 → 0.71, notice to
terminate renewal 0.40 → 0.73, exclusivity 0.18 → 0.33, warranty duration 0.00 → 0.29.

## 5. Noise check — the same config twice

Gemini at temperature 0 is **not deterministic**: 0 / 20 (none) and 1 / 20 (basic) answers were
identical between two runs.

| Config | Run 1 span F1 | Run 2 span F1 | Run 1 value F1 | Run 2 value F1 |
|---|---|---|---|---|
| none | 0.640 | 0.625 | 0.750 | 0.745 |
| basic | 0.675 | 0.669 | 0.762 | 0.722 |

Same-config differences: ≈ 0.01–0.02 span F1, up to 0.04 value F1. The basic − none gain
(+0.035 and +0.043 in the two runs) is larger than the span noise; the value differences are not.

## 6. Decision

* Default context: **basic glossary** — the cheapest config with the full measured gain (+0.04 span
  F1, reproduced in two runs) for +4 % input tokens.
* **Detailed**: no extra gain on 19 / 20 contracts, +17 % tokens. Kept for the Step 10 case of very
  long party lists, to test on purpose.
* **Selective / retrieval: not justified** — no gain over basic, more tokens. No vector DB.
* Every later comparison must account for **run-to-run noise** (≈ 0.02 F1 on 20 contracts):
  report repeated runs or wider samples before claiming a win.
* Concepts CUAD does not annotate (force majeure, indemnification, confidentiality, termination for
  cause) stay disambiguation-only; scoring them needs our own reference annotations.

Limits: 20 contracts, 15 fields, one model; Teleglobe shows single long documents can swing results.
