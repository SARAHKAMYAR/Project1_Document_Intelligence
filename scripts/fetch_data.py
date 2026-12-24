"""Get everything a fresh clone needs to rebuild the benchmark reports with 0 model calls.

  python scripts/fetch_data.py            # CUAD v1 (Zenodo) + cached model answers (GitHub release)
  python scripts/fetch_data.py --no-cache # CUAD only; reports then need new (free-tier) model calls

1. CUAD_v1.zip, 105.9 MB, CC BY 4.0, The Atticus Project: https://doi.org/10.5281/zenodo.4595826
   -> data/raw/cuad_v1/CUAD_v1/   (md5 checked)
2. benchmark-cache-v3.tar.gz from this repository's GitHub release "benchmark-cache-v3": every model answer
   used for the reports (data/interim/, ~4 MB compressed). Model outputs on public CUAD contracts only;
   no keys, no paths, no private data. -> data/interim/   (sha256 checked)

The train/dev/validation/test split and the gold values are already in git (data/splits/, data/processed/).
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CUAD_URL = "https://zenodo.org/api/records/4595826/files/CUAD_v1.zip/content"
CUAD_MD5 = "c38f490a984420b8a62600db401fafd5"
CACHE_URL = ("https://github.com/SARAHKAMYAR/contract-intelligence/releases/download/"
             "benchmark-cache-v3/benchmark-cache-v3.tar.gz")
CACHE_SHA256 = "bc25960a73e9c7499a36f65baed3a2939d799c76111bd9b2838c82be1972ae9a"


def download(url: str, dest: Path, algo: str, digest: str) -> Path:
    if dest.exists() and hashlib.new(algo, dest.read_bytes()).hexdigest() == digest:
        print(f"have {dest.relative_to(ROOT)}")
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"downloading {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "contract-intelligence-fetch"})
    with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    got = hashlib.new(algo, dest.read_bytes()).hexdigest()
    if got != digest:
        dest.unlink()
        sys.exit(f"{dest.name}: {algo} {got} != expected {digest}; file removed")
    return dest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-cache", action="store_true")
    a = ap.parse_args()
    raw = ROOT / "data/raw/cuad_v1"
    if (raw / "CUAD_v1/master_clauses.csv").exists():
        print("have data/raw/cuad_v1/CUAD_v1")
    else:
        z = download(CUAD_URL, ROOT / "data/raw/CUAD_v1.zip", "md5", CUAD_MD5)
        with zipfile.ZipFile(z) as f:
            for m in f.namelist():                                     # refuse paths outside the folder
                if m.startswith("/") or ".." in Path(m).parts:
                    sys.exit(f"unsafe path in zip: {m}")
            f.extractall(raw)
        print("extracted to data/raw/cuad_v1/")
    if not a.no_cache:
        t = download(CACHE_URL, ROOT / "data/benchmark-cache-v3.tar.gz", "sha256", CACHE_SHA256)
        with tarfile.open(t) as f:
            f.extractall(ROOT, filter="data")                          # safe extraction (no links, no ../)
        print("cached model answers in data/interim/")


if __name__ == "__main__":
    main()
