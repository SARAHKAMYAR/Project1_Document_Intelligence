"""Step 13: monitoring report from API log lines (no contract text is in them).

Usage:  docker logs docintel 2>&1 | python scripts/monitor_report.py            # print
        python scripts/monitor_report.py api.log --json reports/monitor.json   # save
Exit code 1 if an alert fires (usable in a cron job or CI).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from docintel.monitoring import Metrics, alerts  # noqa: E402


def records(lines):
    for line in lines:
        i = line.find("{")
        if i < 0 or '"event"' not in line:
            continue
        try:
            yield json.loads(line[i:])
        except json.JSONDecodeError:
            continue


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("logs", nargs="*", type=Path)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--min-requests", type=int, default=10)
    a = ap.parse_args(argv)
    m = Metrics()
    srcs = [p.read_text().splitlines() for p in a.logs] or [sys.stdin.read().splitlines()]
    for lines in srcs:
        for r in records(lines):
            m.record(r)
    snap = m.snapshot()
    fired = alerts(snap, a.min_requests)
    rows = [("requests (ok / rejected / failed)", f"{snap['requests']} ({snap['ok']} / {snap['rejected']} / {snap['failed']})"),
            ("error rate (valid requests)", snap["error_rate"]),
            ("latency p50 / p95 / max (s)", f"{snap['latency_p50_s']} / {snap['latency_p95_s']} / {snap['latency_max_s']}"),
            ("model calls (cached) / retries", f"{snap['model_calls']} ({snap['cached_calls']}) / {snap['retries']}"),
            ("tokens in / out / per doc", f"{snap['input_tokens']} / {snap['output_tokens']} / {snap['tokens_per_doc']}"),
            ("cost: actual / if paid tier (USD)", f"{snap['actual_cost_usd']} / {snap['est_cost_usd_paid_tier']}"),
            ("answers with schema issues", snap["schema_issue_doc_rate"]),
            ("unsupported values per doc", snap["unsupported_per_doc"]),
            ("review rate", snap["review_rate"]),
            ("errors by code", snap["errors_by_code"]),
            ("flags by code", snap["flags_by_code"])]
    for k, v in rows:
        print(f"{k:38s} {v}")
    print("ALERTS:" if fired else "alerts: none", *[f"\n  {x['alert']}: {x['value']} > {x['threshold']} - {x['why']}"
                                                   for x in fired])
    if a.json:
        a.json.write_text(json.dumps({"metrics": snap, "alerts": fired}, indent=1))
    return 1 if fired else 0


if __name__ == "__main__":
    sys.exit(main())
