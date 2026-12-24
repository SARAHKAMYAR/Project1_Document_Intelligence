"""v1.0.1 regressions, found by the v1.0.0 smoke test (docs/15 §4). No network: the Gemini client is replaced."""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import docintel.llm as llm  # noqa: E402
from docintel.api import create_app  # noqa: E402


@pytest.mark.parametrize("keys", [None, "short", "change-me"])
def test_server_refuses_to_start_with_missing_or_weak_keys(monkeypatch, keys):
    """Before: the service was built at the first request, so the server started and answered 500 to everything."""
    monkeypatch.delenv("DOCINTEL_AUTH", raising=False)
    if keys is None:
        monkeypatch.delenv("DOCINTEL_API_KEYS", raising=False)
    else:
        monkeypatch.setenv("DOCINTEL_API_KEYS", keys)
    with pytest.raises(RuntimeError, match="DOCINTEL_API_KEYS"):
        with TestClient(create_app()):          # runs the app's startup, as uvicorn does
            pass


def test_server_starts_with_a_good_key(monkeypatch):
    monkeypatch.delenv("DOCINTEL_AUTH", raising=False)
    monkeypatch.setenv("DOCINTEL_API_KEYS", "good-key-0123456789abcdef")
    monkeypatch.delenv("DOCINTEL_CACHE", raising=False)
    with TestClient(create_app()) as c:
        assert c.get("/health").json()["status"] == "ok"


@pytest.fixture
def no_model_key(monkeypatch):
    """No GEMINI_API_KEY anywhere: the real .env is not read, the real client cannot be built, sleeps are counted."""
    import dotenv
    import google.genai
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)

    def no_client(*a, **k):
        raise AssertionError("a client was built without a key")
    monkeypatch.setattr(google.genai, "Client", no_client)
    sleeps = []
    monkeypatch.setattr(llm.time, "sleep", lambda s: sleeps.append(s))
    return sleeps


@pytest.mark.parametrize("call", ["generate", "transcribe"])
def test_missing_model_key_fails_at_once(no_model_key, call):
    """Before: KeyError was retried like a network error, 6 attempts and about 5.5 minutes of waiting, then 503."""
    g = llm.Gemini(cache=None)
    r = g.generate("v", "system", "user") if call == "generate" else g.transcribe("v", "prompt", b"png")
    assert r.error and "GEMINI_API_KEY" in r.error
    assert r.attempts == 1 and sum(no_model_key) == 0
