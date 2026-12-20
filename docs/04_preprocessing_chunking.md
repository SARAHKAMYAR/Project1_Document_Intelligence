# Step 4 — Document Preprocessing and Chunking

Status: **done** (decision on chunking is provisional, see §6). All numbers measured 2026-12-18 on
**dev** contracts only. Rebuild:

```bash
.venv/bin/python scripts/step4_offline.py        # cleaning, page mapping, chunk-boundary loss (~10 s)
.venv/bin/python scripts/step4_images.py         # orientation + scan enhancement, OCR path (~1 min)
.venv/bin/python scripts/step4_llm_chunking.py   # Gemini full vs chunks (91 free calls, cached)
```
Code: `src/docintel/preprocess.py`, `src/docintel/chunking.py`, tests in `tests/test_preprocess_chunking.py`.

## 1. Do contracts fit in the model? — yes, all of them

Tokens measured with Gemini `count_tokens` on 10 dev contracts: **4.8 characters per token** (range 4.5–5.3).

| Cleaned dev contracts (306) | tokens |
|---|---|
| median | 6,904 |
| 90th percentile | 25,058 |
| longest | 60,376 |
| Gemini 3.5 Flash-Lite context | 1,048,576 |

So chunking is **never needed to fit** the context. The only reason to chunk is accuracy.

## 2. Cleaning (text path)

Rules: remove EDGAR `Source: <company>, <form>, <date>` footer lines; remove a bare page-number line
only when it is next to such a footer; collapse repeated spaces and 3+ blank lines. **Kept on purpose:**
`[***]` redaction marks, confidential-treatment legends, headings, numbering. Every cleaned character
maps back to its CUAD offset (`Cleaned.to_original` / `to_clean`), so evidence stays traceable.

| Result on 306 dev contracts | value |
|---|---|
| characters removed | 4.7 % (tokens saved 0–8 % per contract) |
| footers / page numbers removed | 2,109 / 676 |
| gold spans whose words changed | 10 of 8,392 |
| …of which lost | 2 — both are a party name printed inside a `Source:` footer; the same party is also marked in the contract body |
| …the other 8 | clauses that cross a page break; only the footer words disappear (Jaccard 0.78–0.93) |

## 3. Page numbers and reading order

PDF pages are mapped onto the CUAD text by matching the page's first letters and digits (ignoring
spaces, quote style, line breaks), searching forward only.

| | value |
|---|---|
| pages with text | 5,821 |
| pages located | **5,821 (100 %)** |
| contracts where pages come in reading order | 306 / 306 |

Every evidence offset can therefore be given a page number (`page_of`). Structure: 269 / 306 contracts
have ≥ 3 detectable headings (median 17 sections); 9 of 510 CUAD texts have almost no line breaks, so
heading detection falls back to paragraphs/fixed windows there.

## 4. Images (OCR fallback path only)

Same 30 dev pages as Step 3 Part B. Gemini already reads rotated pages (Step 3); this is for the OCR backup.

| Test | Result |
|---|---|
| Orientation detection (Tesseract OSD), pages turned 0/90/180/270° | **120 / 120 correct**, 0.45 s/page |
| Tesseract on 90°-turned pages, gold spans kept | 0 % → **98.3 %** after auto-rotation |
| Apple Vision on 90°-turned pages | 89.3 % → 87.6 % (it already handled rotation) |

Scan enhancement on the simulated scans (gold spans kept):

| Enhancement | Tesseract | Apple Vision |
|---|---|---|
| none (Step 3) | 97.5 % | 91.7 % |
| black & white (Otsu threshold) | **35.5 %** ❌ | **27.3 %** ❌ |
| contrast only | 96.7 % | 95.9 % |
| contrast + 2× upscale | 98.3 % | 92.6 % |

Decision: **auto-rotate before OCR: yes. Enhancement: no default** — binarization destroys text and the
gentle options give mixed changes of 1–4 points on 121 spans (1 span ≈ 0.8 points).

