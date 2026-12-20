"""Step 2 pipeline: one command rebuilds every prepared data file from the raw CUAD files.

  1. load + validate all 510 contracts (joins, span offsets, TXT == JSON text)
  2. dev / validation / test split with near-duplicate grouping  -> data/splits/dev_val_test.json
  3. typed gold values for the 8 value fields                    -> data/processed/gold_values.jsonl
  4. dataset profile (all numbers used in docs/02)                -> reports/data_profile.json

PDF profiling is slower and separate: scripts/profile_pdfs.py (its output is merged here
if present). Usage: python scripts/prepare_data.py
"""

from __future__ import annotations

import dataclasses
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.categories import CATEGORIES  # noqa: E402
from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.data.gold_values import gold_value  # noqa: E402
from docintel.data.splits import leakage_report, load_official, make_dev_val  # noqa: E402


def _jsonable(v):
    if hasattr(v, "model_dump"):
        return v.model_dump(mode="json")
    if dataclasses.is_dataclass(v):
        return dataclasses.asdict(v)
    if isinstance(v, tuple):
        return list(v)
    return v


def _q(xs, p):
    xs = sorted(xs)
    return xs[int(p * (len(xs) - 1))]


def main() -> None:
    C = load_contracts()
    bad = sum(c.text[s.start:s.end] != s.text for c in C.values() for v in c.spans.values() for s in v)
    same_txt = sum(c.txt_path.read_text(encoding="utf-8") == c.text for c in C.values())
    assert bad == 0 and same_txt == 510, (bad, same_txt)

    # 2. split
    train, test = load_official()
    split = make_dev_val(C, train, test)
    (ROOT / "data/splits/dev_val_test.json").write_text(json.dumps(split, indent=1, ensure_ascii=False))
    leak = leakage_report(C, split)
    assert leak["only_known_test_leak"], leak
    subset = {t: s for s in ("dev", "validation", "test") for t in split[s]}

    # 3. gold values
    value_keys = [c.key for c in CATEGORIES if c.has_cuad_value_gold]
    out = ROOT / "data/processed/gold_values.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    gold_status: dict[str, Counter] = {k: Counter() for k in value_keys}
    gold_notes: dict[str, Counter] = {k: Counter() for k in value_keys}
    with out.open("w", encoding="utf-8") as f:
        for title in sorted(C):
            for k in value_keys:
                g = gold_value(C[title], k)
                gold_status[k][g.status] += 1
                gold_notes[k].update(n.split(":")[0] for n in g.notes)
                f.write(json.dumps({"title": title, "subset": subset[title], "field": k, "status": g.status,
                                    "values": [_jsonable(v) for v in g.values], "notes": g.notes,
                                    "raw": g.raw}, ensure_ascii=False) + "\n")

    # 4. profile
    yes_no_mismatch = {}
    for c in CATEGORIES:
        if c.cuad_answer_format == "Yes/No" or c.key == "warranty_duration":
            n = sum((C[t].answers[c.key] == "Yes") != C[t].has_clause(c.key) for t in C)
            if n:
                yes_no_mismatch[c.key] = n
    lens = [c.n_chars for c in C.values()]
    text_flags = {
        "redaction_markers": sum(bool(re.search(r"\[\s*\*[\s*]*\]|\*{3,}|\[REDACTED\]", c.text, re.I)) for c in C.values()),
        "confidential_treatment_legend": sum("confidential treatment" in c.text.lower() for c in C.values()),
        "source_footer_lines": sum(bool(re.search(r"^\s*Source:.*\d{4}", c.text, re.M)) for c in C.values()),
        "non_ascii": sum(bool(re.search(r"[^\x00-\x7f]", c.text)) for c in C.values()),
    }
    positives = {c.key: {s: sum(C[t].has_clause(c.key) for t in split[s]) for s in ("dev", "validation", "test")}
                 for c in CATEGORIES}
    profile = {
        "contracts": len(C),
        "spans": sum(len(v) for c in C.values() for v in c.spans.values()),
        "contract_types": dict(sorted(Counter(c.contract_type for c in C.values()).items())),
        "chars": {"min": min(lens), "p25": _q(lens, .25), "median": _q(lens, .5), "p75": _q(lens, .75),
                  "p95": _q(lens, .95), "max": max(lens), "mean": round(statistics.mean(lens))},
        "text_flags": text_flags,
        "split_sizes": {s: len(split[s]) for s in ("dev", "validation", "test")},
        "split_seed": split["seed"],
        "near_duplicate_pairs": split["near_duplicate_pairs"],
        "cross_subset_pairs": leak["cross_subset_pairs"],
        "positives_by_subset": positives,
        "yes_no_answer_vs_spans_mismatch": yes_no_mismatch,
        "gold_value_status": {k: dict(v) for k, v in gold_status.items()},
        "gold_value_notes": {k: dict(v) for k, v in gold_notes.items() if v},
    }
    pdf = ROOT / "data/interim/pdf_profile.json"
    if pdf.exists():
        P = json.loads(pdf.read_text())
        pages = [r["pages"] for r in P.values()]
        profile["pdf"] = {
            "pages_total": sum(pages), "pages_median": _q(pages, .5), "pages_p95": _q(pages, .95),
            "pages_max": max(pages), "pages_without_text": sum(r["pages"] - r["pages_with_text"] for r in P.values()),
            "scanned_docs": sum(r["scanned"] for r in P.values()), "rotated_pages": sum(r["rotated_pages"] for r in P.values()),
            "errors": sum(r["error"] is not None for r in P.values()),
        }
    rep = ROOT / "reports/data_profile.json"
    rep.parent.mkdir(exist_ok=True)
    rep.write_text(json.dumps(profile, indent=1, ensure_ascii=False))

    print(f"contracts={profile['contracts']} spans={profile['spans']} split={profile['split_sizes']} seed={split['seed']}")
    print(f"near-dup pairs={len(split['near_duplicate_pairs'])} cross-subset={len(leak['cross_subset_pairs'])}")
    print("yes/no answer vs spans mismatches:", yes_no_mismatch or "none")
    print("text flags:", text_flags)
    for k in value_keys:
        print(f"  gold {k:28s} {dict(gold_status[k])}")
    print(f"wrote {out.relative_to(ROOT)}, {rep.relative_to(ROOT)}, data/splits/dev_val_test.json")


if __name__ == "__main__":
    main()
