"""Splits: keep CUAD's official test set; cut the official train set into dev + validation.

Roles (no model weights are trained in this project):
  dev         build/iterate prompts, glossary, few-shot example pool, error analysis
  validation  choose between configurations (model, prompt, context, chunking)
  test        CUAD official test set; used once per final configuration

Leakage control:
  * near-duplicate contracts (8-word shingle Jaccard >= NEAR_DUP_THRESHOLD) form groups;
    a group is never split between dev and validation.
  * train contracts that are near-duplicates of a TEST contract go to dev and are marked
    `exclude_from_examples` (never used as few-shot / glossary examples).

The dev/validation cut is a deterministic search over seeds 0..N_SEEDS-1: we keep the seed
whose validation set best matches the full train set on (a) positive rate of every CUAD
category (chi-square scaled, so rare categories count), (b) contract-type mix, (c) length quartiles. Same inputs -> same split.
"""

from __future__ import annotations

import json
import random
import re
from collections import Counter
from itertools import combinations
from pathlib import Path

from ..categories import DATASET_NAMES
from .cuad import Contract

NEAR_DUP_THRESHOLD = 0.5
SHINGLE = 8
VAL_SIZE = 102
N_SEEDS = 2000
SPLIT_FILE = Path(__file__).resolve().parents[3] / "data/splits/official_split.json"


def shingles(text: str, k: int = SHINGLE) -> frozenset[str]:
    w = re.findall(r"\w+", text.lower())
    return frozenset(" ".join(w[i:i + k]) for i in range(max(1, len(w) - k + 1)))


def near_duplicate_pairs(contracts: dict[str, Contract], threshold: float = NEAR_DUP_THRESHOLD):
    """All pairs with shingle Jaccard >= threshold, as (jaccard, title_a, title_b)."""
    sh = {t: shingles(c.text) for t, c in contracts.items()}
    out = []
    for a, b in combinations(sorted(sh), 2):
        A, B = sh[a], sh[b]
        if min(len(A), len(B)) / max(len(A), len(B)) < threshold:  # Jaccard upper bound
            continue
        j = len(A & B) / len(A | B)
        if j >= threshold:
            out.append((round(j, 4), a, b))
    return sorted(out, reverse=True)


def groups_from_pairs(titles: list[str], pairs) -> list[list[str]]:
    parent = {t: t for t in titles}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for _, a, b in pairs:
        if a in parent and b in parent:
            parent[find(a)] = find(b)
    g: dict[str, list[str]] = {}
    for t in titles:
        g.setdefault(find(t), []).append(t)
    return sorted((sorted(v) for v in g.values()), key=lambda v: v[0])


def load_official() -> tuple[list[str], list[str]]:
    m = json.load(open(SPLIT_FILE, encoding="utf-8"))
    return m["train"], m["test"]


def _profile(titles, contracts, len_edges):
    n = len(titles)
    cat = {k: sum(contracts[t].has_clause(k) for t in titles) / n for k in DATASET_NAMES}
    typ = Counter(contracts[t].contract_type for t in titles)
    q = Counter(sum(contracts[t].n_chars > e for e in len_edges) for t in titles)
    return cat, {k: v / n for k, v in typ.items()}, {k: v / n for k, v in q.items()}


def _distance(a, b) -> float:
    (ca, ta, qa), (cb, tb, qb) = a, b
    # chi-square style: a miss on a rare category weighs as much as on a common one
    d_cat = sum((ca[k] - cb[k]) ** 2 / max(cb[k] * (1 - cb[k]), 1e-9) for k in ca) / len(ca)
    d_typ = sum(abs(ta.get(k, 0) - tb.get(k, 0)) for k in set(ta) | set(tb))
    d_len = sum(abs(qa.get(k, 0) - qb.get(k, 0)) for k in set(qa) | set(qb))
    return d_cat * 100 + d_typ + d_len


def make_dev_val(contracts: dict[str, Contract], train: list[str], test: list[str]) -> dict:
    pairs = near_duplicate_pairs(contracts)
    test_set = set(test)
    leak = sorted({a if b in test_set else b for _, a, b in pairs if (a in test_set) != (b in test_set)})
    groups = groups_from_pairs(sorted(train), [p for p in pairs if p[1] not in test_set and p[2] not in test_set])
    forced_dev = {g_i for g_i, g in enumerate(groups) if set(g) & set(leak)}

    lengths = sorted(contracts[t].n_chars for t in train)
    len_edges = [lengths[int(len(lengths) * q)] for q in (0.25, 0.5, 0.75)]
    target = _profile(train, contracts, len_edges)

    best = None
    for seed in range(N_SEEDS):
        rng = random.Random(seed)
        order = [i for i in range(len(groups)) if i not in forced_dev]
        rng.shuffle(order)
        val: list[str] = []
        for i in order:
            if len(val) + len(groups[i]) <= VAL_SIZE:
                val.extend(groups[i])
            if len(val) == VAL_SIZE:
                break
        d = _distance(_profile(val, contracts, len_edges), target)
        if best is None or d < best[0]:
            best = (d, seed, sorted(val))
    dist, seed, val = best
    dev = sorted(set(train) - set(val))
    return {
        "method": "seed search; see docstring of docintel.data.splits",
        "seed": seed, "distance": round(dist, 6), "n_seeds": N_SEEDS,
        "near_dup_threshold": NEAR_DUP_THRESHOLD, "shingle_words": SHINGLE,
        "near_duplicate_pairs": [list(p) for p in pairs],
        "exclude_from_examples": leak,
        "dev": dev, "validation": val, "test": sorted(test),
    }


def leakage_report(contracts: dict[str, Contract], split: dict) -> dict:
    """Near-duplicate pairs whose two contracts sit in different subsets."""
    where = {t: s for s in ("dev", "validation", "test") for t in split[s]}
    cross = [(j, a, b, where[a], where[b]) for j, a, b in split["near_duplicate_pairs"] if where[a] != where[b]]
    return {"cross_subset_pairs": cross,
            "only_known_test_leak": all(a in split["exclude_from_examples"] or b in split["exclude_from_examples"]
                                         for _, a, b, *_ in cross)}
