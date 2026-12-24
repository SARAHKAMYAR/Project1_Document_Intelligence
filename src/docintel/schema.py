"""Output contract of the Contract Intelligence pipeline (schema v1.1.0).

Design rules (see docs/01_task_definition.md for the reasoning):
* Every one of the 41 CUAD categories is always present in the output, with an
  explicit ``status`` -- absence is stated, never implied by a missing key.
* Values are typed and normalized; the raw wording lives in ``evidence``.
* Every non-empty answer must cite evidence: an exact quote plus character
  offsets into the canonical document text (and a page number when known).
* "No clause found" (``not_found``) and "the pipeline failed" (``not_processed``)
  are different states and must never be conflated.

This module enforces *structural* validity only. Whether the evidence really
occurs in the document and supports the value is checked separately
(factual verification, Step 8).
"""

from __future__ import annotations

import calendar
import datetime as dt
from enum import Enum
from typing import Generic, Literal, Optional, TypeVar

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator

from .categories import CATEGORIES, ValueType

SCHEMA_VERSION = "1.1.0"   # 1.1.0: flag code unreadable_pages (audit, 2026-12)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- evidence
class Evidence(_Strict):
    """A verbatim source span. ``text == document_text[char_start:char_end]``."""

    id: str = Field(pattern=r"^e[0-9]+$", description="Unique within the field, e.g. 'e1'.")
    text: str = Field(min_length=1)
    char_start: int = Field(ge=0)
    char_end: int = Field(gt=0)
    page: Optional[int] = Field(default=None, ge=1, description="1-based page; null if unknown.")

    @model_validator(mode="after")
    def _offsets(self) -> "Evidence":
        if self.char_end <= self.char_start:
            raise ValueError("char_end must be greater than char_start")
        if self.char_end - self.char_start != len(self.text):
            raise ValueError("len(text) must equal char_end - char_start")
        return self


# ------------------------------------------------------------------------ value types
class PartialDate(_Strict):
    """A calendar date in which redacted components are null (CUAD writes '1/[]/2020')."""

    year: Optional[int] = Field(default=None, ge=1900, le=2100)
    month: Optional[int] = Field(default=None, ge=1, le=12)
    day: Optional[int] = Field(default=None, ge=1, le=31)

    @model_validator(mode="after")
    def _valid(self) -> "PartialDate":
        if self.year is None and self.month is None and self.day is None:
            raise ValueError("at least one date component is required")
        if self.year is not None and self.month is not None and self.day is not None:
            if self.day > calendar.monthrange(self.year, self.month)[1]:
                raise ValueError(f"invalid day {self.day} for {self.year}-{self.month:02d}")
        return self

    @property
    def is_complete(self) -> bool:
        return None not in (self.year, self.month, self.day)

    def to_date(self) -> Optional[dt.date]:
        return dt.date(self.year, self.month, self.day) if self.is_complete else None  # type: ignore[arg-type]


class Unit(str, Enum):
    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    YEAR = "year"


class Duration(_Strict):
    amount: float = Field(gt=0)
    unit: Unit


class DurationItem(Duration):
    """A duration inside a list; points at the evidence that supports it."""

    evidence_ids: list[str] = Field(min_length=1)


class DateDerivation(_Strict):
    """Records how a date was computed, e.g. 'five years following the Effective Date'."""

    anchor: Literal["effective_date", "agreement_date"]
    offset: Duration


class Expiration(_Strict):
    kind: Literal["date", "perpetual"]
    date: Optional[PartialDate] = None
    derivation: Optional[DateDerivation] = None

    @model_validator(mode="after")
    def _kind(self) -> "Expiration":
        if self.kind == "date" and self.date is None:
            raise ValueError("kind='date' requires date")
        if self.kind == "perpetual" and (self.date is not None or self.derivation is not None):
            raise ValueError("kind='perpetual' must not carry date or derivation")
        return self


