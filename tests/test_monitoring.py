"""Step 13: metrics, alert rules, log report, retries and usage accounting. No network."""
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts"))

from pdfgen import make_pdf  # noqa: E402
from test_api import KEY, post  # noqa: E402
from test_pipeline import PAGE1, PAGE2, FakeLLM, answer  # noqa: E402

import monitor_report  # noqa: E402
from docintel.llm import LLMResult, est_cost_usd  # noqa: E402
from docintel.monitoring import Metrics, alerts, prometheus  # noqa: E402
from docintel.pipeline import Pipeline, PipelineConfig  # noqa: E402


def ok(**kw):
    r = {"event": "extract", "status": 200, "seconds": 3.0, "review": "accepted", "calls": 1, "attempts": 1,
         "input_tokens": 1000, "output_tokens": 100, "est_cost_usd": 0.00055, "schema_issues": 0,
         "unsupported_values": 0, "flags_by_code": {}}
    r.update(kw)
    return r


def test_metrics_add_up_and_percentiles():
    m = Metrics()
    for s in range(1, 21):
        m.record(ok(seconds=float(s)))
    m.record({"event": "extract", "status": 415, "error": "unsupported_format"})
    m.record({"event": "extract", "status": 503, "error": "model_unavailable", "calls": 1, "attempts": 4,
              "retries": 3, "retry_errors": ["503", "503", "503"]})
    s = m.snapshot()
    assert (s["requests"], s["ok"], s["rejected"], s["failed"]) == (22, 20, 1, 1)
    assert s["latency_p50_s"] == 10.5 and s["latency_p95_s"] == 20.0 and s["error_rate"] == round(1 / 21, 4)
    assert s["retries"] == 3 and s["retry_errors"] == {"503": 3} and s["input_tokens"] == 20000
    assert s["est_cost_usd_paid_tier"] == 0.011 and s["actual_cost_usd"] == 0.0


def test_alerts_fire_only_with_enough_requests():
    m = Metrics()
    for _ in range(5):
        m.record(ok(review="needs_review", unsupported_values=2))
    assert [a["alert"] for a in alerts(m.snapshot())] == []                # 5 < 10 requests: no rate alerts
    for _ in range(5):
        m.record(ok(review="needs_review", unsupported_values=2))
    assert {a["alert"] for a in alerts(m.snapshot())} == {"unsupported", "review_rate"}


def test_quota_alert_fires_at_once():
    m = Metrics()
    m.record({"event": "extract", "status": 429, "error": "model_quota_exhausted"})
    assert [a["alert"] for a in alerts(m.snapshot())] == ["daily_quota"]


def test_prometheus_text():
    m = Metrics()
    m.record(ok(flags_by_code={"ambiguous_value": 2}))
    t = prometheus(m.snapshot())
    assert "docintel_ok 1" in t and 'docintel_flags_by_code{key="ambiguous_value"} 2' in t


def test_cost_estimate_uses_paid_tier_prices():
    assert est_cost_usd("gemini-3.5-flash-lite", 1_000_000, 100_000) == 0.55
    assert est_cost_usd("unknown-model", 1, 1) is None


class RetryLLM(FakeLLM):
    """Answers like Gemini after two failed attempts (503, 429)."""
    def generate(self, *a, **k):
        r = super().generate(*a, **k)
        return LLMResult(r.key, r.text, r.data, r.in_tok, r.out_tok, r.seconds, r.finish, None, False,
                         3, 25.0, ("503", "429"))

    def transcribe(self, *a, **k):
        return LLMResult("k", PAGE2, None, 10, 5, 0.1, "STOP", None, False, 1, 0.1, ())


def test_pipeline_counts_retries_and_image_calls():
    res = Pipeline(PipelineConfig(cache=None, image_pages=("gemini",)), llm=RetryLLM(answer())).extract_pdf(
        make_pdf([PAGE1, None]), filename="c.pdf")
    lg = res.log
    assert lg["calls"] == 2 and lg["image_calls"] == 1                     # extraction + page image
    assert lg["attempts"] == 4 and lg["retries"] == 2 and lg["retry_errors"] == ["503", "429"]
    assert lg["input_tokens"] == 110 and lg["output_tokens"] == 55
    assert lg["est_cost_usd"] == est_cost_usd("gemini-3.5-flash-lite", 110, 55)
    assert lg["schema_issues"] == 0 and isinstance(lg["flags_by_code"], dict)


def test_metrics_endpoint_and_failed_calls_still_count_tokens(make_client):
    class FailAfterRetries(FakeLLM):
        def generate(self, *a, **k):
            return LLMResult("k", None, None, 0, 0, 0.0, None, "503: busy", False, 4, 70.0, ("503",) * 4)
    c, svc = make_client(FailAfterRetries(answer()))
    assert post(c).status_code == 503
    assert c.get("/metrics").status_code == 401                               # key needed
    assert svc.metrics.snapshot()["requests"] == 1                            # a /metrics 401 is not an extract
    m = c.get("/metrics", headers={"X-API-Key": KEY}).json()
    assert m["metrics"]["failed"] == 1 and m["metrics"]["retries"] == 3 and m["metrics"]["retry_errors"] == {"503": 4}
    assert [a["alert"] for a in m["alerts"]] == []                            # 1 request: too few for rates
    t = c.get("/metrics?format=prometheus", headers={"X-API-Key": KEY}).text
    assert "docintel_failed 1" in t


def test_report_from_api_logs_matches_live_metrics(make_client, caplog, tmp_path):
    c, svc = make_client()
    with caplog.at_level(logging.INFO, logger="docintel"):
        for _ in range(3):
            post(c)
        post(c, b"", "a.pdf")
        post(c, key="bad")
    logf = tmp_path / "api.log"
    logf.write_text("\n".join(f"2026-12-20 INFO docintel.api {r.getMessage()}" for r in caplog.records))
    out = tmp_path / "m.json"
    assert monitor_report.main([str(logf), "--json", str(out)]) == 0
    offline = json.loads(out.read_text())["metrics"]
    live = svc.metrics.snapshot()
    for k in ("requests", "ok", "rejected", "failed", "input_tokens", "review_rate", "errors_by_code"):
        assert offline[k] == live[k], k
    assert offline["requests"] == 5 and offline["errors_by_code"] == {"empty_file": 1, "unauthorized": 1}
