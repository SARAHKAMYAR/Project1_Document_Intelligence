"""Step 11: freeze the few-shot examples (built from the DEV example pool, Step 5) into the package,
so the pipeline runs without the CUAD dataset. Output: src/docintel/resources/few_shot_examples.json
Usage: python scripts/step11_freeze_examples.py
"""
from __future__ import annotations

import json
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.prompts import build_examples  # noqa: E402


def main():
    C = load_contracts()
    s5 = json.loads((ROOT / "reports/step5_prompts.json").read_text())
    gold_rows = {(r["title"], r["field"]): r for r in map(json.loads, (ROOT / "data/processed/gold_values.jsonl").read_text().splitlines())}
    ex = build_examples(C, gold_rows, s5["example_pool"])
    out = ROOT / "src/docintel/resources/few_shot_examples.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"source": "CUAD v1 (CC BY 4.0), dev example pool of Step 5",
                               "examples": [asdict(e) for e in ex]}, indent=1, ensure_ascii=False))
    print(f"wrote {out.relative_to(ROOT)}: {len(ex)} examples")


if __name__ == "__main__":
    main()
