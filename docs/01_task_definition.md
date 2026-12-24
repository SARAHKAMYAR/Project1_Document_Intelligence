# Step 1 — Task Definition and Schema Design

Status: **complete (design + structural validation implemented and tested)**
Schema version: `1.1.0` (1.1.0 added the flag code `unreadable_pages`)
Source of truth for categories: `data/raw/CUAD_v1_README.txt` (CUAD v1)

> Scope note. Everything here is a *design decision*, not a measured result. No model has
> been run yet. Where a decision depends on facts about the data that we have not yet
> checked (Step 2), it is marked **[verify in Step 2]**.

---

## 1. The task

**Input:** one commercial contract (PDF, scanned image, or text), of any length and formatting.
**Output:** one JSON document, valid against `schema/contract_extraction.schema.json`, that
answers all 41 CUAD questions for that contract, each answer traceable to the exact source text.

Formally, for each contract *d* and each category *c* ∈ CUAD-41 the system produces:

1. **Clause extraction** – the set of text spans in *d* responsive to *c* (possibly empty).
2. **Presence** – whether any responsive span exists (this *is* the answer for Yes/No categories).
3. **Normalized value** – for the 9 value categories only, a typed value derived from the spans.

Why align 1:1 with CUAD instead of inventing our own fields: CUAD is the only source of expert
ground truth we have. Every field that is not a CUAD category cannot be scored without new
annotations, so the core schema is exactly CUAD; anything extra is isolated in `extensions`.

## 2. Target fields

The registry lives in [`src/docintel/categories.py`](../src/docintel/categories.py) and is
exported to [`schema/field_registry.json`](../schema/field_registry.json).

### 2.1 Clause + normalized value (9 categories)

| Key | CUAD category | Group | Value type | Normalized form |
|---|---|---|---|---|
| `document_name` | Document Name | – | text | Title as written, whitespace-collapsed |
| `parties` | Parties | – | party_list | `[{name, defined_term, evidence_ids}]` |
| `agreement_date` | Agreement Date | 1 | date | `{year, month, day}`, null for redacted parts |
| `effective_date` | Effective Date | 1 | date | same |
| `expiration_date` | Expiration Date | 1 | expiration | `{kind: date\|perpetual, date, derivation}` |
| `renewal_term` | Renewal Term | 1 | renewal | `{kind: duration\|perpetual, duration, successive}` |
| `notice_to_terminate_renewal` | Notice to Terminate Renewal | 1 | duration | `{amount, unit}` |
| `governing_law` | Governing Law | – | jurisdiction_list | `[{country: ISO-3166 alpha-2, subdivision, evidence_ids}]` (list since Step 2: 13 contracts name several laws) |
| `warranty_duration` | Warranty Duration | – | duration_list | `[{amount, unit, evidence_ids}]` (no CUAD value gold) |

### 2.2 Clause only — Yes/No (32 categories)

Most Favored Nation, Non-Compete, Exclusivity, No-Solicit of Customers, Competitive Restriction
Exception, No-Solicit of Employees, Non-Disparagement, Termination for Convenience,
ROFR/ROFO/ROFN, Change of Control, Anti-Assignment, Revenue/Profit Sharing, Price Restriction,
Minimum Commitment, Volume Restriction, IP Ownership Assignment, Joint IP Ownership, License
Grant, Non-Transferable License, Affiliate IP License-Licensor, Affiliate IP License-Licensee,
Unlimited/All-You-Can-Eat License, Irrevocable or Perpetual License, Source Code Escrow,
Post-Termination Services, Audit Rights, Uncapped Liability, Cap on Liability, Liquidated
Damages, Insurance, Covenant Not to Sue, Third Party Beneficiary.

For these, CUAD's rule is: responsive text exists → "Yes", otherwise "No". So the value is
derived from the clause, and the **clause is the primary output**; the boolean is a
convenience for consumers.

**Resolved by the dataset check ([02_data_preparation.md](02_data_preparation.md)).** The README prose
says 33 Yes/No categories; its category list implies 32. The CSV has 33 Yes/No answer columns
because `Warranty Duration-Answer` holds only Yes/No. We keep a duration value for warranty in
the schema, but CUAD has no gold value for it, so its value-level score needs our own
annotations (`has_cuad_value_gold = False`).

