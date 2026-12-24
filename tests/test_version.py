"""Release check: the package version and pyproject.toml must agree (they differed before v1.0.0)."""
import tomllib
from pathlib import Path

import docintel

ROOT = Path(__file__).resolve().parents[1]


def test_package_version_matches_pyproject():
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert docintel.__version__ == meta["project"]["version"]