## 5. Where do chunk borders cut clauses? (no LLM)

A gold span is "cut" if no single chunk contains all of it. 8,392 dev gold spans. Sizes in tokens; overlap = 10 %.

| Strategy | 1k | 1k + overlap | 2k | 2k + ov | 4k | 4k + ov | 8k | 8k + ov |
|---|---|---|---|---|---|---|---|---|
| fixed | 4.9 % | 0.62 % | 2.4 % | 0.07 % | 1.2 % | 0 % | 0.55 % | 0 % |
| paragraph | 0.62 % | 0.41 % | 0.30 % | 0.13 % | 0.06 % | 0.01 % | 0.04 % | 0 % |
| section | 0.46 % | 0.38 % | 0.18 % | 0.17 % | **0 %** | **0 %** | 0.02 % | 0 % |

Extra text sent because of overlap: fixed +7–11 %, paragraph +4–6 %, section +3–4 %.
Section chunks at 4k tokens cut no clause even without overlap; fixed windows need overlap.

## 6. Full document vs chunks with Gemini (the real test)

6 long dev contracts (2 each of ~10k, ~20k, ~40k tokens; seed 11), 12 CUAD categories, one fixed
prompt (`step4-v1`, Step 5 will improve it), Gemini 3.5 Flash-Lite, temperature 0, official CUAD matcher.
124 gold questions with an answer.

| Config | Calls | Precision | Recall | F1 | Gold found: start / **middle** / end third | Input tok | Output tok | Time (seq / parallel) |
|---|---|---|---|---|---|---|---|---|
| full document | 6 | **0.78** | 0.48 | 0.59 | 32/54 · **18/53** · 9/17 | 144 k | 4.5 k | 34 s / 34 s |
| section 4k + 400 | 44 | 0.68 | **0.57** | **0.62** | 31/54 · **27/53** · 13/17 | 167 k | 10.4 k | 189 s / 46 s |
| fixed 4k + 400 | 41 | 0.65 | 0.52 | 0.58 | 32/54 · 20/53 · 12/17 | 174 k | 9.8 k | 145 s / 34 s |

Findings:
1. **Full document misses clauses in the middle** (34 % found vs 51 % with section chunks) — the
   "lost in the middle" effect. Section chunks found more correct clauses in **6 of 6** contracts.
2. But chunks also produce more wrong quotes (FP 17 → 34): each chunk is pushed to answer every field.
3. F1 gain section − full = +0.03; bootstrap over contracts, 95 % interval **−0.01 to +0.08**
   (section better in 91 % of resamples). **Not proven** on 6 contracts.
4. Fixed windows: no gain over full document. Clause boundaries matter more than size.
5. Section chunking costs **7× more requests** (important on the free tier), +15 % input tokens,
   2.3× output tokens; with parallel calls the wait time is similar.
6. No invented clauses: all 21 quotes not found word-for-word in the contract are near copies
   (fuzzy 84–100: dropped words, special characters). → Step 8 evidence checks need **fuzzy alignment**, not exact match.

## 7. Decisions handed to the next steps

| Topic | Decision | Evidence |
|---|---|---|
| Text source | native PDF text (Step 3) | §1 Step 3 |
| Cleaning | **on** (footer/page number/whitespace rules) | §2: 4.7 % less text, no clause lost |
| Page mapping | **on**, every evidence gets a page | §3: 100 % pages located |
| OCR fallback | auto-rotate (OSD) **on**, enhancement **off** | §4 |
| Context window | every contract fits; no truncation | §1 |
| Chunking | **two candidates kept: full document (default, fewest calls) and section 4k + 400 overlap**; fixed windows dropped | §5, §6 |
| Final chunking choice | decided on **validation** with the Step 5 prompt (and precision fixes from Step 7 merging) | §6 is too small to decide |
| Evidence verification | fuzzy alignment to the source | §6 finding 6 |

Limits: 6 contracts and 12 fields for the LLM test; one prompt; one model; simulated scans in §4.