class Renewal(_Strict):
    kind: Literal["duration", "perpetual"]
    duration: Optional[Duration] = None
    successive: bool = Field(
        default=False, description="True for 'successive'/'additional' repeating renewal periods."
    )

    @model_validator(mode="after")
    def _kind(self) -> "Renewal":
        if (self.kind == "duration") != (self.duration is not None):
            raise ValueError("duration is required iff kind='duration'")
        return self


class Jurisdiction(_Strict):
    country: str = Field(pattern=r"^[A-Z]{2}$", description="ISO 3166-1 alpha-2, e.g. 'US'.")
    subdivision: Optional[str] = Field(
        default=None, min_length=2, description="State/province full name, e.g. 'Nevada'."
    )


class JurisdictionItem(Jurisdiction):
    """A governing law inside a list. Contracts can name several (e.g. one law for IP,
    another for the rest): 13 of 510 CUAD answers list more than one."""

    evidence_ids: list[str] = Field(min_length=1)


class Party(_Strict):
    name: str = Field(min_length=1, description="Legal name as written, e.g. 'Acme Corp.'")
    defined_term: Optional[str] = Field(
        default=None, description="Short name the contract assigns, e.g. 'Acme'."
    )
    evidence_ids: list[str] = Field(min_length=1)


VALUE_PY_TYPES: dict[ValueType, object] = {
    ValueType.BOOLEAN: bool,
    ValueType.TEXT: str,
    ValueType.PARTY_LIST: list[Party],
    ValueType.DATE: PartialDate,
    ValueType.EXPIRATION: Expiration,
    ValueType.RENEWAL: Renewal,
    ValueType.DURATION: Duration,
    ValueType.DURATION_LIST: list[DurationItem],
    ValueType.JURISDICTION_LIST: list[JurisdictionItem],
}
LIST_TYPES = {ValueType.PARTY_LIST, ValueType.DURATION_LIST, ValueType.JURISDICTION_LIST}

# ------------------------------------------------------------------------ field result
T = TypeVar("T")


class Status(str, Enum):
    FOUND = "found"                  # responsive text located; value determined
    NOT_FOUND = "not_found"          # document searched; no responsive text
    AMBIGUOUS = "ambiguous"          # responsive text exists but value can't be pinned down
    CONFLICTING = "conflicting"      # >=2 incompatible values, each with evidence
    NOT_PROCESSED = "not_processed"  # pipeline error/timeout; says nothing about the contract


class Candidate(_Strict, Generic[T]):
    value: T
    evidence: list[Evidence] = Field(min_length=1)


class FieldResult(_Strict, Generic[T]):
    status: Status
    value: Optional[T] = None
    evidence: list[Evidence] = Field(default_factory=list)
    candidates: list[Candidate[T]] = Field(default_factory=list)
    note: Optional[str] = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _status_rules(self) -> "FieldResult[T]":
        s, v, ev, cand = self.status, self.value, self.evidence, self.candidates
        is_bool = isinstance(v, bool) or self._value_type() is bool

        if s is Status.FOUND:
            if not ev:
                raise ValueError("status 'found' requires at least one evidence span")
            if v is None or v == [] or v is False:
                raise ValueError("status 'found' requires a non-empty value (true for Yes/No)")
            if cand:
                raise ValueError("candidates are only allowed with status 'conflicting'")
        elif s is Status.NOT_FOUND:
            if ev or cand:
                raise ValueError("status 'not_found' must have no evidence and no candidates")
            if is_bool and v is not False:
                raise ValueError("Yes/No field with status 'not_found' must have value false")
            if not is_bool and v is not None:
                raise ValueError("status 'not_found' requires value null")
        elif s is Status.AMBIGUOUS:
            if not ev or v is not None or cand or not self.note:
                raise ValueError("'ambiguous' requires evidence, a note, value null, no candidates")
        elif s is Status.CONFLICTING:
            if is_bool:
                raise ValueError("Yes/No fields cannot be 'conflicting'")
            if getattr(self._value_type(), "__origin__", None) is list:
                raise ValueError("list fields hold several values; they cannot be 'conflicting'")
            if v is not None or ev or len(cand) < 2:
                raise ValueError("'conflicting' requires value null, no top-level evidence, >=2 candidates")
            dumped = [c.model_dump_json(include={"value"}) for c in cand]
            if len(set(dumped)) != len(dumped):
                raise ValueError("conflicting candidates must have distinct values")
        elif s is Status.NOT_PROCESSED:
            if v is not None or ev or cand:
                raise ValueError("'not_processed' requires value null, no evidence, no candidates")

        ids = [e.id for e in ev]
        if len(ids) != len(set(ids)):
            raise ValueError("evidence ids must be unique within a field")
        if isinstance(v, list):  # list items must reference this field's evidence
            for item in v:
                missing = set(item.evidence_ids) - set(ids)
                if missing:
                    raise ValueError(f"value item references unknown evidence ids {sorted(missing)}")
        return self

    @classmethod
    def _value_type(cls) -> object:
        meta = getattr(cls, "__pydantic_generic_metadata__", None) or {}
        args = meta.get("args") or ()
        return args[0] if args else None


