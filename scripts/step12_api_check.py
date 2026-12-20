"""Step 12: latency, resources and reliability of the running API (dev PDFs only, public CUAD data).

Usage (container running, see docs/12_api.md):
  DOCINTEL_URL=http://127.0.0.1:8765 DOCINTEL_KEY=... python scripts/step12_api_check.py --container docintel-test
Writes reports/step12_api_check.json. With the container's default (no cache) every run makes real model calls:
4 PDFs x 2 rounds = 8 extraction calls + 4 page-image calls.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
PDFS = sorted((ROOT / "data/interim/step11/pdfs").iterdir())


def send(client, url, key, path: Path | None = None, data: bytes | None = None, name: str | None = None,
         headers: dict | None = None) -> dict:
    data = path.read_bytes() if path else data
    name = path.name if path else name
    t0 = time.perf_counter()
    try:
        r = client.post(f"{url}/v1/extract", files={"file": (name, data)},
                        headers={"X-API-Key": key} if headers is None else headers, timeout=900)
    except httpx.HTTPError as e:
        return {"status": None, "error": type(e).__name__, "seconds": round(time.perf_counter() - t0, 2)}
    out = {"status": r.status_code, "seconds": round(time.perf_counter() - t0, 2), "bytes": len(data)}
    if r.status_code == 200:
        x = r.json()
        out.update(server_seconds=float(r.headers["X-Processing-Seconds"]), review=x["review"]["status"],
                   pages=x["document"]["page_count"], text_source=x["document"]["text_source"],
                   found=sum(f["status"] == "found" for f in x["fields"].values()))
    else:
        out["error"] = r.json()["error"]["code"]
    return out


class Sampler(threading.Thread):
    """docker stats every ~1 s: memory (MiB) and CPU %."""

    def __init__(self, container: str):
        super().__init__(daemon=True)
        self.container, self.mem, self.cpu, self.stop = container, [], [], threading.Event()

    def run(self):
        while not self.stop.is_set():
            r = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}|{{.CPUPerc}}",
                                self.container], capture_output=True, text=True)
            try:
                mem, cpu = r.stdout.strip().split("|")
                v = mem.split("/")[0].strip()
                self.mem.append(float(v[:-3]) * (1024 if v.endswith("GiB") else 1 / 1024 if v.endswith("KiB") else 1))
                self.cpu.append(float(cpu.rstrip("%")))
            except ValueError:
                pass


def summary(rows):
    ok = [r["seconds"] for r in rows if r["status"] == 200]
    return {"requests": len(rows), "ok": len(ok), "median_s": round(statistics.median(ok), 2) if ok else None,
            "max_s": max(ok) if ok else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--container", default=None)
    a = ap.parse_args()
    url, key = os.environ.get("DOCINTEL_URL", "http://127.0.0.1:8765"), os.environ["DOCINTEL_KEY"]
    rep: dict = {"url_host": "local", "pdfs": [p.name for p in PDFS]}
    with httpx.Client() as c:
        idle = None
        if a.container:
            s = Sampler(a.container)
            r = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", a.container],
                               capture_output=True, text=True)
            idle = r.stdout.strip()
            s.start()
        seq = [send(c, url, key, p) for p in PDFS]                      # one after another
        t0 = time.perf_counter()
        with ThreadPoolExecutor(len(PDFS)) as ex:                       # all at once (limit: 2 in parallel)
            par = list(ex.map(lambda p: send(c, url, key, p), PDFS))
        par_wall = round(time.perf_counter() - t0, 2)
        bad = {
            "no_key": send(c, url, key, PDFS[0], headers={}),
            "wrong_key": send(c, url, key, PDFS[0], headers={"X-API-Key": "wrong"}),
            "empty": send(c, url, key, data=b"", name="a.pdf"),
            "fake_pdf": send(c, url, key, data=b"hello", name="a.pdf"),
            "broken_pdf": send(c, url, key, data=b"%PDF-1.4 broken", name="a.pdf"),
            "docx": send(c, url, key, data=b"PK\x03\x04", name="a.docx"),
            "too_large_25MB": send(c, url, key, data=b"%PDF-" + b"0" * (25 * 2**20), name="big.pdf"),
        }
        health = c.get(f"{url}/health").json()
        if a.container:
            s.stop.set()
            s.join()
    rep.update(sequential={"summary": summary(seq), "rows": seq},
               parallel_4={"summary": summary(par), "wall_seconds": par_wall, "rows": par},
               rejected={k: {"status": v["status"], "error": v.get("error"), "seconds": v["seconds"]}
                         for k, v in bad.items()},
               health_counts=health["counts"])
    if a.container:
        rep["resources"] = {"idle_mem": idle, "peak_mem_mib": round(max(s.mem), 1) if s.mem else None,
                            "peak_cpu_pct": max(s.cpu) if s.cpu else None, "samples": len(s.mem)}
        img = subprocess.run(["docker", "image", "ls", "docintel:0.12", "--format", "{{.Size}}"],
                             capture_output=True, text=True).stdout.strip()
        rep["resources"]["image_size"] = img
    (ROOT / "reports/step12_api_check.json").write_text(json.dumps(rep, indent=1))
    print(json.dumps({k: rep[k] for k in ("rejected", "health_counts")}, indent=1))
    print("sequential", rep["sequential"]["summary"], "| parallel", rep["parallel_4"]["summary"], par_wall)
    for r in seq + par:
        print(r)
    print(rep.get("resources"))


if __name__ == "__main__":
    main()
