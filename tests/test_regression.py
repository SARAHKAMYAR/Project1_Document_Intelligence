"""Step 13: the regression check reproduces the baseline and catches a planted bug.
Needs the CUAD data and the Step 9 answer cache (local only); skipped elsewhere. 0 model calls."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

pytestmark = pytest.mark.skipif(
    not (ROOT / "data/raw/cuad_v1").exists() or not (ROOT / "data/interim/step9/llm_cache.jsonl").exists(),
    reason="needs CUAD data and the Step 9 answer cache")


def test_current_code_matches_baseline():
    import regression
    cur = regression.run()
    assert cur["cache_misses"] == 0
    assert regression.compare(cur, json.loads(regression.BASELINE.read_text())) == []


def test_planted_bug_is_caught(monkeypatch):
    import regression

    import docintel.pipeline as P
    real = P.parse_answer

    def lose_parties(data, resolve=True):              # bug: party names lost while parsing
        out = real(data, resolve)
        out["parties"] = type(out["parties"])(out["parties"].status, out["parties"].quotes, None)
        return out
    monkeypatch.setattr(P, "parse_answer", lose_parties)
    bad = regression.compare(regression.run(), json.loads(regression.BASELINE.read_text()))
    assert any(b.startswith("value_f1:") for b in bad) and any("[parties]" in b for b in bad)
