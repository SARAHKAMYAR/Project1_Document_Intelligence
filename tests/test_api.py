"""Step 12: HTTP API tests. No network: the pipeline uses the fake LLM from test_pipeline."""
import json
import logging
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from pdfgen import make_pdf  # noqa: E402
from test_pipeline import PAGE1, PAGE2, FakeLLM, answer  # noqa: E402

from docintel.api import Service  # noqa: E402
from docintel.llm import LLMResult  # noqa: E402
from docintel.pipeline import Pipeline, PipelineConfig  # noqa: E402
from docintel.schema import ContractExtraction  # noqa: E402

KEY = "test-key-0123456789abcdef"
PDF = make_pdf([PAGE1, PAGE2])


def post(client, data=PDF, name="contract.pdf", key=KEY):
    return client.post("/v1/extract", files={"file": (name, data, "application/pdf")},
                       headers={"X-API-Key": key} if key else {})


def test_extract_pdf_returns_valid_schema_json(make_client):
    c, svc = make_client()
    r = post(c)
    assert r.status_code == 200, r.text
    x = ContractExtraction.model_validate_json(r.text)
    assert x.fields.governing_law.value[0].subdivision == "New York"
    assert r.headers["X-Review-Status"] == x.review.status and r.headers["X-LLM-Calls"] == "1"
    assert len(r.headers["X-Request-ID"]) == 16 and float(r.headers["X-Processing-Seconds"]) >= 0
    assert svc.counts == {"requests": 1, "ok": 1, "rejected": 0, "failed": 0}


def test_extract_utf8_text(make_client):
    c, _ = make_client()
    r = post(c, (PAGE1 + "\n\n" + PAGE2).encode(), "contract.txt")
    assert r.status_code == 200 and r.json()["document"]["text_source"] == "cuad_txt"


@pytest.mark.parametrize("key", [None, "wrong-key"])
def test_requests_without_valid_key_are_rejected(make_client, key):
    c, _ = make_client()
    r = post(c, key=key)
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"
    assert c.app.state.service.counts["rejected"] == 1


def test_server_refuses_to_start_without_keys(monkeypatch):
    monkeypatch.delenv("DOCINTEL_API_KEYS", raising=False)
    monkeypatch.delenv("DOCINTEL_AUTH", raising=False)
    with pytest.raises(RuntimeError):
        Service(pipeline=Pipeline(PipelineConfig(cache=None), llm=FakeLLM(answer())))


@pytest.mark.parametrize("keys", ["change-me", "short-key", f"{KEY},change-me", "CHANGE-ME"])
def test_server_refuses_weak_or_example_keys(monkeypatch, keys):
    monkeypatch.setenv("DOCINTEL_API_KEYS", keys)
    monkeypatch.delenv("DOCINTEL_AUTH", raising=False)
    with pytest.raises(RuntimeError, match="16 characters"):
        Service(pipeline=Pipeline(PipelineConfig(cache=None), llm=FakeLLM(answer())))


@pytest.mark.parametrize("data,name,status,code", [
    (b"", "a.pdf", 400, "empty_file"),
    (b"hello", "a.pdf", 415, "not_a_pdf"),
    (b"PK\x03\x04 docx", "a.docx", 415, "unsupported_format"),
    (b"\xff\xfe\x00bad", "a.txt", 415, "bad_text_encoding"),
    (b"%PDF-1.4 broken", "a.pdf", 422, "unreadable_pdf"),
])
def test_bad_files_are_rejected_with_clear_codes(make_client, data, name, status, code):
    c, svc = make_client()
    r = post(c, data, name)
    assert r.status_code == status and r.json()["error"]["code"] == code
    assert svc.counts["rejected"] == 1


def test_size_and_page_limits(make_client):
    c, _ = make_client(DOCINTEL_MAX_MB=0)                    # 0 MB: every file is too large
    assert post(c).json()["error"]["code"] == "file_too_large"
    c, _ = make_client(DOCINTEL_MAX_MB=20, DOCINTEL_MAX_PAGES=1)
    r = post(c)
    assert r.status_code == 413 and r.json()["error"]["code"] == "too_many_pages"


