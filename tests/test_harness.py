import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from docintel.evaluation.harness import Config  # noqa: E402
from docintel.llm import MODEL_SETTINGS, parse_json  # noqa: E402


def test_parse_json_tolerates_fences_and_text():
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json('Here you go: {"a": {"b": 2}} done') == {"a": {"b": 2}}


def test_model_settings():
    assert MODEL_SETTINGS["gemini-3.5-flash-lite"]["schema"] == "strict"
    g = MODEL_SETTINGS["gemma-4-31b-it"]
    assert g["schema"] == "prompt" and g["inline_system"] and g["thinking"] is None


def test_ablations_share_llm_calls_but_not_other_settings():
    d = Config("default")
    assert Config("no_verify", verify=False).calls_key() == d.calls_key()
    assert Config("no_postprocess", postprocess=False, verify=False).calls_key() == d.calls_key()
    assert Config("rep", tag="rep1").calls_key() != d.calls_key()
    assert Config("nc", context="none").calls_key() != d.calls_key()


def test_cost_formula():
    from step9_eval import usd_per_1000_docs
    m = {"config": {"model": "gemini-3.5-flash-lite"}, "input_tokens_per_doc": 10_000, "output_tokens_per_doc": 1_000}
    assert usd_per_1000_docs(m) == round(1000 * (10_000 * 0.30 + 1_000 * 2.50) / 1e6, 2) == 5.5
    assert usd_per_1000_docs({**m, "config": {"model": "gemini-3.5-flash"}}) is None   # price not published


def test_slow_free_models_are_paced_and_time_limited():
    from docintel.llm import MODEL_SETTINGS
    g = MODEL_SETTINGS["gemma-4-31b-it"]
    assert g["workers"] == 1 and g["min_gap"] >= 60       # ~15K input tokens/min, contracts are 9-14K
    assert g["timeout"] >= 300                            # answers take up to ~215 s
