# Step 3 — Comparing ways to read the documents

## Part A: text quality before any AI (`scripts/step3_text_quality.py`)

**Question:** how much contract text is lost by each way of reading a page?

**Setup (measured 2026-12-11):**
* 12 **dev** contracts (3 from each page-count quartile, seed 3, ≤ 60 pages), 231 pages. No validation or test data.
* Methods: native PDF text (pypdfium2), Tesseract 5.5.5, Apple Vision (macOS, via ocrmac). All local and free.
* Page images: `clean` (200 dpi), `scan` (simulated: 150 dpi, 1.5° tilt, blur, noise, JPEG q40),
  `rotated` (page turned 90°, orientation not fixed on purpose).
* Reference = native text, which equals CUAD's TXT (docs/02 §11).
* **Span survival:** share of the 384 CUAD gold spans found again in the output (fuzzy match ≥ 90).
  This is what matters for extraction: if a clause is lost here, no model can find it later.

| Method | Page variant | CER mean | CER median | WER mean | Gold spans kept | Seconds / page |
|---|---|---|---|---|---|---|
| Native PDF text | – | – | – | – | **99.7 %** | **0.0008** |
| Tesseract | clean | 2.0 % | 0.3 % | 3.0 % | 99.0 % | 1.04 |
| Apple Vision | clean | 5.2 % | 1.4 % | 8.0 % | 94.9 % | 1.00 |
| Tesseract | scan | 8.5 % | 3.1 % | 16.9 % | 96.8 % | 0.82 |
| Apple Vision | scan | 4.5 % | 1.2 % | 9.1 % | 97.5 % | 1.11 |
| Tesseract | rotated | 85.8 % | 85.5 % | 100 % | **0 %** | 1.17 |
| Apple Vision | rotated | 6.6 % | 1.9 % | 9.8 % | 92.7 % | 1.01 |

Seconds per page = OCR time per worker process (6 workers in parallel; 4 min wall time for 1,386 OCR jobs).

**Findings**
1. Native text is ~1,300× faster than OCR and loses almost nothing. The one "lost" span is
   `"Repairer'` (a quote character), not a real loss.
2. No OCR engine wins everywhere: Tesseract is best on clean pages, Apple Vision is best on
   bad scans and the only one that survives rotation.
3. Tesseract on rotated pages returns garbage → any OCR path needs orientation detection first.
4. Apple Vision is worse on clean pages than on our noisy scans (it misreads thin letters,
   e.g. `Nortn`, `requirea`). Measured, not explained yet.

**Limits (honest):** 12 contracts; our scans are simulated, not real scanner output; memory was
not measured per method (the number in `summary.json` is the worker-process peak, shared by all methods).

**Decision for the pipeline:** CUAD PDFs all have a text layer → use native text. OCR is only a
fallback for pages without text (142 pages in CUAD), with orientation check. Part B tests whether
an AI that reads page **images** (Gemini) does better than OCR text on the bad pages.

## Part B: Gemini reading page images (`scripts/step3_multimodal.py`; rebuild the report with `--no-calls`)

**Question:** does a multimodal model read page images better than OCR?

**Setup (measured 2026-12-11):** 30 pages that contain CUAD gold clauses (121 spans), taken from
the 12 Part A dev contracts (round-robin, seed 7). Same clean / scan / rotated images as Part A.
Gemini API free tier, temperature 0, prompt: transcribe exactly, no markdown. OCR re-run on the
same 30 pages. "Unsupported words" = share of output words that do not appear on the real page
(misreads or invented text).

| Engine | Variant | Pages | CER mean | CER median | Gold spans kept | Unsupported words | s / page |
|---|---|---|---|---|---|---|---|
| Tesseract | clean | 30 | 2.7 % | 0.5 % | 98.4 % | 0.5 % | 1.3 |
| Tesseract | scan | 30 | 3.9 % | 4.1 % | 97.5 % | 6.1 % | 1.1 |
| Tesseract | rotated | 30 | 85.8 % | 85.4 % | 0 % | 96.3 % | 1.4 |
| Apple Vision | clean | 30 | 8.2 % | 4.4 % | 87.6 % | 1.4 % | 1.1 |
| Apple Vision | scan | 30 | 4.4 % | 2.2 % | 91.7 % | 1.9 % | 1.2 |
| Apple Vision | rotated | 30 | 8.6 % | 5.1 % | 89.3 % | 2.3 % | 1.0 |
| **Gemini 3.5 Flash-Lite** | clean | 30 | 1.4 % | 0.1 % | **100 %** | 0.02 % | 3.8 |
| **Gemini 3.5 Flash-Lite** | scan | 30 | 1.9 % | 0.3 % | **100 %** | 0.09 % | 4.2 |
| **Gemini 3.5 Flash-Lite** | rotated | 30 | 2.2 % | 0.4 % | **100 %** | 0.06 % | 4.3 |
| Gemini 3.8 Flash | clean | 18 ⚠ | 0.4 % | 0.1 % | 100 % | 0.02 % | 17.2 |
| Gemini 3.8 Flash | scan | 18 ⚠ | 0.8 % | 0.3 % | 100 % | 0.03 % | 31.5 |
| Gemini 3.8 Flash | rotated | 17 ⚠ | 7.1 % | 0.9 % | 98.6 % | 0.2 % | 21.5 |

⚠ incomplete: the free tier allows **20 requests per day** for Gemini 3.8 Flash
(`GenerateRequestsPerDayPerProjectPerModel-FreeTier`, value 20). Do not compare these rows yet (53 / 90 pages done as of 2026-12-18; the rotated mean includes the one safety-blocked empty page).

Tokens per page: ~1,125 in, ~730 out. Paid-tier price if we paid (list price 2026-12-11):
Flash-Lite ≈ $2.2 / 1,000 pages, 3.8 Flash ≈ $3.5 / 1,000 pages. We paid $0.

**Findings**
1. Gemini Flash-Lite kept **every** gold clause in all three variants; the best OCR kept 97.5–98.4 %
   and only on upright pages. It also handles rotated pages with no extra step.
2. Invented text was very rare (≤ 0.09 % of words not on the page), but not zero: always check
   evidence against the source text (already in our schema: `Evidence` must match the document).
3. **One safety block:** Gemini 3.8 Flash refused one rotated page (`FinishReason.SAFETY`, empty
   output) — a normal contract page. A pipeline must detect empty/blocked answers and fall back.
4. Gemini is 3–4× slower than OCR per page and depends on a network and a quota.

**Limits:** 30 pages, simulated scans, one prompt, free tier (Google may use free-tier inputs to
improve its products: fine for public CUAD data, not for private contracts).

## Decision for the pipeline (Step 3)

| Page situation | Reader | Why (evidence above) |
|---|---|---|
| Page has a text layer (all CUAD pages with text) | native PDF text | 99.7 % spans kept, 0.001 s/page, free, exact offsets |
| Page without text layer (142 CUAD pages) | Gemini Flash-Lite on the image | 100 % spans kept on scans and rotated pages |
| Gemini blocked / empty / quota error | Apple Vision OCR (local) | works rotated; Tesseract fails on rotation |

**Consequence for Step 4+:** field extraction will use **Gemini 3.5 Flash-Lite** as the default model
because 3.8 Flash allows only 20 free calls per day. 3.8 Flash stays as a small comparison run
(the cache lets the Part B run finish over the next days without repeating calls).
