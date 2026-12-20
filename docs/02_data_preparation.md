# Step 2 — Data Exploration and Preparation

> **Note (Step 10):** The party-name parser described here was fixed in Step 10: a name with brackets, such as 'Fonterra (USA) Inc.', was cut at the first bracket. That affects 14 dev / 7 validation / 5 test gold names. See [docs/10](10_error_analysis_robustness.md) §2.

Status: **complete**. Rebuild everything with:

```bash
.venv/bin/python scripts/profile_pdfs.py      # ~50 s, PDF text-layer profile
.venv/bin/python scripts/prepare_data.py      # ~20 s, split + gold values + profile
.venv/bin/python scripts/verify_span_eval.py  # ~30 s, our span scorer vs official evaluate.py
.venv/bin/python -m pytest -q                 # 82 tests
```

Input: `CUAD_v1.zip` (105.9 MB), extracted to `data/raw/cuad_v1/CUAD_v1/` (git-ignored).
§1–7 were first measured by hand on 2026-12-10; §8–13 (2026-12-11) are produced by the
scripts above, and `reports/data_profile.json` holds every number. Running
`prepare_data.py` twice gives byte-identical outputs (checked with sha256).

## 1. Completeness and integrity — ✅ full release

| Item | Expected (README) | Found |
|---|---|---|
| Zip CRC test | – | no errors |
| `master_clauses.csv` | 511 × 83 | 511 × 83, no ragged rows |
| `CUAD_v1.json` (SQuAD 2.0 style) | 1 | 1, version `aok_v1.0`, 510 docs × 41 questions |
| Label-report Excel files | 28 | 28 |
| Contract PDFs | 510 | 510 (199 `.pdf`, 311 `.PDF`) |
| Contract TXTs | 510 | 510 |
| Answer spans in JSON | "> 13,000 labels" | 13,823 |

* **Span offsets are exact:** for all 13,823 spans, `context[answer_start : answer_start+len(text)] == text`
  (0 mismatches). `is_impossible` agrees with empty answers in every case. No span contains
  the `<omitted>` marker — the JSON already stores the pieces as separate spans.
* **JSON context = TXT file:** for 509/510 docs the JSON context is byte-identical to the TXT
  file; the remaining one (`LECLANCHÉ S.A. ...`) is the same file under a different Unicode
  normalization (NFC vs NFD in the name). → offsets in our output can refer to the TXT text.

## 2. Corrections to the Step 1 design

1. **The "33 vs 32 Yes/No" discrepancy is resolved — and it matters.** The CSV has 33 Yes/No
   answer columns because **`Warranty Duration-Answer` contains only `Yes`/`No`**, not a
   duration (75 Yes / 435 No). So CUAD has *no normalized gold value* for warranty duration.
   → `warranty_duration` keeps its duration value in the schema, but value-level scoring now
   requires our own annotations (`has_cuad_value_gold = False` in the registry). Presence and
   span are still scored against CUAD.
2. **`Notice to Terminate Renewal` has a gold answer**, but the column is named
   `Notice Period To Terminate Renewal- Answer` (space before "Answer"), so a naive
   `endswith("-Answer")` parse finds only 40 answer columns. The loader must map columns
   explicitly.
3. **CUAD's names differ from the README's** in casing and wording (`Price Restrictions`,
   `Rofr/Rofo/Rofn`, `Ip Ownership Assignment`, `Affiliate License-Licensor`,
   `Unlimited/All-You-Can-Eat-License`, `Notice Period To Terminate Renewal`). We need a
   CSV/JSON-name → field-key mapping in the registry (Step 2).

## 3. Gold-answer format problems (the value evaluator must normalize these)

| Column | Measured issue |
|---|---|
| Agreement / Effective / Expiration Date | Mostly **2-digit years** (`9/99/99` pattern: 207 of 510 agreement dates). Needs a documented century rule. Redactions as `[]` in any position, incl. `[ ]` and `99[]`. A few cells hold two dates separated by `;`. |
| Expiration Date | `perpetual` (61) and `Perpetual` (5) — casing differs. |
| Renewal Term | Free-ish text: `successive 1 year`, `Successive 1 year`, typos `succesive`/`succsive`/`successine`, `three (3) years`, `4 years, 6 months`, `perpetual, 11/15/2014`, dates instead of durations, `2 5 years`, `10 1 years`. |
| Governing Law | Mostly US state names (`New York` 97); also `People's Republic of China`, `Ontario, Canada`, `England; Wales`, `England, United Kingdom; Wales, United Kingdom` → multiple jurisdictions occur and must be representable. |
| Parties | `;`-separated, defined terms in straight **and** curly quotes, sometimes several defined terms per party, sometimes a collective clause ("...collectively as the Parties"). |
| Blank answers | e.g. Effective Date blank in 151 docs, Expiration 181, Renewal 347 — consistent with "no clause" but to be cross-checked against the context columns. |