# ------------------------------------------------------------------ document envelope
class DocumentInfo(_Strict):
    document_id: str = Field(min_length=1)
    source_filename: str = Field(min_length=1)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    text_sha256: str = Field(
        pattern=r"^[0-9a-f]{64}$",
        description="Hash of the canonical text that all evidence offsets refer to.",
    )
    text_source: Literal["native_pdf", "ocr", "multimodal", "cuad_txt"]
    page_count: Optional[int] = Field(default=None, ge=1)


class RunInfo(_Strict):
    pipeline_version: str
    model: str
    prompt_version: str
    context_config: str
    created_at: dt.datetime


class FlagCode(str, Enum):
    EXPIRATION_BEFORE_EFFECTIVE = "expiration_before_effective"
    DERIVATION_MISMATCH = "derivation_mismatch"
    RENEWAL_NOTICE_WITHOUT_RENEWAL = "renewal_notice_without_renewal"
    LICENSE_SUBTYPE_WITHOUT_GRANT = "license_subtype_without_grant"
    EXCEPTION_WITHOUT_RESTRICTION = "exception_without_restriction"
    FEWER_THAN_TWO_PARTIES = "fewer_than_two_parties"
    AMBIGUOUS_VALUE = "ambiguous_value"
    CONFLICTING_VALUES = "conflicting_values"
    NOT_PROCESSED = "not_processed"
    UNSUPPORTED_EVIDENCE = "unsupported_evidence"  # set by factual verification (Step 8)
    POSSIBLE_PROMPT_INJECTION = "possible_prompt_injection"  # text addressed to an AI inside the document (Step 10)
    UNREADABLE_PAGES = "unreadable_pages"  # some pages gave no text: the document was not fully read (audit)


class Flag(_Strict):
    field: str
    code: FlagCode
    message: str


class Review(_Strict):
    status: Literal["accepted", "needs_review"]
    flags: list[Flag] = Field(default_factory=list)


def _build_fields_model() -> type[BaseModel]:
    defs = {
        c.key: (
            FieldResult[VALUE_PY_TYPES[c.value_type]],  # type: ignore[index]
            Field(..., title=c.cuad_name, description=c.description),
        )
        for c in CATEGORIES
    }
    return create_model("Fields", __config__=ConfigDict(extra="forbid"), **defs)  # type: ignore[call-overload]


Fields = _build_fields_model()


class Extensions(_Strict):
    """Fields not annotated by CUAD (excluded from CUAD-based metrics)."""

    initial_term: Optional[FieldResult[Duration]] = None


