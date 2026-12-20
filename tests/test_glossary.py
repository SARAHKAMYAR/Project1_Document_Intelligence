import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.categories import BY_KEY  # noqa: E402
from docintel.glossary import CONTEXT_CONFIGS, EXTRA_ENTRIES, FIELD_ENTRIES, GLOSSARY, context  # noqa: E402
from docintel.prompts import FIELDS  # noqa: E402

TEXT = ("This Agreement shall be governed by the laws of the State of Ohio. "
        "Either party may terminate this Agreement at any time upon 30 days notice.")


def test_every_field_has_one_entry_and_keys_are_cuad():
    keys = [e.cuad_key for e in FIELD_ENTRIES]
    assert sorted(keys) == sorted(FIELDS)
    assert all(k in BY_KEY for k in keys)


def test_roadmap_concepts_present_and_non_cuad_ones_marked():
    terms = {e.term.lower() for e in GLOSSARY}
    for c in ("force majeure", "indemnification", "governing law", "renewal term"):
        assert c in terms
    assert any("termination" in t for t in terms)
    assert all(e.cuad_key is None for e in EXTRA_ENTRIES)


def test_triggers_compile():
    for e in GLOSSARY:
        for p in e.triggers:
            re.compile(p)


def test_context_sizes_grow_and_selective_filters():
    sizes = {c: len(context(c, TEXT)) for c in CONTEXT_CONFIGS}
    assert sizes["none"] == 0 < sizes["basic"] < sizes["detailed"]
    sel = context("selective", TEXT)
    assert "Governing law" in sel and "Termination for convenience" in sel
    assert "Audit rights" not in sel and "Force majeure" not in sel
