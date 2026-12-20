"""Load CUAD v1 into one clean object per contract.

Sources (all from the official release, see docs/02_data_preparation.md):
* CUAD_v1.json         -> contract text + gold spans with exact character offsets
* master_clauses.csv   -> gold normalized answers ("Answer" columns)
* full_contract_txt/   -> same text as the JSON (used for checks)
* full_contract_pdf/   -> original documents (+ contract type from the folder name)

Join key = the JSON title (NFC-normalized), which equals the TXT file stem. CSV file
names and PDF names differ in small ways (&, ', trailing spaces/dashes, accents), so
they are joined through `name_key`. The loader fails loudly if any join is not 1:1.
"""

from __future__ import annotations

import csv
import json
import re
import unicodedata
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

from ..categories import DATASET_NAMES, KEY_BY_DATASET_NAME

DEFAULT_ROOT = Path(__file__).resolve().parents[3] / "data/raw/cuad_v1/CUAD_v1"

# CSV answer column names. One header has a typo in CUAD ("- Answer" with a space).
ANSWER_COLUMN = {k: f"{n}-Answer" for k, n in DATASET_NAMES.items()}
ANSWER_COLUMN["notice_to_terminate_renewal"] = "Notice Period To Terminate Renewal- Answer"

# PDF folder name -> README contract type (folders are spelled inconsistently)
_TYPE_ALIASES = {
    "affiliate agreement": "Affiliate", "affiliate agreements": "Affiliate",
    "agency agreements": "Agency", "co branding": "Co-Branding",
    "collaboration": "Collaboration", "consulting agreements": "Consulting",
    "development": "Development", "distributor": "Distributor", "endorsement": "Endorsement",
    "endorsement agreement": "Endorsement", "franchise": "Franchise", "hosting": "Hosting",
    "ip": "IP", "joint venture": "Joint Venture", "joint venture filing": "Joint Venture",
    "license agreements": "License", "maintenance": "Maintenance",
    "manufacturing": "Manufacturing", "marketing": "Marketing",
    "non compete non solicit": "Non-Compete/No-Solicit", "outsourcing": "Outsourcing",
    "promotion": "Promotion", "reseller": "Reseller", "service": "Service",
    "sponsorship": "Sponsorship", "strategic alliance": "Strategic Alliance",
    "supply": "Supply", "transportation": "Transportation",
}


# Title key -> PDF key, where the PDF file name differs by more than punctuation.
_PDF_ALIASES = {
    "harpoontherapeuticsinc_20200312_10_k_ex_10_18_12051356_ex_10_18_development_agreement":
    "harpoontherapeuticsinc_20200312_10_k_ex_10_18_12051356_ex_10_18_development_agreement_option_agreement",
}


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def name_key(name: str) -> str:
    """Loose file-name key: drops extension/quotes, maps punctuation to '_', trims '_'."""
    s = nfc(name).strip().strip("'")
    s = re.sub(r"\.(pdf|txt)$", "", s, flags=re.I)
    s = re.sub(r"[\W_]+", "_", s)
    return s.strip("_").lower()


def contract_type_from_folder(folder: str) -> str:
    k = " ".join(re.sub(r"[^a-z ]", " ", folder.lower()).split())
    return _TYPE_ALIASES[k]


@dataclass(frozen=True)
class Span:
    start: int
    text: str

    @property
    def end(self) -> int:
        return self.start + len(self.text)


@dataclass
class Contract:
    title: str
    text: str
    pdf_path: Path
    txt_path: Path
    contract_type: str
    spans: dict[str, list[Span]]            # field key -> gold spans (may be empty)
    answers: dict[str, str]                 # field key -> raw CSV answer ('' if blank)
    csv_filename: str = field(repr=False)

    @cached_property
    def n_chars(self) -> int:
        return len(self.text)

    def has_clause(self, key: str) -> bool:
        return bool(self.spans[key])


def load_contracts(root: Path = DEFAULT_ROOT) -> dict[str, Contract]:
    root = Path(root)
    data = json.load(open(root / "CUAD_v1.json", encoding="utf-8"))["data"]

    txt_by_key = {name_key(p.name): p for p in (root / "full_contract_txt").glob("*.txt")}
    pdf_by_key: dict[str, Path] = {}
    for p in (root / "full_contract_pdf").rglob("*"):
        if p.suffix.lower() == ".pdf":
            pdf_by_key[name_key(p.name)] = p

    csv.field_size_limit(10**9)
    with open(root / "master_clauses.csv", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    row_by_key = {name_key(r["Filename"]): r for r in rows}

    for what, d, n in (("txt", txt_by_key, 510), ("pdf", pdf_by_key, 510), ("csv", row_by_key, 510)):
        if len(d) != n:
            raise ValueError(f"{what}: expected {n} unique name keys, got {len(d)}")

    out: dict[str, Contract] = {}
    for doc in data:
        title = nfc(doc["title"])
        k = name_key(title)
        para = doc["paragraphs"][0]
        spans: dict[str, list[Span]] = {key: [] for key in DATASET_NAMES}
        for qa in para["qas"]:
            key = KEY_BY_DATASET_NAME[qa["id"].split("__")[-1]]
            spans[key] = sorted({Span(a["answer_start"], a["text"]) for a in qa["answers"]},
                                key=lambda s: (s.start, s.end))
        row = row_by_key[k]
        pdf = pdf_by_key[_PDF_ALIASES.get(k, k)]
        out[title] = Contract(
            title=title,
            text=para["context"],
            pdf_path=pdf,
            txt_path=txt_by_key[k],
            contract_type=contract_type_from_folder(pdf.parent.name),
            spans=spans,
            answers={key: row[col].strip() for key, col in ANSWER_COLUMN.items()},
            csv_filename=row["Filename"],
        )
    if len(out) != 510:
        raise ValueError(f"expected 510 contracts, got {len(out)}")
    return out