Gold coverage (docs with ≥1 span, of 510): Document Name 510, Parties 509, Agreement Date 470,
Governing Law 437, Expiration 413, Effective 390 … Price Restrictions 15, Source Code Escrow 13.
**Strong class imbalance:** 10 categories have fewer than 40 positive contracts, so their
per-category F1 will be noisy on a ~100-contract test set.

## 4. Documents

* **Length (chars of TXT):** min 645, median 32,861, p95 161,626, max 338,211
  (≈ median 8k, max ≈ 85k tokens using a rough 4 chars/token estimate — to be measured
  with the actual tokenizer in Step 4).
* **Pages (PDF metadata):** min 1, median 11, p95 60, max 154, total 9,348 pages.
  1–5 pages: 121 · 6–20: 248 · 21–50: 106 · >50: 35.
* 13 TXTs are under 2,000 chars (e.g. joint filing agreements).
* 209 TXTs contain non-ASCII characters (curly quotes, accents); no Unicode replacement chars.
* Not yet checked: which PDFs are scanned images vs machine-readable (needed for Step 3).

## 5. Duplicates and leakage risks

* **1 exact duplicate:** `ADUROBIOTECH,INC_06_02_2020-EX-10.7-CONSULTING AGREEMENT` and `...(1)`.
* **6 further near-duplicate pairs** (8-word-shingle Jaccard ≥ 0.5), e.g. the same IP agreement
  filed by ArmstrongFlooring twice (0.81), China Real Estate Information Corp / Leju (0.89),
  two Ideanomics content licenses (0.71), a NETGEAR agreement and its amendment (0.61).
  → Each pair must land in the **same** split; Step 2 will group them before splitting.

## 6. File-name inconsistencies

The CSV `Filename` column does not match the files for 11 contracts: trailing spaces,
`&`/`'` replaced by `_` in file names, an NFC/NFD `É`, and one CSV entry ending in `.PDF'`.
All but that one resolve with normalization; the join key should be the JSON `title`
(identical to TXT names), with an explicit alias table for the CSV.

## 7. Official train/test partition — ✅ obtained

Downloaded `data.zip` (18.3 MB) from `The-Atticus-Project/cuad` (the repo moved from
`TheAtticusProject`), pinned to commit `67faa0e6023b04fcaae6cc09497ab00e5d63a2a2`.

**This is the latest version** (checked 2026-12-10): `main` is the only branch, the repo has
no releases or tags, its last commit is `67faa0e` (2021-10-21, readme only), and `data.zip`
was changed in exactly one commit (`7aad649`, 2021-03-11). The local file's git blob hash
(`1ae94ff0…`) equals the blob in the latest commit. Also fetched from the same commit:
`evaluate.py` (official span matcher), `category_descriptions.csv`, `readme.md`.

File hashes:
sha256 `f8161d18…b999a`. Extracted to `data/raw/cuad_split/` (git-ignored). The contract-level
manifest is saved in [`data/splits/official_split.json`](../data/splits/official_split.json)
with file hashes, so later steps need only that file.

| Check | Result |
|---|---|
| `CUADv1.json` in data.zip vs release `CUAD_v1.json` | byte-identical |
| Train / test contracts | **408 / 102**, no overlap, union = all 510 |
| Contract text in split files vs release | identical for all 510 |
| Test labels vs release | identical for all 102 (41 questions each, 2,643 spans) |
| Train labels vs release | identical for all 408 (11,180 spans) after mapping ids |
| Spans train + test | 11,180 + 2,643 = 13,823 = release total |

Format difference to handle in the loader: `train_separate_questions.json` splits each
multi-span answer into separate questions (`<title>__<Category>_<n>`, one answer each, 41–112
questions per contract), while `test.json` uses one question per category with all spans.
We will load **labels from the release** and use the split files **only for membership**.