### 2.3 Extension fields (not annotated in CUAD)

| Key | Why it exists | Evaluation |
|---|---|---|
| `initial_term` | The roadmap's normalization example ("12 months" / "one year" / "twelve months") is a *duration*. CUAD annotates only the resolved Expiration **date**. | Requires our own verified annotations; excluded from CUAD metrics. |

Deliberately **not** added yet: contract amount (total value / price), Force Majeure, Indemnification,
Confidentiality, payment terms. They are not CUAD categories, so adding them now would create fields we
cannot measure. For amount, the closest CUAD categories (Cap on Liability, Minimum Commitment, Revenue/Profit
Sharing) are clauses, not numbers; extracting it needs our own labels on some contracts.
Outcome (Step 6): Force Majeure, Indemnification and Confidentiality went into the glossary only, to help the
model tell clauses apart; none became an output field ([docs/06](06_context_engineering.md)). Amount and payment
terms are still out: adding any of them as a field first needs our own labels to measure it.

### 2.4 Dependency groups

CUAD marks categories whose clauses overlap or build on each other. We keep the group number
in the registry because it drives prompting (extract a group together), cross-field checks
and error analysis:

* **Group 1** – dates & term: Agreement / Effective / Expiration Date, Renewal Term, Notice to Terminate Renewal.
  Expiration is often *computed* from Effective Date ("five years following the Effective Date").
* **Group 2** – competition: Non-Compete, Exclusivity, No-Solicit of Customers, Competitive Restriction Exception.
* **Group 3** – transfer: Change of Control, Anti-Assignment.
* **Group 4** – licensing: License Grant + Non-Transferable / Affiliate Licensor / Affiliate Licensee / Irrevocable-Perpetual.
* **Group 5** – liability: Uncapped Liability, Cap on Liability (can legitimately coexist).

## 3. Output structure

```jsonc
{
  "schema_version": "1.1.0",
  "document": {            // what was processed
    "document_id", "source_filename",
    "source_sha256",       // hash of the uploaded file
    "text_sha256",         // hash of the canonical text all offsets refer to
    "text_source": "native_pdf | ocr | multimodal | cuad_txt",
    "page_count"
  },
  "run": {                 // how it was produced (experiment tracking, Step 9)
    "pipeline_version", "model", "prompt_version", "context_config", "created_at"
  },
  "fields": {              // ALL 41 keys, always present
    "<key>": FieldResult
  },
  "extensions": { "initial_term": FieldResult | null },
  "review": { "status": "accepted | needs_review", "flags": [ {field, code, message} ] }
}
```

`FieldResult`:

```jsonc
{
  "status": "found | not_found | ambiguous | conflicting | not_processed",
  "value": <typed value> | null,
  "evidence": [ { "id": "e1", "text": "<verbatim quote>",
                  "char_start": 123, "char_end": 190, "page": 2 } ],
  "candidates": [ { "value": ..., "evidence": [...] } ],   // only when conflicting
  "note": "short reason"                                    // required when ambiguous
}
```

Design choices and why:

* **Every field always present, with explicit `status`.** A missing key is ambiguous ("not
  found" or "forgot to output"?). Required keys make schema compliance measurable.
* **`extra="forbid"` everywhere.** The model cannot add invented fields; that is a schema
  violation, which we will count.
* **Typed values, raw text in evidence.** Normalization (Step 7) can be audited by comparing
  `value` to `evidence.text`; we never lose the original wording.
* **No `confidence` field.** An LLM's self-reported confidence is not calibrated, and a number
  we cannot validate would be misleading. If Step 9 shows a calibrated signal (e.g. agreement
  across samples), it will be added then with evidence.
* **`run` metadata inside each output.** Every prediction carries the model/prompt/context
  version that produced it, so results files are self-describing for experiment tracking.

## 4. Missing, ambiguous, conflicting and multiple values

| Situation | `status` | `value` | `evidence` | Example |
|---|---|---|---|---|
| Clause found, value clear | `found` | typed value (`true` for Yes/No) | ≥1 span | "laws of the State of Nevada" → `{US, Nevada}` |
| Searched, nothing responsive | `not_found` | `false` for Yes/No, else `null` | none | no audit clause |
| Responsive text, value undeterminable | `ambiguous` | `null` | ≥1 span + `note` | "term ends upon completion of the Project" (no date) |
| ≥2 incompatible values | `conflicting` | `null` | inside each candidate | body says Nevada, exhibit says Delaware |
| Pipeline failure / timeout | `not_processed` | `null` | none | LLM call failed after retries |
| Several values that are all true | `found` | list | one span per item | 3 parties; 12-month and 90-day warranties |
| Value partly redacted | `found` | partial date (null parts) | ≥1 span | "January __, 2014" → `{2014, 1, null}` (CUAD: `1/[]/2014`) |

Key distinctions:

* **`not_found` ≠ `not_processed`.** For Yes/No fields `not_found` means "No"; a failure must
  never silently become "No". `not_processed` is excluded from precision/recall and counted
  separately as a failure rate.
* **Conflicting vs multiple.** List-valued fields (parties, warranty durations) legitimately
  hold several values, so they cannot be `conflicting`. Single-valued fields with two
  different supported values keep *all* candidates — nothing is discarded silently.
  Yes/No fields cannot conflict: any responsive clause means "Yes".
* **Ambiguous keeps evidence.** We return the text that made it ambiguous and a reason, so a
  reviewer sees why, but the value is `null` — we do not guess.

## 5. Traceability

Each evidence span stores the verbatim quote **and** `[char_start, char_end)` offsets into the
canonical document text, plus the page number when the extraction method knows it.

* Structural invariant (enforced now): `len(text) == char_end - char_start`, ids unique,
  list items reference existing evidence ids.
* Factual invariant (enforced in Step 8): `canonical_text[char_start:char_end] == text`, with
  `document.text_sha256` identifying exactly which text version the offsets refer to. If OCR
  or preprocessing changes the text, the hash changes and stale offsets are detectable.
* Why offsets and not only quotes: quotes can occur more than once (e.g. "the Effective Date"),
  and span-level evaluation against CUAD (which provides `answer_start` offsets in its
  SQuAD-style JSON) needs positions.
* The LLM will produce quotes; the **pipeline** (deterministic code) locates them and fills the
  offsets. A quote that cannot be located is unsupported evidence → flagged.

Expiration dates that are *computed* store a `derivation` (`anchor` + `offset`), so the
calculation is reproducible: e.g. effective 2014-02-10 + 5 years = 2019-02-10. Date arithmetic
is done by code (`apply_offset`), not by the LLM.

## 6. Criteria for a correct extraction

Defined **before** any experiment so they cannot be tuned to results. Three levels, all
reported separately, overall and per category:

### 6.1 Presence (all 41 categories) — document × category
Binary: does the contract contain responsive text for *c*?
TP = predicted `found`/`ambiguous`/`conflicting` and gold has ≥1 span. FP = predicted present,
gold has none. FN = predicted `not_found`, gold has ≥1. `not_processed` is reported as a
failure, not scored as negative. This is the headline P/R/F1 for Yes/No categories.

### 6.2 Span (all 41 categories) — clause extraction
We use **CUAD's official matching rule** (`evaluate.py` in The-Atticus-Project/cuad,
commit `67faa0e`), so span scores are comparable with the CUAD paper:

* Both strings: remove `. , ; :`, lowercase, replace `/` with a space, split on spaces into
  a **set** of words. Match if word-set Jaccard ≥ 0.5.
* For **Parties** only, a prediction that contains the gold string also counts as a match.
* Matching is **not one-to-one**: a gold span is a TP if any prediction matches it; a
  prediction is an FP only if it matches no gold span. Predictions for a category with no gold
  spans are all FPs.

(Verified by reading the official code; this replaces the one-to-one greedy matching
proposed in the first draft of this document.)

### 6.3 Value (8 value categories with CUAD gold; warranty duration needs own annotations) — normalized answer vs CUAD "Answer" column
After normalizing *both* prediction and gold with the same deterministic code:

| Type | Match rule |
|---|---|
| date | all non-redacted components equal; redacted components must be null on both sides |
| expiration | same kind; dates compared as above; `perpetual` = `perpetual` |
| duration | equal after canonicalization; **only exact unit conversions** are equivalences (12 months = 1 year, 2 weeks = 14 days). 30 days ≠ 1 month. |
| renewal | same kind and duration; `successive` flag reported but not required (CUAD's "[Successive]" is optional in the answer format) |
| jurisdiction_list | set-level P/R; an item matches if country equal and (gold has no subdivision or subdivision equal) |
| party_list | set-level P/R: names matched after case/punctuation/corporate-suffix normalization; defined terms not required |
| text (document name) | case- and whitespace-insensitive exact match |
| duration_list | set-level P/R over canonical durations |

A value is only counted as correct if its status is `found` **and** it has supporting evidence
(once Step 8 exists: verified evidence). A correct value with fabricated evidence is a
hallucination, not a TP.

### 6.4 Reliability metrics (defined now, measured from Step 3 on)
* **Schema compliance** – share of raw model outputs that validate without repair.
* **Hallucination rate** – share of `found` fields whose evidence is not in the document or
  does not support the value (Step 8).
* **Review/rejection rate** – share of documents with `review.status = needs_review`.
* **Failure rate** – share of fields `not_processed`.

## 7. Structural validation implemented now

[`src/docintel/schema.py`](../src/docintel/schema.py) (Pydantic v2) enforces:

* all 41 fields required; no unknown fields anywhere;
* per-type value constraints (valid calendar dates, ISO country codes, positive durations,
  `perpetual` cannot carry a date, …);
* status ↔ value ↔ evidence consistency rules from §4;
* evidence offset/length consistency and evidence-id references.

Cross-field consistency is implemented as **review flags**, not hard errors, because real
contracts can be legitimately unusual (`cross_field_flags`):

| Flag | Rule |
|---|---|
| `expiration_before_effective` | expiration date earlier than effective date |
| `derivation_mismatch` | stored expiration ≠ anchor date + offset |
| `renewal_notice_without_renewal` | renewal notice found, renewal term not found |
| `license_subtype_without_grant` | a Group-4 license attribute found without License Grant |
| `exception_without_restriction` | Competitive Restriction Exception without any Group-2 restriction |
| `fewer_than_two_parties` | CUAD defines parties as two or more signatories |
| `ambiguous_value` / `conflicting_values` / `not_processed` | surfaced for review |

Not flagged on purpose: Effective Date before Agreement Date (back-dated contracts are normal).

## 8. Verification

```
.venv/bin/python scripts/export_schema.py   # regenerates schema + registry + example
.venv/bin/python -m pytest -q               # 35 passed
```

The tests check, among others: the registry has exactly 41 unique categories whose names
appear verbatim in the CUAD README; value categories are exactly the non-Yes/No ones; every
status rule rejects inconsistent output; evidence in the example is verbatim from the
synthetic text; cross-field flags fire; date arithmetic handles leap years and month ends;
the exported JSON Schema is in sync with the code.

`examples/synthetic_output.json` is a **hand-built illustration** on a synthetic contract
(`examples/synthetic_contract.txt`) paraphrasing the README's own examples. It is not a model
prediction and not a CUAD document.

## 9. Open items handed to Step 2

1. ~~Dataset not available~~ — full release received and checked (see 02_data_preparation.md).
2. ~~32/9 vs 33/8 discrepancy~~ — resolved (Warranty Duration answer is Yes/No in the CSV).
3. Partly done (see 02_data_preparation.md §3): check how the CSV "Answer" column is actually formatted per value category (date formats,
   "Perpetual", party separators, redaction markers) — the value normalizers in Step 7 must
   parse the gold side too.
4. ~~Confirm the span-matching convention~~ — done (official `evaluate.py`, see §6.2).
5. Check whether page numbers can be recovered for CUAD TXT offsets (needed for `page`).
6. ~~Official test partition~~ — obtained (see 02_data_preparation.md §7). Originally: CUAD's released SQuAD-style data ships train/test JSON files;
   confirm which contracts are in test before creating dev/validation splits.
