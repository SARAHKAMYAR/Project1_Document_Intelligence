"""Check that evaluation/spans.py gives the same numbers as CUAD's official evaluate.py.

Runs both on CUAD test.json with several synthetic prediction sets that hit the
edge cases (partial spans, extra spans, whitespace/newlines, Parties substring rule,
empty strings, no predictions). Compares precision/recall overall, per category and
per question. Exit code 0 = identical.

Usage: python scripts/verify_span_eval.py
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from docintel.evaluation.spans import Counts, category_of, question_counts, span_scores  # noqa: E402

SPLIT = ROOT / "data/raw/cuad_split"


def load_official():
    cwd = os.getcwd()
    os.chdir(SPLIT)  # official module reads category_descriptions.csv at import time
    try:
        spec = importlib.util.spec_from_file_location("cuad_official_eval", SPLIT / "evaluate.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        os.chdir(cwd)
    return mod


def perturb(gold: dict[str, list[str]], contexts: dict[str, str], mode: str, rng: random.Random):
    out = {}
    for qid, answers in gold.items():
        ctx = contexts[qid.split("__")[0]]
        sent = lambda: ctx[(s := rng.randrange(0, max(1, len(ctx) - 300))): s + rng.randint(20, 300)]  # noqa: E731
        preds = []
        if mode == "perfect":
            preds = list(answers)
        elif mode == "empty":
            preds = []
        elif mode == "truncate":
            for a in answers:
                w = a.split(" ")
                preds.append(" ".join(w[: max(1, int(len(w) * rng.choice([0.3, 0.45, 0.5, 0.55, 0.7])))]))
        elif mode == "noise":
            preds = [a for a in answers if rng.random() < 0.6]
            preds += [sent() for _ in range(rng.choice([0, 0, 1, 2]))]
        elif mode == "whitespace":
            for a in answers:
                preds.append(rng.choice([a.replace(" ", "  ", 2), a.replace(" ", "\n", 3), a.upper(),
                                         a.replace(",", " ,"), a + " " + sent()[:40], ""]))
        elif mode == "parties":  # substring rule: gold inside a much longer prediction
            preds = [sent()[:30] + " " + a + " " + sent() for a in answers]
            if not answers and rng.random() < 0.1:
                preds = [sent()]
        out[qid] = preds
    return out


def pr(c):
    return (c.precision if c.precision is not None else math.nan,
            c.recall if c.recall is not None else math.nan)


def same(a, b):
    return all((math.isnan(x) and math.isnan(y)) or abs(x - y) < 1e-12 for x, y in zip(a, b))


def main() -> int:
    off = load_official()
    test = json.load(open(SPLIT / "test.json"))
    gold = off.get_answers(test)
    contexts = {d["title"]: d["paragraphs"][0]["context"] for d in test["data"]}
    cats = sorted({category_of(q) for q in gold})

    # Quirk check: the official per-category filter is `category in key` (substring of the
    # whole id). It only differs from exact matching if a title contains a category name.
    collisions = [(q, c) for q in gold for c in cats if c in q and c != category_of(q)]
    print(f"official substring-filter collisions on test ids: {len(collisions)}")

    rng = random.Random(13)
    failures = 0
    for mode in ["perfect", "empty", "truncate", "noise", "whitespace", "parties"]:
        preds = perturb(gold, contexts, mode, rng)
        ours, per_cat = span_scores(gold, preds)
        # The official pipeline drops "" in get_preds() before scoring; do the same.
        off_preds = {q: [x for x in v if x != ""] for q, v in preds.items()}
        o = off.compute_precision_recall(gold, off_preds)
        ok = same(pr(ours), o)
        # Per category: reproduce the official substring filter to prove equal logic, then
        # count where the official filter (a bug) differs from the exact category.
        bad_cats, bug_cats = [], []
        for c in cats:
            emu = Counts()
            for q in gold:
                if c in q:
                    emu += question_counts(gold[q], preds[q], category_of(q))
            off_c = off.compute_precision_recall(gold, off_preds, category=c)
            if not same(pr(emu), off_c):
                bad_cats.append(c)
            if not same(pr(per_cat[c]), off_c):
                bug_cats.append(c)
        bad_q = 0
        for q in gold:  # per question
            c = question_counts(gold[q], preds[q], category_of(q))
            if not same(pr(c), off.compute_precision_recall({q: gold[q]}, {q: off_preds[q]})):
                bad_q += 1
        failures += (not ok) + len(bad_cats) + bad_q
        print(f"{mode:10s} overall P/R ours={pr(ours)[0]:.4f}/{pr(ours)[1]:.4f} "
              f"official={o[0]:.4f}/{o[1]:.4f} | equal={ok} | categories differing={len(bad_cats)} (official-filter bug changes {bug_cats}) "
              f"| questions differing={bad_q}/{len(gold)} | tp={ours.tp} fp={ours.fp} fn={ours.fn}")
    print("RESULT:", "IDENTICAL" if failures == 0 else f"{failures} DIFFERENCES")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