### Leakage across the official split

Of the 7 duplicate/near-duplicate pairs, 6 are entirely inside train. **One crosses the
split:** `IdeanomicsInc_20151124_8-K_EX-10.2…Content License` (**test**) and
`IdeanomicsInc_20160330_10-K_EX-10.26…Content License` (**train**), 8-gram Jaccard 0.71.

We do not move it, because the roadmap requires the official test set unchanged. Because this
project does not train model weights, leakage can happen only through anything taken from
train documents: few-shot examples, glossary examples, prompt tuning. So:
1. The train-side Ideanomics contract is **excluded from few-shot / glossary example pools**.
2. Final results are reported on all 102 test contracts **and** on 101 contracts without
   the overlapping one, so its effect is visible.
3. Exact/near duplicates inside train are grouped so that the dev/validation split
   (Step 2) never separates a pair.


## 8. Data loader (`src/docintel/data/cuad.py`)

One `Contract` object per contract: text, gold spans (with offsets), raw CSV answers, PDF/TXT
paths, contract type. Joins are by JSON title and fail loudly if not 1:1.

* All 510 contracts join to TXT, PDF and CSV row. Two fixes were needed: `_` and `&`
  must map to the same key (`STRATEGIC SALES _ MARKETING` vs `SALES & MARKETING`), and one
  PDF has an extra suffix (`..._Development Agreement_Option Agreement.pdf`) → explicit alias.
* Contract types from PDF folders (28 spellings) map to the README's 25 types; the counts
  match the README table exactly (e.g. Maintenance 34, License 33).
* 13,823 spans, 0 offset errors; TXT text == JSON text for all 510 (after NFC).

## 9. Evaluation logic verified against official `evaluate.py`

Two separate scorers, as decided in Step 1:

| What | Scorer | Rule |
|---|---|---|
| Clause location | `evaluation/spans.py` | exact port of CUAD `get_jaccard` + `compute_precision_recall` |
| Normalized value | `evaluation/values.py` | typed exact comparison (Step 1 §6.3) |

**Why two:** Jaccard says the model looked at the right text, not that the fact is right.
`"the laws of the State of Nevada"` vs `"... Delaware"` has Jaccard **0.67** → a span match,
but the value is wrong. This case is a unit test.

**Verification** (`scripts/verify_span_eval.py`, also run by pytest): the official module and
ours are run on CUAD `test.json` (102 contracts, 4,182 questions, 2,643 gold spans) with six
prediction sets: perfect, empty, truncated spans, noise + extra spans, whitespace/case/
punctuation variants, long predictions containing the gold (Parties rule).

| Prediction set | Official P / R | Ours P / R | Questions differing |
|---|---|---|---|
| perfect | 1.0000 / 1.0000 | 1.0000 / 1.0000 | 0 / 4,182 |
| empty | – / 0.0000 | – / 0.0000 | 0 |
| truncate | 0.7018 / 0.6973 | 0.7018 / 0.6973 | 0 |
| noise | 0.3612 / 0.6557 | 0.3612 / 0.6557 | 0 |
| whitespace | 0.9389 / 0.7972 | 0.9389 / 0.7972 | 0 |
| parties | 0.6804 / 0.7556 | 0.6804 / 0.7556 | 0 |

Found while verifying:
1. **Official quirks we copy on purpose:** only `" "` splits words (a newline does not), double
   spaces create an empty token, matching is not one-to-one, `""` predictions are dropped in
   `get_preds`.
2. **A bug in the official per-category filter:** it selects questions with
   `category in question_id`. One test contract's title contains "Insurance", so the official
   "Insurance" score also includes that contract's other 40 questions. We use the exact
   category; the script proves the rest of the logic is identical by also reproducing the
   official filter. Overall scores are not affected.
3. **AUPR not used:** the official headline metric needs a confidence per answer. LLM outputs
   have no calibrated confidence, so we report P/R/F1 at one operating point (the official
   `compute_precision_recall`).

## 10. Gold values (`src/docintel/data/gold_values.py`)

CSV answers → typed values (same pydantic types as our output) → `data/processed/gold_values.jsonl`.
Each answer gets one status; only `value` and `absent` are scored, the rest are counted.

