# Step 8 — Schema validation and factual verification

> **Note (Step 10):** Numbers here use the old gold; with the fixed gold, rates change by at most 0.0004. Spans are unchanged, and no decision changes. Old reports: `reports/gold_v1/`. See [docs/10](10_error_analysis_robustness.md) §2.

Status: **done**. Measured 2026-12-18 on **dev** (rules designed) and **validation** (rules checked).
No test data used.

```bash
.venv/bin/python scripts/step8_gold_check.py   # verifier vs CUAD gold, no LLM (free)
.venv/bin/python scripts/step8_validate.py     # 20 dev answers: structure, facts, repair, review
```
Code: `src/docintel/validate.py`; tests: `tests/test_validate.py`.
Reports: `reports/step8_gold_check.json`, `reports/step8_validate.json`; final schema objects:
`data/interim/step8/extractions/*.json` (all 41 fields, review status).

## 1. Two layers, kept apart

| Layer | Question | Checks | Done by |
|---|---|---|---|
| **Structural** | does the answer have the right *form*? | valid JSON; all fields present; valid status; value types and formats (dates, ISO countries, durations); status ↔ value ↔ quotes consistent; missing = explicit status, never a missing key | `check_structure()` on the raw answer + Pydantic schema (Step 1) on the final object |
| **Factual** | does the *contract* say it? | evidence exists (`document[start:end] == text`, text hash stored); the evidence **states** the value; quotes not in the contract counted | `verify()` (deterministic readers, no LLM) |

An answer can be structurally perfect and factually wrong ("found, 2019-10-31" with a quote that says
nothing about that date) — so both are reported separately.

**What verification does with an unsupported value:** removes it (value → null, status
`ambiguous`, evidence kept, note says why) and raises a review flag. List fields drop only the
unsupported items (a party name that is not in the contract). Nothing is guessed.

**How "supports" is decided** (per value type): date readers (`April 6, 1999`, `6th day of April,
1999`, `4/6/99`, OCR forms like `18t h day`), duration readers (`five (5) years`, `a thirty-day`,
`month to month`, `annually`), names (fuzzy ≥ 90), places (state names, country names/adjectives:
"PRC", "English law"). Derived values are supported if anchor date + a stated duration gives the
value (± 1 day). `effective_date` quoted as "the date first above written" is checked against the
agreement-date evidence. `perpetual` = the evidence states no fixed end date.

## 2. Is the verifier itself right? (CUAD gold, no LLM)

* **False alarm:** gold value + its own gold spans must be *supported*.
* **Detection:** each gold value is changed into a plausible wrong one (other year, doubled
  duration, another contract's party, another state, other title, "perpetual" instead of a date)
  and must be *unsupported*.

| Split | Gold values supported | False alarms | Wrong values detected |
|---|---|---|---|
| dev (rules tuned here) | 2,137 / 2,200 | **2.9 %** | **98.7 %** (2,086 / 2,114) |
| validation (not used for tuning) | 686 / 718 | **4.5 %** | **98.7 %** (679 / 688) |

First version: false alarms 6.3 % / 7.6 %. Fixed on dev only: OCR-split ordinals, `April 15 , 2010`,
"a thirty-day" read as "a" = 1, country names, "date first above written", no-fixed-end = perpetual.
One rule *reduced* detection ("unless sooner terminated" counted as perpetual → wrong expirations
caught only 119 / 150 = 79 %); removed, now 139 / 150 = 93 %.

Remaining false alarms are mostly fair: the value is not written in that span ("renew for terms of
the same duration", "120 prior" with no unit, term tied to another agreement) — a reviewer should
see them. Some are **CUAD gold errors** the verifier exposes: text "November 11, 2005" vs gold
11-**18**; text "7th day of **September**, 1999" vs gold **July**; text "September 17, 2008" vs gold 18.

## 3. Real answers (Step 6/7 default, same 20 dev contracts)

| Measure | Result |
|---|---|
| Raw answers with no structural issue | 16 / 20 (6 invalid values, 2 "found" without value; 0 broken JSON, 0 missing fields) |
| Unsupported values found | 5 (+ 1 quote not in the contract) |
| Found values with gold: supported & right / supported & wrong / unsupported & wrong / unsupported & right | 95 / 9 / 3 / **0** |
| Hallucinated values (not stated in evidence) | 3 of 107 before → **0 after** (within the 98.7 % detector) |
| Value precision | 0.906 → **0.927** |
| Value F1 | 0.762 → **0.769** (95 % CI +0.000 … +0.019) |
| Span F1 | 0.664 → 0.664 |

"Supported but wrong" (9) are mostly **scorer / gold differences**, not model errors: titles
"CONSTRUCTION AND MAINTENANCE" vs gold "&", gold typo "VIRTUALNETWORK", gold "OPERATIONS" vs text
"OPERATION", gold date ≠ text date. Real ones: a stated date that is not the main term.

## 4. Bounded repair (retry with the problem list)

Experiment: every answer with any problem got **one** correction call; the new answer was kept only
if it had fewer problems.

| | Result |
|---|---|
| Answers sent to repair | 7 / 20 |
| Repaired answer accepted | 5 |
| Problems | 14 → 3 |
| Value F1 / span F1 | 0.769 → 0.769 / 0.664 → 0.663 |
| Documents needing review | 9 → 9 |
| Cost | ≈ +44 % tokens (14.4 k → 20.7 k per doc on average) |

Repair turned "invalid value" into the same `ambiguous` the verifier already gives, and replaced
removed values with `ambiguous` — **no new correct value**.

**Decision:** repair runs only for **unusable answers** (broken JSON, missing fields, bad status:
`REPAIR_CODES`), max 1 correction call (+ max 5 transport retries in `llm.py`). Unsupported values
are handled by verification, which is free and deterministic. (0 of the 20 dev answers needed it.)

## 5. Review routing

`needs_review` if any in-scope field is `ambiguous` / `conflicting` / `not_processed`, has an
unsupported value, or a cross-field rule fires (Step 1 rules). Out-of-scope CUAD fields are
`not_processed` with the note "not in the extraction scope" and raise no flag.

| | Result |
|---|---|
| Documents `needs_review` | 9 / 20 |
| Flags | 16 ambiguous, 3 unsupported, 1 not processed |
| Flagged value fields that are wrong | 3 / 5 |
| Wrong value fields that are flagged | **3 / 16** |

Review flags are **precise but not complete**: they catch values the contract does not state; they
cannot catch (a) values the model missed (`not_found` when gold has one) or (b) a stated but wrong
choice (another date in the same clause). Those need confidence estimates / a second opinion —
measured in Step 9, not claimed here.

## 6. Decision

* Structural check + factual verification **always on**; unsupported values are removed, not kept.
* Repair only for unusable answers (1 call).
* Every output is a full schema-valid `ContractExtraction` with `text_sha256`, verified evidence and
  a review status.
* Known limits: verifier misses ~1.3 % of wrong values; flags find 3 / 16 errors on dev; 20 contracts.
