"""Step 4, LLM part: full-document vs chunked extraction with Gemini 3.5 Flash-Lite.

Dev contracts only, long ones (where chunking could matter), 2 per length band.
One simple schema-guided prompt (prompt design is Step 5; here it is held fixed).
Task: for 12 CUAD categories return verbatim quotes. Scored with the official CUAD
span matcher (evaluation/spans.py). Chunked runs: quotes from all chunks are merged
(union, exact duplicates removed).

Also measured: quotes not found in the contract (invented / altered text), recall by
position of the gold clause in the document (start / middle / end third), tokens, latency.
Answers are cached in data/interim/step4/llm_cache.jsonl.
Usage: python scripts/step4_llm_chunking.py [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.categories import BY_KEY  # noqa: E402
from docintel.chunking import CHARS_PER_TOKEN, chunk  # noqa: E402
from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.evaluation.spans import Counts, is_match, question_counts  # noqa: E402
from docintel.preprocess import clean  # noqa: E402

MODEL = "gemini-3.5-flash-lite"
PROMPT_VERSION = "step4-v1"
OUT = ROOT / "data/interim/step4"
CACHE = OUT / "llm_cache.jsonl"
SEED = 11
BANDS = ((8_000, 16_000), (16_000, 30_000), (30_000, 10**9))   # tokens, cleaned text
PER_BAND = 2
FIELDS = ("parties", "agreement_date", "governing_law", "expiration_date", "renewal_term",
          "notice_to_terminate_renewal", "anti_assignment", "license_grant", "cap_on_liability",
          "termination_for_convenience", "audit_rights", "exclusivity")
CONFIGS = {  # name -> (strategy, size tokens, overlap tokens)
    "full": ("full", 0, 0),
    "section_4k": ("section", 4000, 400),
    "fixed_4k": ("fixed", 4000, 400),
}
_lock = threading.Lock()


def instructions() -> str:
    lines = [f'- "{k}": {BY_KEY[k].description}' for k in FIELDS]
    return (
        "You read a commercial contract and find clauses for a legal review.\n"
        "For each field below, return every passage of the contract that answers it, "
        "copied word for word (exact text, no paraphrase, no ellipsis). Keep each quote as short "
        "as possible while still complete (usually one sentence or clause). Return an empty list "
        "if the contract has no such passage.\n\nFields:\n" + "\n".join(lines))


def schema() -> dict:
    return {"type": "object", "properties": {k: {"type": "array", "items": {"type": "string"}} for k in FIELDS},
            "required": list(FIELDS)}


def pick(C, split) -> list[str]:
    pool = [t for t in split["dev"] if t not in split["exclude_from_examples"]]
    rng = random.Random(SEED)
    out = []
    for lo, hi in BANDS:
        band = sorted(t for t in pool if lo <= len(clean(C[t].text).text) / CHARS_PER_TOKEN < hi)
        out += sorted(rng.sample(band, PER_BAND))
    return out


def load_cache() -> dict:
    d = {}
    if CACHE.exists():
        for line in CACHE.read_text().splitlines():
            r = json.loads(line)
            if r.get("error") is None:
                d[(r["prompt"], r["config"], r["title"], r["chunk"])] = r
    return d


def call(client, cfg_name, title, idx, n, text) -> dict:
    from google.genai import types
    from google.genai.errors import ClientError, ServerError
    head = f"Contract part {idx + 1} of {n}.\n\n" if n > 1 else ""
    rec = {"prompt": PROMPT_VERSION, "config": cfg_name, "title": title, "chunk": idx, "model": MODEL}
    cfg = types.GenerateContentConfig(
        temperature=0, system_instruction=instructions(), response_mime_type="application/json",
        response_json_schema=schema(), thinking_config=types.ThinkingConfig(thinking_level="minimal"))
    for attempt in range(6):
        t0 = time.perf_counter()
        try:
            r = client.models.generate_content(model=MODEL, contents=head + text, config=cfg)
            u = r.usage_metadata
            rec.update(answer=json.loads(r.text), seconds=round(time.perf_counter() - t0, 2),
                       in_tok=u.prompt_token_count or 0, out_tok=(u.candidates_token_count or 0) + (u.thoughts_token_count or 0),
                       finish=str(r.candidates[0].finish_reason), error=None)
            break
        except (ClientError, ServerError, json.JSONDecodeError) as e:
            rec.update(error=f"{getattr(e, 'code', type(e).__name__)}: {str(e)[:300]}")
            if "per day" in str(e).lower() or "PerDay" in str(e):
                break
            time.sleep(min(90, 10 * 2 ** attempt))
    with _lock, CACHE.open("a") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def wsnorm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("“", '"').replace("”", '"').replace("’", "'")).strip().lower()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--workers", type=int, default=2)
    a = ap.parse_args()

    C = load_contracts()
    split = json.loads((ROOT / "data/splits/dev_val_test.json").read_text())
    titles = pick(C, split)
    OUT.mkdir(parents=True, exist_ok=True)
    docs = {t: clean(C[t].text) for t in titles}
    plan = {(cfg, t): chunk(docs[t].text, *CONFIGS[cfg]) for cfg in CONFIGS for t in titles}
    n_calls = sum(len(v) for v in plan.values())
    print(f"{len(titles)} contracts: " + ", ".join(f"{t[:25]} ({len(docs[t].text) / CHARS_PER_TOKEN:.0f} tok)" for t in titles))
    print("calls per config:", {cfg: sum(len(plan[(cfg, t)]) for t in titles) for cfg in CONFIGS}, "total", n_calls)
    if a.dry_run:
        return

    from dotenv import load_dotenv
    from google import genai
    load_dotenv(ROOT / ".env")
    cache = load_cache()
    todo = [(cfg, t, i, len(ch), docs[t].text[c.start:c.end]) for (cfg, t), ch in plan.items() for i, c in enumerate(ch)
            if (PROMPT_VERSION, cfg, t, i) not in cache]
    print("calls to make:", len(todo), flush=True)
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"]) if todo else None   # no key needed from cache
    with ThreadPoolExecutor(a.workers) as ex:
        for r in ex.map(lambda j: call(client, *j), todo):
            if r.get("error"):
                print("  ERROR", r["config"], r["title"][:25], r["chunk"], r["error"][:150], flush=True)
    cache = load_cache()

    # ------------------------------------------------------------------ score
    rep = {"model": MODEL, "prompt": PROMPT_VERSION, "contracts": titles, "fields": FIELDS, "configs": {}}
    for cfg in CONFIGS:
        total, pos_hit, pos_n = Counts(), [0, 0, 0], [0, 0, 0]
        quotes = invented = calls = missing = 0
        in_tok = out_tok = secs = 0.0
        wall: list[float] = []
        per_field = {k: Counts() for k in FIELDS}
        for t in titles:
            chunks = plan[(cfg, t)]
            recs = [cache.get((PROMPT_VERSION, cfg, t, i)) for i in range(len(chunks))]
            missing += sum(r is None for r in recs)
            recs = [r for r in recs if r]
            calls += len(recs)
            in_tok += sum(r["in_tok"] for r in recs); out_tok += sum(r["out_tok"] for r in recs)
            secs += sum(r["seconds"] for r in recs)
            wall.append(max((r["seconds"] for r in recs), default=0))     # if chunks run in parallel
            doc_norm = wsnorm(C[t].text)
            for k in FIELDS:
                preds = list(dict.fromkeys(q for r in recs for q in r["answer"].get(k, []) if q.strip()))
                quotes += len(preds)
                invented += sum(wsnorm(q) not in doc_norm for q in preds)
                gold = [s.text for s in C[t].spans.get(k, [])]
                c = question_counts(gold, preds, BY_KEY[k].cuad_name)
                total += c; per_field[k] += c
                for s in C[t].spans.get(k, []):
                    b = min(2, int(3 * s.start / C[t].n_chars))
                    pos_n[b] += 1
                    pos_hit[b] += any(is_match(s.text, p, BY_KEY[k].cuad_name) for p in preds)
        rep["configs"][cfg] = {
            "calls": calls, "missing_calls": missing,
            "precision": round(total.precision or 0, 4), "recall": round(total.recall or 0, 4), "f1": round(total.f1 or 0, 4),
            "tp": total.tp, "fp": total.fp, "fn": total.fn,
            "gold_span_recall_by_position": {n: (f"{h}/{m}" if m else "-") for n, h, m in zip(("start", "middle", "end"), pos_hit, pos_n)},
            "quotes": quotes, "quotes_not_in_contract": invented,
            "input_tokens": int(in_tok), "output_tokens": int(out_tok),
            "seconds_sequential": round(secs, 1), "seconds_parallel": round(sum(wall), 1),
            "per_field_f1": {k: (round(v.f1, 3) if v.f1 is not None else None) for k, v in per_field.items()},
        }
    (ROOT / "reports/step4_llm_chunking.json").write_text(json.dumps(rep, indent=1))
    for cfg, r in rep["configs"].items():
        print(cfg, {k: v for k, v in r.items() if k != "per_field_f1"})


if __name__ == "__main__":
    main()
