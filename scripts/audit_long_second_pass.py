"""Audit (2026-12): does a selective second pass fix low clause recall in long contracts?

Evidence for the need: clause recall falls from 0.82 (shortest quarter) to 0.51 (longest), and clauses in the
middle and end are found least (docs/10 §4). Earlier full chunking gave no significant span gain at 2-7x calls
(docs/04 §6, docs/09). This tests the cheapest targeted fix, on the longest quarter of VALIDATION only:

  second pass   ONE extra call per long contract, same prompt, on the last two thirds of the text only
                (the part where recall is lowest). Its answer is used ONLY for clause fields the first call
                marked not found; value fields and found clauses are never changed.

  python scripts/audit_long_second_pass.py   # ~26 free calls, cached -> reports/audit_long_second_pass.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.evaluation.harness import VERSION, Harness  # noqa: E402
from docintel.evaluation.report import from_field_results, paired_bootstrap, score_doc  # noqa: E402
from docintel.evaluation.spans import Counts  # noqa: E402
from docintel.glossary import context  # noqa: E402
from docintel.postprocess import Locator, process  # noqa: E402
from docintel.prompts import CLAUSE_FIELDS, instructions, parse_answer, response_schema  # noqa: E402
from docintel.schema import Status  # noqa: E402
from docintel.validate import verify  # noqa: E402
from step9_eval import CONFIGS, splits  # noqa: E402

OUT = ROOT / "reports/audit_long_second_pass.json"


def main():
    C = load_contracts()
    val, _ = splits(C)
    by_len = sorted(val, key=lambda t: len(C[t].text))
    long_q = by_len[3 * len(by_len) // 4:]                       # longest quarter (same cut as Step 9)
    H = Harness(C)
    D = CONFIGS["default"]
    first = H.run(D, long_q)                                      # cached Step 9 answers, 0 calls
    llm = H.llm(D.model)
    system = instructions(D.strategy, H.examples)
    schema = response_schema(D.strategy)
    per = {"first": {}, "second_pass": {}}
    by_field = {k: {"first": Counts(), "second_pass": Counts()} for k in CLAUSE_FIELDS}
    calls = new_calls = filled = 0
    for t in long_q:
        c, cl = C[t], H.cleaned(t)
        cut = cl.text.rfind("\n", 0, len(cl.text) // 3) + 1          # start of a line near one third
        ctx = context(D.context, cl.text)
        user = ("Contract part 2 of 2 (the first third of the contract is left out). Answer only from this part.\n\n"
                + cl.text[cut:])
        r = llm.generate(VERSION + "-audit-second-pass", system + ("\n\n" + ctx if ctx else ""), user, schema,
                         meta={"config": "audit_second_pass", "title": t})
        calls += 1
        new_calls += not r.cached
        f1 = first[t].fields
        merged = dict(f1)
        if not r.error:
            fields2, m2 = process([parse_answer(r.data or {}, resolve=False)], Locator(c.text, cl), "prefer_first")
            fields2 = verify(fields2, c.text, {k: m.unlocated_quotes for k, m in m2.items()}).fields
            for k in CLAUSE_FIELDS:
                if f1[k].status is not Status.FOUND and fields2[k].status is Status.FOUND:
                    merged[k] = fields2[k]
                    filled += 1
        for name, fields in (("first", f1), ("second_pass", merged)):
            ds, sf, _ = score_doc(c, from_field_results(fields))
            per[name][t] = ds
            for k in CLAUSE_FIELDS:
                by_field[k][name] += sf[k]

    def tot(name):
        s = Counts()
        for t in long_q:
            s += per[name][t].span
        return s
    clause = {}
    for name in per:
        clause[name] = Counts()
        for k in CLAUSE_FIELDS:
            clause[name] += by_field[k][name]
    rnd = lambda c: {"p": round(c.precision, 4), "r": round(c.recall, 4), "f1": round(c.f1, 4),  # noqa: E731
                     "tp": c.tp, "fp": c.fp, "fn": c.fn}
    # why recall is low in long contracts: missed clauses, or missed extra places of a found clause?
    def places(titles):
        fr = H.run(D, titles)                                     # cached
        present = found = gold_n = ours_n = 0
        for t in titles:
            for k in CLAUSE_FIELDS:
                spans = C[t].spans.get(k, [])
                if spans:
                    present += 1
                    found += fr[t].fields[k].status is Status.FOUND
                    gold_n += len(spans)
                    ours_n += len(fr[t].fields[k].evidence)
        return {"clause_fields_present": present, "found": found, "found_rate": round(found / present, 3),
                "gold_spans_per_present_field": round(gold_n / present, 2),
                "our_quotes_per_present_field": round(ours_n / present, 2)}
    misses = sum(first[t].fields[k].status is not Status.FOUND for t in long_q for k in CLAUSE_FIELDS)
    misses_gold = sum(first[t].fields[k].status is not Status.FOUND and C[t].has_clause(k)
                      for t in long_q for k in CLAUSE_FIELDS)
    rep = {"split": "validation", "contracts": len(long_q),
           "diagnosis": {"shortest_quarter": places(by_len[:len(by_len) // 4]), "longest_quarter": places(long_q),
                         "first_pass_not_found_clause_fields": misses,
                         "of_which_gold_has_the_clause": misses_gold}, "min_chars": len(C[long_q[0]].text),
           "calls": calls, "new_calls": new_calls, "clause_fields_filled": filled,
           "all_fields_span": {n: rnd(tot(n)) for n in per},
           "clause_fields_span": {n: rnd(c) for n, c in clause.items()},
           "second_pass_vs_first": {"span": paired_bootstrap(per["second_pass"], per["first"], "span")},
           "clause_f1_by_field": {k: {n: round(v[n].f1, 3) for n in per} for k, v in by_field.items()}}
    OUT.write_text(json.dumps(rep, indent=1))
    print(json.dumps(rep, indent=1))


if __name__ == "__main__":
    main()
