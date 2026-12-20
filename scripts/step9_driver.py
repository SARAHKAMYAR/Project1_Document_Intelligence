"""Run all Step 9 configs until complete, across free-tier daily quota resets.

Each pass runs every unfinished config (answers are cached, so finished calls are never repeated).
If anything is missing, wait one hour and try again. Gemma (busy / format problems) is given at
most GEMMA_PASSES passes; its failures are kept and reported, not hidden.
Usage: python scripts/step9_driver.py   (then: python scripts/step9_eval.py report)
"""
from __future__ import annotations

import datetime as dt
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from docintel.data.cuad import load_contracts  # noqa: E402
from docintel.evaluation.harness import Harness  # noqa: E402
from step9_eval import CONFIGS, SUBSET_ONLY, splits  # noqa: E402

ORDER = ["default", "no_context", "zero_shot", "default_rep1", "chunks", "flash_3_5", "gemma_4_31b"]
GEMMA_PASSES, MAX_HOURS = 3, 96


def main():
    C = load_contracts()
    val, sub = splits(C)
    start, gemma_tries = time.time(), 0
    while True:
        H = Harness(C)                          # fresh clients: forget yesterday's quota flag
        missing = {}
        for n in ORDER:
            if n == "gemma_4_31b":
                if gemma_tries >= GEMMA_PASSES:
                    continue
                gemma_tries += 1
            titles = sub if n in SUBSET_ONLY else val
            res = H.run(CONFIGS[n], titles)
            bad = sum(bool(d.errors) for d in res.values())
            if bad:
                missing[n] = bad
            print(dt.datetime.now().isoformat(timespec="minutes"), n, f"{len(titles) - bad}/{len(titles)} complete", flush=True)
        if not missing or (set(missing) == {"gemma_4_31b"} and gemma_tries >= GEMMA_PASSES):
            print("DONE", missing, flush=True)
            return
        if time.time() - start > MAX_HOURS * 3600:
            print("STOP after", MAX_HOURS, "hours; still missing", missing, flush=True)
            return
        print("waiting 1 hour; missing", missing, flush=True)
        time.sleep(3600)


if __name__ == "__main__":
    main()
