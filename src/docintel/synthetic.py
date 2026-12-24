"""A small SYNTHETIC contract used to exercise the schema.

It is not a CUAD document. Its clauses paraphrase the examples given in
CUAD_v1_README.txt (Nevada governing law, 'five (5) years following the Effective
Date', 'successive one (1) year periods', a redacted day). Evidence offsets are
computed from the text, never typed by hand.
"""

from __future__ import annotations

import datetime as dt
import hashlib

from .categories import CATEGORIES, ValueType
from .schema import ContractExtraction

SYNTHETIC_TEXT = (
    "EXCLUSIVE DISTRIBUTION AGREEMENT\n\n"
    "This Exclusive Distribution Agreement is entered into on the 10th day of February, 2014 "
    "by and between Northwind Components, Inc. (\"Supplier\") and Bluefield Retail LLC "
    "(\"Distributor\").\n\n"
    "1. TERM. The initial term of this Agreement commences as of the Effective Date and, unless "
    "terminated earlier, shall continue until five (5) years following the Effective Date. This "
    "Agreement is effective as of February 10, 2014. Thereafter it shall be automatically renewed "
    "for successive one (1) year periods unless either party gives notice of non-renewal at least "
    "sixty (60) days prior to the end of the then-current term.\n\n"
    "2. EXCLUSIVITY. During the term, Supplier shall not appoint any other distributor of the "
    "Products in the Territory.\n\n"
    "3. WARRANTY. Supplier warrants that the Products shall be free from defects for twelve (12) "
    "months after delivery.\n\n"
    "4. GOVERNING LAW. This Agreement shall be governed by and construed in accordance with the "
    "laws of the State of Nevada.\n\n"
    "Signed on January __, 2014 (amendment schedule).\n"
)


def _ev(eid: str, quote: str, text: str = SYNTHETIC_TEXT, page: int | None = 1) -> dict:
    start = text.index(quote)
    if text.count(quote) != 1:
        raise ValueError(f"quote is not unique: {quote!r}")
    return {"id": eid, "text": quote, "char_start": start, "char_end": start + len(quote), "page": page}


def _not_found(c) -> dict:
    return {"status": "not_found", "value": False if c.value_type is ValueType.BOOLEAN else None}


def build_synthetic_extraction() -> dict:
    f: dict[str, dict] = {c.key: _not_found(c) for c in CATEGORIES}

    f["document_name"] = {"status": "found", "value": "Exclusive Distribution Agreement",
                          "evidence": [_ev("e1", "EXCLUSIVE DISTRIBUTION AGREEMENT")]}
    f["parties"] = {
        "status": "found",
        "value": [
            {"name": "Northwind Components, Inc.", "defined_term": "Supplier", "evidence_ids": ["e1"]},
            {"name": "Bluefield Retail LLC", "defined_term": "Distributor", "evidence_ids": ["e2"]},
        ],
        "evidence": [_ev("e1", "Northwind Components, Inc. (\"Supplier\")"),
                     _ev("e2", "Bluefield Retail LLC (\"Distributor\")")],
    }
    f["agreement_date"] = {"status": "found", "value": {"year": 2014, "month": 2, "day": 10},
                           "evidence": [_ev("e1", "10th day of February, 2014")]}
    f["effective_date"] = {"status": "found", "value": {"year": 2014, "month": 2, "day": 10},
                           "evidence": [_ev("e1", "This Agreement is effective as of February 10, 2014.")]}
    f["expiration_date"] = {
        "status": "found",
        "value": {"kind": "date", "date": {"year": 2019, "month": 2, "day": 10},
                  "derivation": {"anchor": "effective_date", "offset": {"amount": 5, "unit": "year"}}},
        "evidence": [_ev("e1", "shall continue until five (5) years following the Effective Date")],
    }
    f["renewal_term"] = {
        "status": "found",
        "value": {"kind": "duration", "duration": {"amount": 1, "unit": "year"}, "successive": True},
        "evidence": [_ev("e1", "automatically renewed for successive one (1) year periods")],
    }
    f["notice_to_terminate_renewal"] = {
        "status": "found", "value": {"amount": 60, "unit": "day"},
        "evidence": [_ev("e1", "at least sixty (60) days prior to the end of the then-current term")],
    }
    f["governing_law"] = {
        "status": "found", "value": [{"country": "US", "subdivision": "Nevada", "evidence_ids": ["e1"]}],
        "evidence": [_ev("e1", "governed by and construed in accordance with the laws of the State of Nevada")],
    }
    f["warranty_duration"] = {
        "status": "found", "value": [{"amount": 12, "unit": "month", "evidence_ids": ["e1"]}],
        "evidence": [_ev("e1", "free from defects for twelve (12) months after delivery")],
    }
    f["exclusivity"] = {
        "status": "found", "value": True,
        "evidence": [_ev("e1", "Supplier shall not appoint any other distributor of the Products in the Territory.")],
    }

    initial_term = {"status": "found", "value": {"amount": 5, "unit": "year"},
                    "evidence": [_ev("e1", "five (5) years following the Effective Date")]}

    text_sha = hashlib.sha256(SYNTHETIC_TEXT.encode()).hexdigest()
    return {
        "schema_version": "1.1.0",
        "document": {
            "document_id": "synthetic-0001",
            "source_filename": "synthetic_distribution_agreement.txt",
            "source_sha256": text_sha,
            "text_sha256": text_sha,
            "text_source": "cuad_txt",
            "page_count": 1,
        },
        "run": {
            "pipeline_version": "0.1.0", "model": "hand-written-example",
            "prompt_version": "none", "context_config": "none",
            "created_at": dt.datetime(2026, 12, 10, tzinfo=dt.timezone.utc).isoformat(),
        },
        "fields": f,
        "extensions": {"initial_term": initial_term},
        "review": {"status": "accepted", "flags": []},
    }


def validated_synthetic() -> ContractExtraction:
    return ContractExtraction.model_validate(build_synthetic_extraction())