| Field | value | absent | unresolved | redacted | inconsistent | unparseable |
|---|---|---|---|---|---|---|
| document_name | 510 | 0 | 0 | 0 | 0 | 0 |
| parties | 509 | 1 | 0 | 0 | 0 | 0 |
| agreement_date | 457 | 38 | 7 | 6 | 2 | 0 |
| effective_date | 351 | 117 | 34 | 5 | 3 | 0 |
| expiration_date | 323 | 95 | 86 | 4 | 2 | 0 |
| renewal_term | 157 | 331 | 16 | 2 | 3 | 1 |
| notice_to_terminate_renewal | 99 | 398 | 11 | 1 | 1 | 0 |
| governing_law | 428 | 70 | 6 | 2 | 3 | 1 |

* **unresolved** = clause marked, no answer. Sampling shows these are values that cannot be
  computed from the contract ("for the term of the LSA", "the earliest of …", "[***] years").
  That is exactly our `ambiguous` status; they are good test cases for Step 8.
* **2-digit years:** 975 date answers use them. Measured years are only 00–45 and 90–99, so
  `yy < 50 → 20yy` has no ambiguous cases. One date is day/month (`31/01/2025`) and is swapped.
* **Parties:** 144 items are collective references (`OntoChem and Stryker (collectively the
  "Parties")`). We keep the real names, drop the reference, and add a name from a collective
  item only if it looks like a legal entity and is new (9 cases, all checked by hand).
* **Governing law** became a **list** in the schema: 13 contracts name several laws
  (`Texas; Singapore; Belgium`). Non-places are dropped with a note
  (`the state in which the breach occurs`).
* A gold-as-prediction check scores 100 % (3,642 TP, 0 FP, 0 FN) → the scorer and parser agree.
* Yes/No answers vs spans disagree only twice (Insurance 1, Third Party Beneficiary 1).

## 11. PDFs (`scripts/profile_pdfs.py` → `data/interim/pdf_profile.json`)

| Measure | Result |
|---|---|
| PDFs read without error | 510 / 510 |
| Pages | 9,348 (median 11, p95 60, max 154) |
| Scanned documents (< half the pages with text) | **0** |
| Pages with < 50 characters | 142 (1.5 %), in 69 contracts — signature/blank/exhibit pages |
| Rotated pages | 0 |
| PDF text size vs TXT size | ratio 1.00 at p5, median and p95 |

**Consequence for Step 3:** every CUAD PDF is machine-readable and its text equals the TXT.
CUAD alone cannot show whether OCR or a multimodal model is needed. A fair comparison needs
image versions we create ourselves (render pages, then add noise/rotation/low resolution).

Text quality (count of contracts): redaction markers 150, confidential-treatment legend 131,
EDGAR `Source:` footer lines 180, non-ASCII characters 209.

## 12. Dev / validation / test split (`data/splits/dev_val_test.json`)

| Subset | Contracts | Role |
|---|---|---|
| dev | 306 | build prompts, glossary, few-shot pool, error analysis |
| validation | 102 | choose between configurations |
| test | 102 | CUAD official test; final numbers only |

* dev + validation = CUAD official train (408); test is unchanged.
* Near-duplicates (7 pairs, 8-word shingle Jaccard ≥ 0.5) are kept in the same subset.
  Only one pair crosses subsets: the known Ideanomics train/test pair; the train one is in
  dev and is listed in `exclude_from_examples`.
* Seed search (2,000 seeds, picked seed 1384) makes validation look like train in clause
  rates (chi-square scaled so rare clauses count), contract types and length quartiles. The
  largest gap is Exclusivity: 29 in validation vs 36.8 expected. All 25 types appear in
  validation.
* **Warning on rare clauses** (positive contracts): Price Restrictions test = **0**, Source
  Code Escrow test = 1, Unlimited License test = 3. Per-category test F1 for these is not
  meaningful; we will report counts next to every per-category score.

## 13. What Step 2 hands to the next steps

* `load_contracts()` — clean access to text, spans, answers, PDFs.
* `gold_values.jsonl` — typed gold for value scoring; `unresolved` cases for ambiguity tests.
* Two verified scorers (spans = official CUAD, values = exact typed).
* Fixed dev / validation / test lists; test is not touched until final evaluation.
