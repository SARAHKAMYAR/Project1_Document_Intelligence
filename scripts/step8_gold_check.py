"""Step 8 Part 1: test the factual verifier itself, with no LLM (free, deterministic).

False alarms: every CUAD gold value with its own gold spans as evidence must be 'supported'.
Detection:    every gold value is changed into a plausible WRONG value (other year / month,
              other duration, another contract's party, another state) and must be 'unsupported'.
Design on dev; the same numbers on validation confirm the rules are not tuned to dev.
Usage: python scripts/step8_gold_check.py  -> reports/step8_gold_check.json
"""
from __future__ import annotations

import collections
import json
import random
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.categories import BY_KEY, ValueType  # noqa: E402
from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.data.gold_values import gold_value  # noqa: E402
from docintel.evaluation.report import SCORED_VALUES  # noqa: E402
from docintel.schema import Duration, Expiration, Jurisdiction, PartialDate, Renewal  # noqa: E402
from docintel.validate import REFERS_TO_AGREEMENT_DATE, supports  # noqa: E402

STATES = ["Delaware", "New York", "California", "Texas", "Nevada", "Florida", "Illinois", "Ohio", "Georgia", "Washington"]


def items(k, g):
    vt = BY_KEY[k].value_type
    if vt is ValueType.PARTY_LIST:
        return [SimpleNamespace(name=p.name, defined_term=None) for p in g.values
                if any(ch.isalpha() for ch in p.name)]          # gold artifacts like '[]' / '[ * * * ]' skipped
    if vt is ValueType.JURISDICTION_LIST:
        return [Jurisdiction(country=a, subdivision=b) for a, b in g.values]
    return g.values[:1]


def corrupt(k, v, rng, other_parties):
    vt = BY_KEY[k].value_type
    if vt is ValueType.DATE:
        if v.year is None:
            return None
        return PartialDate(year=v.year + rng.choice([-2, -1, 1, 2]), month=v.month, day=v.day)
    if vt is ValueType.EXPIRATION:
        if v.kind == "perpetual" or v.date.year is None:
            return None
        if rng.random() < 0.5:
            return Expiration(kind="perpetual")                 # claims "no end" where an end is stated
        return Expiration(kind="date", date=PartialDate(year=v.date.year + rng.choice([-3, 3, 7]), month=v.date.month, day=v.date.day))
    if vt is ValueType.DURATION:
        return Duration(amount=v.amount * rng.choice([2, 3]) + 1, unit=v.unit)
    if vt is ValueType.RENEWAL:
        if v.kind != "duration":
            return None
        return Renewal(kind="duration", duration=Duration(amount=v.duration.amount * 2 + 1, unit=v.duration.unit))
    if vt is ValueType.PARTY_LIST:
        cands = [p for p in other_parties if p.lower() != v.name.lower()]
        return SimpleNamespace(name=rng.choice(cands), defined_term=None)
    if vt is ValueType.JURISDICTION_LIST:
        if not v.subdivision:
            return None
        return Jurisdiction(country="US", subdivision=rng.choice([s for s in STATES if s != v.subdivision]))
    if vt is ValueType.TEXT:
        return rng.choice(["LICENSE AGREEMENT", "SUPPLY AGREEMENT", "DISTRIBUTION AGREEMENT", "SERVICES AGREEMENT",
                           "JOINT VENTURE AGREEMENT"])
    return None


def run(C, titles, seed=8):
    rng = random.Random(seed)
    parties = sorted({p.name for t in titles for p in (gold_value(C[t], "parties").values or [])})
    ok, n, det, nd = collections.Counter(), collections.Counter(), collections.Counter(), collections.Counter()
    misses = collections.defaultdict(list)
    for t in titles:
        c = C[t]
        anchors = [gold_value(c, k).values[0] for k in ("effective_date", "agreement_date")
                   if gold_value(c, k).status == "value"]
        for k in SCORED_VALUES:
            g = gold_value(c, k)
            if g.status != "value" or not c.spans.get(k):
                continue
            text = "\n".join(s.text for s in c.spans[k])
            if k == "effective_date" and REFERS_TO_AGREEMENT_DATE.search(text) and c.spans.get("agreement_date"):
                text += "\n" + "\n".join(s.text for s in c.spans["agreement_date"])
            for v in items(k, g):
                n[k] += 1
                good = supports(k, v, text, anchors)
                ok[k] += good
                if not good and len(misses[k]) < 6:
                    misses[k].append((t[:30], str(getattr(v, "name", v))[:80], text[:160]))
                w = corrupt(k, v, rng, parties)
                if w is not None and not (BY_KEY[k].value_type is ValueType.TEXT and w.lower() in text.lower()):
                    nd[k] += 1
                    det[k] += not supports(k, w, text, anchors)
    tot = lambda c: sum(c.values())  # noqa: E731
    return {"supported_gold": {k: f"{ok[k]}/{n[k]}" for k in n},
            "supported_gold_rate": round(tot(ok) / tot(n), 4),
            "false_alarm_rate": round(1 - tot(ok) / tot(n), 4),
            "detected_wrong": {k: f"{det[k]}/{nd[k]}" for k in nd},
            "detection_rate": round(tot(det) / tot(nd), 4)}, misses


def main():
    C = load_contracts()
    split = json.loads((ROOT / "data/splits/dev_val_test.json").read_text())
    rep = {}
    for name in ("dev", "validation"):
        rep[name], misses = run(C, [t for t in split[name] if t in C])
        print(name, json.dumps(rep[name], indent=1))
        if name == "dev":
            for k, m in misses.items():
                for x in m:
                    print("MISS", k, x)
    (ROOT / "reports/step8_gold_check.json").write_text(json.dumps(rep, indent=1))


if __name__ == "__main__":
    main()
