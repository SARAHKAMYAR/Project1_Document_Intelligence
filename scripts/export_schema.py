"""Regenerate schema/contract_extraction.schema.json and examples/ from the Pydantic models.

Usage: python scripts/export_schema.py
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.categories import CATEGORIES  # noqa: E402
from docintel.schema import ContractExtraction  # noqa: E402
from docintel.synthetic import SYNTHETIC_TEXT, validated_synthetic  # noqa: E402

schema = ContractExtraction.model_json_schema()
schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
schema["$id"] = "contract_extraction.schema.json"
(ROOT / "schema").mkdir(exist_ok=True)
(ROOT / "schema/contract_extraction.schema.json").write_text(json.dumps(schema, indent=2) + "\n")

registry = [
    {"key": c.key, "cuad_name": c.cuad_name, "group": c.group, "mode": c.mode.value,
     "value_type": c.value_type.value, "has_cuad_value_gold": c.has_cuad_value_gold, "eval_levels": [e.value for e in c.eval_levels],
     "cuad_answer_format": c.cuad_answer_format}
    for c in CATEGORIES
]
(ROOT / "schema/field_registry.json").write_text(json.dumps(registry, indent=2) + "\n")

(ROOT / "examples").mkdir(exist_ok=True)
(ROOT / "examples/synthetic_contract.txt").write_text(SYNTHETIC_TEXT)
(ROOT / "examples/synthetic_output.json").write_text(
    validated_synthetic().model_dump_json(indent=2, exclude_none=False) + "\n"
)
print(f"wrote schema ({len(json.dumps(schema))} bytes), registry ({len(registry)} fields), example")