def test_missing_file_field_is_bad_request(make_client):
    c, _ = make_client()
    r = c.post("/v1/extract", headers={"X-API-Key": KEY})
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_request"


def test_model_failure_is_503_not_an_empty_extraction(make_client):
    c, svc = make_client(FakeLLM(answer(), fail=True))
    r = post(c)
    assert r.status_code == 503 and r.json()["error"]["code"] == "model_unavailable"
    assert r.headers["Retry-After"] and svc.counts["failed"] == 1


def test_quota_name_is_logged_but_not_returned(make_client, caplog):
    class MinuteQuota(FakeLLM):
        def generate(self, *a, **k):
            return LLMResult("k", None, None, 0, 0, 0.0, None,
                             "429: RESOURCE_EXHAUSTED. " + "x" * 290 + " | quotaId': 'GenerateContentInputTokensPerModelPerMinute-FreeTier'",
                             False)
    c, svc = make_client(MinuteQuota(answer()))
    with caplog.at_level(logging.INFO, logger="docintel"):
        r = post(c)
    assert r.status_code == 429 and "quotaId" not in r.text
    assert svc.quota_hit_at is None                           # per-minute: not a daily block
    rec = json.loads(next(x.getMessage() for x in caplog.records if '"status": 429' in x.getMessage()))
    assert rec["detail"] == "GenerateContentInputTokensPerModelPerMinute-FreeTier"


class QuotaLLM(FakeLLM):
    def generate(self, *a, **k):
        self.calls.append(a)
        return LLMResult("k", None, None, 0, 0, 0.0, None, "429: Quota exceeded ... PerDay ...", False)


def test_daily_quota_gives_429_and_stops_calling_the_model(make_client):
    llm = QuotaLLM(answer())
    c, _ = make_client(llm)
    assert post(c).status_code == 429
    r = post(c)
    assert r.status_code == 429 and r.json()["error"]["code"] == "model_quota_exhausted"
    assert len(llm.calls) == 1                                # second request did not reach the model


def test_no_readable_text_is_422(make_client):
    c, _ = make_client(**{})
    c.app.state.service.pipeline.cfg = PipelineConfig(cache=None, image_pages=())
    r = post(c, make_pdf([None]))
    assert r.status_code == 422 and r.json()["error"]["code"] == "no_readable_text"


def test_busy_server_returns_503(make_client):
    c, svc = make_client(DOCINTEL_MAX_PARALLEL=1, DOCINTEL_WAIT_SECONDS=0)
    svc.slots.acquire()                                       # the only slot is taken
    try:
        r = post(c)
    finally:
        svc.slots.release()
    assert r.status_code == 503 and r.json()["error"]["code"] == "busy"


def test_logs_contain_no_contract_text_or_filename(make_client, caplog):
    c, _ = make_client()
    with caplog.at_level(logging.INFO, logger="docintel"):
        post(c, name="SecretCo_merger.pdf")
    text = " ".join(r.getMessage() for r in caplog.records)
    rec = json.loads(next(r.getMessage() for r in caplog.records if '"event": "extract"' in r.getMessage()))
    assert rec["status"] == 200 and rec["input_tokens"] == 100 and len(rec["doc"]) == 12
    for secret in ("SecretCo", "Acme", "New York", "SUPPLY AGREEMENT", KEY):
        assert secret not in text


def test_nothing_written_to_disk(make_client, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    c, _ = make_client()
    assert post(c).status_code == 200
    assert list(tmp_path.iterdir()) == []


def test_parallel_requests(make_client):
    # Many pages + many threads: before the PDFium lock this crashed the process (segfault) in ~1 of 2 runs.
    c, svc = make_client(DOCINTEL_MAX_PARALLEL=4)
    big = make_pdf([PAGE1, PAGE2] * 20)
    codes = []
    ts = [threading.Thread(target=lambda: codes.append(post(c, big).status_code)) for _ in range(12)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert codes == [200] * 12 and svc.counts["ok"] == 12


def test_health_and_schema_need_no_key(make_client):
    c, _ = make_client()
    h = c.get("/health").json()
    assert h["status"] == "ok" and "Google may use inputs" in h["data_notice"]
    assert c.get("/v1/schema").json() == json.loads((ROOT / "schema/contract_extraction.schema.json").read_text())
