"""Monitoring (Step 13): add up per-request records into metrics, check alert rules.

The same code serves the live endpoint (GET /metrics) and the offline report (scripts/monitor_report.py,
which reads the JSON log lines). Records hold only numbers, codes and hashes - never contract text, file
names or keys (see api.py) - so metrics and logs can be shared without exposing documents.
"""
from __future__ import annotations

import collections
import statistics
import threading

LATENCY_WINDOW = 1000          # percentiles over the last N successful requests

# Alert rules: (name, metric, operator, threshold, why). Normal values measured on the 102 validation contracts
# through the pipeline (docs/13 §2): schema issues 11.8 % of answers, 0.36 unsupported values per document,
# review rate 43.1 %. Latency from docs/12 §5. Thresholds: about 2x normal (1.5x for the review rate).
ALERTS = [
    ("error_rate", "error_rate", ">", 0.05, "more than 5 % of valid requests failed (429/503/500)"),
    ("latency_p95", "latency_p95_s", ">", 60.0, "p95 above 60 s (measured 2.5-41 s)"),
    ("retries", "retries_per_call", ">", 0.5, "more than one retry per two model calls"),
    ("schema", "schema_issue_doc_rate", ">", 0.25, "answers breaking the schema: > 25 % (normal 11.8 %)"),
    ("unsupported", "unsupported_per_doc", ">", 0.75, "values rejected by the verifier: > 0.75 per doc (normal 0.36)"),
    ("review_rate", "review_rate", ">", 0.65, "documents sent to review: > 65 % (normal 43 %)"),
    ("daily_quota", "quota_errors", ">", 0, "the model quota was hit"),
]


class Metrics:
    def __init__(self):
        self._lock = threading.Lock()
        self.c: collections.Counter = collections.Counter()
        self.by_status: collections.Counter = collections.Counter()
        self.errors: collections.Counter = collections.Counter()
        self.retry_errors: collections.Counter = collections.Counter()
        self.flags: collections.Counter = collections.Counter()
        self.sources: collections.Counter = collections.Counter()
        self.cost = 0.0
        self.latency: collections.deque = collections.deque(maxlen=LATENCY_WINDOW)

    def record(self, r: dict):
        if r.get("event") != "extract":
            return
        with self._lock:
            st = r.get("status")
            self.c["requests"] += 1
            self.by_status[str(st)] += 1
            if r.get("error"):
                self.errors[r["error"]] += 1
            if st == 200:
                self.c["ok"] += 1
                self.latency.append(r.get("seconds", 0.0))
                self.c["needs_review"] += r.get("review") == "needs_review"
                self.c["repaired"] += bool(r.get("repaired"))
                self.c["schema_issue_docs"] += r.get("schema_issues", 0) > 0
                self.c["unsupported_values"] += r.get("unsupported_values", 0)
                self.c["pages"] += r.get("pages") or 0
                self.flags.update(r.get("flags_by_code") or {})
                if r.get("text_source"):
                    self.sources[r["text_source"]] += 1
            elif st in (429, 500, 503):
                self.c["failed"] += 1
                self.c["quota_errors"] += r.get("error") == "model_quota_exhausted"
            elif st is not None:
                self.c["rejected"] += 1
            for k in ("calls", "cached_calls", "attempts", "retries", "input_tokens", "output_tokens"):
                self.c[k] += r.get(k) or 0
            self.retry_errors.update(r.get("retry_errors") or [])
            self.cost += r.get("est_cost_usd") or 0.0

    def snapshot(self) -> dict:
        with self._lock:
            c, lat = self.c, sorted(self.latency)
            ok, valid = c["ok"], c["ok"] + c["failed"]
            live_calls = c["calls"] - c["cached_calls"]
            return {
                "requests": c["requests"], "by_status": dict(self.by_status), "errors_by_code": dict(self.errors),
                "ok": ok, "rejected": c["rejected"], "failed": c["failed"], "quota_errors": c["quota_errors"],
                "error_rate": round(c["failed"] / valid, 4) if valid else 0.0,
                "latency_p50_s": round(statistics.median(lat), 3) if lat else None,
                "latency_p95_s": round(lat[min(len(lat) - 1, int(0.95 * len(lat)))], 3) if lat else None,
                "latency_max_s": lat[-1] if lat else None,
                "model_calls": c["calls"], "cached_calls": c["cached_calls"], "retries": c["retries"],
                "retries_per_call": round(c["retries"] / live_calls, 3) if live_calls else 0.0,
                "retry_errors": dict(self.retry_errors),
                "input_tokens": c["input_tokens"], "output_tokens": c["output_tokens"],
                "tokens_per_doc": round((c["input_tokens"] + c["output_tokens"]) / ok) if ok else None,
                "est_cost_usd_paid_tier": round(self.cost, 4), "actual_cost_usd": 0.0,
                "schema_issue_doc_rate": round(c["schema_issue_docs"] / ok, 4) if ok else 0.0,
                "unsupported_values": c["unsupported_values"],
                "unsupported_per_doc": round(c["unsupported_values"] / ok, 3) if ok else 0.0,
                "repaired": c["repaired"], "review_rate": round(c["needs_review"] / ok, 4) if ok else 0.0,
                "flags_by_code": dict(self.flags), "text_source": dict(self.sources), "pages": c["pages"],
            }


def alerts(snap: dict, min_requests: int = 10) -> list[dict]:
    """Rules that fire. Rates need at least `min_requests` valid requests to mean anything."""
    out = []
    enough = snap["ok"] + snap["failed"] >= min_requests
    for name, metric, op, thr, why in ALERTS:
        v = snap.get(metric)
        if v is None or (not enough and metric not in ("quota_errors",)):
            continue
        if (op == ">" and v > thr) or (op == "<" and v < thr):
            out.append({"alert": name, "value": v, "threshold": thr, "why": why})
    return out


def prometheus(snap: dict) -> str:
    """Prometheus text format, for a scraper if one is ever added (none is needed today)."""
    lines = []
    for k, v in snap.items():
        if isinstance(v, (int, float)) and v is not None:
            lines.append(f"docintel_{k} {v}")
        elif isinstance(v, dict):
            for label, n in v.items():
                lines.append(f'docintel_{k}{{key="{label}"}} {n}')
    return "\n".join(lines) + "\n"
