"""Shared test fixtures."""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from test_pipeline import FakeLLM, answer  # noqa: E402

from docintel.api import Service, create_app  # noqa: E402
from docintel.pipeline import Pipeline, PipelineConfig  # noqa: E402

KEY = "test-key-0123456789abcdef"


@pytest.fixture
def make_client(monkeypatch):
    def make(llm=None, **env):
        monkeypatch.setenv("DOCINTEL_API_KEYS", KEY)
        for k, v in env.items():
            monkeypatch.setenv(k, str(v))
        pipe = Pipeline(PipelineConfig(cache=None), llm=llm or FakeLLM(answer()))
        svc = Service(pipeline=pipe)
        return TestClient(create_app(svc)), svc
    return make