class ContractExtraction(_Strict):
    schema_version: Literal["1.1.0"] = SCHEMA_VERSION
    document: DocumentInfo
    run: RunInfo
    fields: Fields  # type: ignore[valid-type]
    extensions: Extensions = Field(default_factory=Extensions)
    review: Review


# --------------------------------------------------------------- cross-field checks
def _add_months(d: dt.date, months: int) -> dt.date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return dt.date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def apply_offset(anchor: dt.date, offset: Duration) -> Optional[dt.date]:
    """Deterministic date arithmetic. Returns None for non-integer month/year amounts."""
    if offset.unit is Unit.DAY:
        return anchor + dt.timedelta(days=offset.amount)
    if offset.unit is Unit.WEEK:
        return anchor + dt.timedelta(weeks=offset.amount)
    if not float(offset.amount).is_integer():
        return None
    n = int(offset.amount)
    return _add_months(anchor, n if offset.unit is Unit.MONTH else 12 * n)


def cross_field_flags(x: ContractExtraction) -> list[Flag]:
    """Consistency checks between fields. They produce review flags, not hard errors,
    because real contracts can legitimately be unusual (e.g. back-dated effective dates)."""
    f = x.fields
    flags: list[Flag] = []
    found = lambda k: getattr(f, k).status is Status.FOUND  # noqa: E731

    for key in (c.key for c in CATEGORIES):
        st = getattr(f, key).status
        if st is Status.AMBIGUOUS:
            flags.append(Flag(field=key, code=FlagCode.AMBIGUOUS_VALUE, message="value could not be determined"))
        elif st is Status.CONFLICTING:
            flags.append(Flag(field=key, code=FlagCode.CONFLICTING_VALUES, message="multiple incompatible values"))
        elif st is Status.NOT_PROCESSED:
            flags.append(Flag(field=key, code=FlagCode.NOT_PROCESSED, message="field was not processed"))

    if found("expiration_date") and f.expiration_date.value.kind == "date":
        exp = f.expiration_date.value
        exp_d = exp.date.to_date()
        eff_d = f.effective_date.value.to_date() if found("effective_date") else None
        if exp_d and eff_d and exp_d < eff_d:
            flags.append(Flag(field="expiration_date", code=FlagCode.EXPIRATION_BEFORE_EFFECTIVE,
                              message=f"{exp_d} is before effective date {eff_d}"))
        if exp.derivation and exp_d:
            anchor_field = getattr(f, exp.derivation.anchor)
            anchor = anchor_field.value.to_date() if anchor_field.status is Status.FOUND else None
            expected = apply_offset(anchor, exp.derivation.offset) if anchor else None
            if expected and expected != exp_d:
                flags.append(Flag(field="expiration_date", code=FlagCode.DERIVATION_MISMATCH,
                                  message=f"derivation gives {expected}, value is {exp_d}"))

    if found("notice_to_terminate_renewal") and not found("renewal_term"):
        flags.append(Flag(field="notice_to_terminate_renewal", code=FlagCode.RENEWAL_NOTICE_WITHOUT_RENEWAL,
                          message="renewal notice found but no renewal term"))

    for k in ("non_transferable_license", "affiliate_ip_license_licensor",
              "affiliate_ip_license_licensee", "irrevocable_or_perpetual_license"):
        if found(k) and not found("license_grant"):
            flags.append(Flag(field=k, code=FlagCode.LICENSE_SUBTYPE_WITHOUT_GRANT,
                              message="license attribute found but no license grant"))

    if found("competitive_restriction_exception") and not any(
        found(k) for k in ("non_compete", "exclusivity", "no_solicit_of_customers")
    ):
        flags.append(Flag(field="competitive_restriction_exception", code=FlagCode.EXCEPTION_WITHOUT_RESTRICTION,
                          message="exception found but no competitive restriction"))

    if found("parties") and len(f.parties.value) < 2:
        flags.append(Flag(field="parties", code=FlagCode.FEWER_THAN_TWO_PARTIES,
                          message="CUAD defines parties as two or more signatories"))
    return flags
