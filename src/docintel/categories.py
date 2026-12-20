"""Registry of extraction fields, aligned 1:1 with the 41 CUAD v1 categories.

This module is the single source of truth for *what* the system extracts.
Prompts, the JSON Schema, evaluation and the glossary are all derived from it,
so adding/renaming a field happens in exactly one place.

Source: CUAD_v1_README.txt ("CATEGORY LIST"). Category names are copied verbatim
because evaluation joins predictions to CUAD annotations by category name.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ExtractionMode(str, Enum):
    # Locate responsive clause text only; the value is presence (true/false).
    CLAUSE = "clause"
    # Locate responsive text AND produce a normalized value from it.
    CLAUSE_AND_VALUE = "clause_and_value"


class ValueType(str, Enum):
    BOOLEAN = "boolean"            # CUAD "Yes/No"
    TEXT = "text"                  # free string (Document Name)
    PARTY_LIST = "party_list"      # list of parties
    DATE = "date"                  # partial date (redaction-aware)
    EXPIRATION = "expiration"      # date | perpetual
    RENEWAL = "renewal"            # duration (+successive) | perpetual
    DURATION = "duration"          # number + unit
    DURATION_LIST = "duration_list"
    JURISDICTION_LIST = "jurisdiction_list"  # one or more (country + optional subdivision)


class EvalLevel(str, Enum):
    """How a field is scored against CUAD gold labels (fixed before any experiment)."""

    PRESENCE = "presence"          # document-level: is there responsive text?
    SPAN = "span"                  # clause-level: do evidence spans match gold spans?
    VALUE = "value"                # normalized value vs. CUAD "Answer" column


@dataclass(frozen=True)
class Category:
    key: str                 # JSON field key (snake_case, stable)
    cuad_name: str           # verbatim CUAD category name
    description: str         # CUAD description (question form)
    cuad_answer_format: str  # verbatim CUAD answer format
    group: int | None        # CUAD dependency group (None = independent)
    mode: ExtractionMode
    value_type: ValueType

    @property
    def has_cuad_value_gold(self) -> bool:
        """Whether master_clauses.csv holds a normalized answer we can score values against.
        Measured in the dataset check: 'Warranty Duration-Answer' contains only Yes/No."""
        return self.mode is ExtractionMode.CLAUSE_AND_VALUE and self.key not in _NO_VALUE_GOLD

    @property
    def eval_levels(self) -> tuple[EvalLevel, ...]:
        if not self.has_cuad_value_gold:
            return (EvalLevel.PRESENCE, EvalLevel.SPAN)
        return (EvalLevel.PRESENCE, EvalLevel.SPAN, EvalLevel.VALUE)


# Value categories whose CUAD answer column is NOT a normalized value (see docs/02_data_preparation.md).
_NO_VALUE_GOLD = frozenset({"warranty_duration"})


_C = Category
_CL, _CV = ExtractionMode.CLAUSE, ExtractionMode.CLAUSE_AND_VALUE
_B = ValueType.BOOLEAN

CATEGORIES: tuple[Category, ...] = (
    # ---- Normalized-value categories -------------------------------------------------
    _C("document_name", "Document Name", "The name of the contract",
       "Contract Name", None, _CV, ValueType.TEXT),
    _C("parties", "Parties", "The two or more parties who signed the contract",
       "Entity or individual names", None, _CV, ValueType.PARTY_LIST),
    _C("agreement_date", "Agreement Date", "The date of the contract",
       "Date (mm/dd/yyyy)", 1, _CV, ValueType.DATE),
    _C("effective_date", "Effective Date", "The date when the contract is effective",
       "Date (mm/dd/yyyy)", 1, _CV, ValueType.DATE),
    _C("expiration_date", "Expiration Date",
       "On what date will the contract's initial term expire?",
       "Date (mm/dd/yyyy) / Perpetual", 1, _CV, ValueType.EXPIRATION),
    _C("renewal_term", "Renewal Term",
       "What is the renewal term after the initial term expires? This includes automatic "
       "extensions and unilateral extensions with prior notice.",
       "[Successive] number of years/months / Perpetual", 1, _CV, ValueType.RENEWAL),
    _C("notice_to_terminate_renewal", "Notice to Terminate Renewal",
       "What is the notice period required to terminate renewal?",
       "Number of days/months/year(s)", 1, _CV, ValueType.DURATION),
    _C("governing_law", "Governing Law",
       "Which state/country's law governs the interpretation of the contract?",
       "Name of a US State / non-US Province, Country", None, _CV, ValueType.JURISDICTION_LIST),
    _C("warranty_duration", "Warranty Duration",
       "What is the duration of any warranty against defects or errors in technology, "
       "products, or services provided under the contract?",
       "Number of months or years", None, _CV, ValueType.DURATION_LIST),
    # ---- Yes/No (clause-presence) categories -----------------------------------------
    _C("most_favored_nation", "Most Favored Nation",
       "Is there a clause that if a third party gets better terms on the licensing or sale of "
       "technology/goods/services described in the contract, the buyer of such "
       "technology/goods/services under the contract shall be entitled to those better terms?",
       "Yes/No", None, _CL, _B),
    _C("non_compete", "Non-Compete",
       "Is there a restriction on the ability of a party to compete with the counterparty or "
       "operate in a certain geography or business or technology sector?",
       "Yes/No", 2, _CL, _B),
    _C("exclusivity", "Exclusivity",
       "Is there an exclusive dealing commitment with the counterparty? This includes a "
       "commitment to procure all \"requirements\" from one party of certain technology, goods, "
       "or services or a prohibition on licensing or selling technology, goods or services to "
       "third parties, or a prohibition on collaborating or working with other parties), "
       "whether during the contract or after the contract ends (or both).",
       "Yes/No", 2, _CL, _B),
    _C("no_solicit_of_customers", "No-Solicit of Customers",
       "Is a party restricted from contracting or soliciting customers or partners of the "
       "counterparty, whether during the contract or after the contract ends (or both)?",
       "Yes/No", 2, _CL, _B),
    _C("competitive_restriction_exception", "Competitive Restriction Exception",
       "This category includes the exceptions or carveouts to Non-Compete, Exclusivity and "
       "No-Solicit of Customers above.",
       "Yes/No", 2, _CL, _B),
    _C("no_solicit_of_employees", "No-Solicit of Employees",
       "Is there a restriction on a party's soliciting or hiring employees and/or contractors "
       "from the counterparty, whether during the contract or after the contract ends (or both)?",
       "Yes/No", None, _CL, _B),
    _C("non_disparagement", "Non-Disparagement",
       "Is there a requirement on a party not to disparage the counterparty?",
       "Yes/No", None, _CL, _B),
    _C("termination_for_convenience", "Termination for Convenience",
       "Can a party terminate this contract without cause (solely by giving a notice and "
       "allowing a waiting period to expire)?",
       "Yes/No", None, _CL, _B),
    _C("rofr_rofo_rofn", "Right of First Refusal, Offer or Negotiation (ROFR/ROFO/ROFN)",
       "Is there a clause granting one party a right of first refusal, right of first offer or "
       "right of first negotiation to purchase, license, market, or distribute equity interest, "
       "technology, assets, products or services?",
       "Yes/No", None, _CL, _B),
    _C("change_of_control", "Change of Control",
       "Does one party have the right to terminate or is consent or notice required of the "
       "counterparty if such party undergoes a change of control, such as a merger, stock sale, "
       "transfer of all or substantially all of its assets or business, or assignment by "
       "operation of law?",
       "Yes/No", 3, _CL, _B),
    _C("anti_assignment", "Anti-Assignment",
       "Is consent or notice required of a party if the contract is assigned to a third party?",
       "Yes/No", 3, _CL, _B),
    _C("revenue_profit_sharing", "Revenue/Profit Sharing",
       "Is one party required to share revenue or profit with the counterparty for any "
       "technology, goods, or services?",
       "Yes/No", None, _CL, _B),
    _C("price_restriction", "Price Restriction",
       "Is there a restriction on the ability of a party to raise or reduce prices of "
       "technology, goods, or services provided?",
       "Yes/No", None, _CL, _B),
    _C("minimum_commitment", "Minimum Commitment",
       "Is there a minimum order size or minimum amount or units per-time period that one party "
       "must buy from the counterparty under the contract?",
       "Yes/No", None, _CL, _B),
    _C("volume_restriction", "Volume Restriction",
       "Is there a fee increase or consent requirement, etc. if one party's use of the "
       "product/services exceeds certain threshold?",
       "Yes/No", None, _CL, _B),
    _C("ip_ownership_assignment", "IP Ownership Assignment",
       "Does intellectual property created by one party become the property of the "
       "counterparty, either per the terms of the contract or upon the occurrence of certain "
       "events?",
       "Yes/No", None, _CL, _B),
    _C("joint_ip_ownership", "Joint IP Ownership",
       "Is there any clause providing for joint or shared ownership of intellectual property "
       "between the parties to the contract?",
       "Yes/No", None, _CL, _B),
    _C("license_grant", "License Grant",
       "Does the contract contain a license granted by one party to its counterparty?",
       "Yes/No", 4, _CL, _B),
    _C("non_transferable_license", "Non-Transferable License",
       "Does the contract limit the ability of a party to transfer the license being granted "
       "to a third party?",
       "Yes/No", 4, _CL, _B),
    _C("affiliate_ip_license_licensor", "Affiliate IP License-Licensor",
       "Does the contract contain a license grant by affiliates of the licensor or that "
       "includes intellectual property of affiliates of the licensor?",
       "Yes/No", 4, _CL, _B),
    _C("affiliate_ip_license_licensee", "Affiliate IP License-Licensee",
       "Does the contract contain a license grant to a licensee (incl. sublicensor) and the "
       "affiliates of such licensee/sublicensor?",
       "Yes/No", 4, _CL, _B),
    _C("unlimited_license", "Unlimited/All-You-Can-Eat License",
       "Is there a clause granting one party an \"enterprise,\" \"all you can eat\" or unlimited "
       "usage license?",
       "Yes/No", None, _CL, _B),
    _C("irrevocable_or_perpetual_license", "Irrevocable or Perpetual License",
       "Does the contract contain a license grant that is irrevocable or perpetual?",
       "Yes/No", 4, _CL, _B),
    _C("source_code_escrow", "Source Code Escrow",
       "Is one party required to deposit its source code into escrow with a third party, which "
       "can be released to the counterparty upon the occurrence of certain events (bankruptcy, "
       "insolvency, etc.)?",
       "Yes/No", None, _CL, _B),
    _C("post_termination_services", "Post-Termination Services",
       "Is a party subject to obligations after the termination or expiration of a contract, "
       "including any post-termination transition, payment, transfer of IP, wind-down, "
       "last-buy, or similar commitments?",
       "Yes/No", None, _CL, _B),
    _C("audit_rights", "Audit Rights",
       "Does a party have the right to audit the books, records, or physical locations of the "
       "counterparty to ensure compliance with the contract?",
       "Yes/No", None, _CL, _B),
    _C("uncapped_liability", "Uncapped Liability",
       "Is a party's liability uncapped upon the breach of its obligation in the contract? This "
       "also includes uncap liability for a particular type of breach such as IP infringement "
       "or breach of confidentiality obligation.",
       "Yes/No", 5, _CL, _B),
    _C("cap_on_liability", "Cap on Liability",
       "Does the contract include a cap on liability upon the breach of a party's obligation? "
       "This includes time limitation for the counterparty to bring claims or maximum amount "
       "for recovery.",
       "Yes/No", 5, _CL, _B),
    _C("liquidated_damages", "Liquidated Damages",
       "Does the contract contain a clause that would award either party liquidated damages for "
       "breach or a fee upon the termination of a contract (termination fee)?",
       "Yes/No", None, _CL, _B),
    _C("insurance", "Insurance",
       "Is there a requirement for insurance that must be maintained by one party for the "
       "benefit of the counterparty?",
       "Yes/No", None, _CL, _B),
    _C("covenant_not_to_sue", "Covenant Not to Sue",
       "Is a party restricted from contesting the validity of the counterparty's ownership of "
       "intellectual property or otherwise bringing a claim against the counterparty for "
       "matters unrelated to the contract?",
       "Yes/No", None, _CL, _B),
    _C("third_party_beneficiary", "Third Party Beneficiary",
       "Is there a non-contracting party who is a beneficiary to some or all of the clauses in "
       "the contract and therefore can enforce its rights against a contracting party?",
       "Yes/No", None, _CL, _B),
)

BY_KEY: dict[str, Category] = {c.key: c for c in CATEGORIES}
BY_CUAD_NAME: dict[str, Category] = {c.cuad_name: c for c in CATEGORIES}

# Fields NOT annotated in CUAD. They are part of the design but are excluded from
# CUAD-based metrics; scoring them requires our own verified reference annotations.
EXTENSION_FIELDS: dict[str, str] = {
    "initial_term": (
        "Length of the initial contract term as a duration (e.g. '12 months'). CUAD annotates "
        "only the resolved Expiration Date, not the duration expression."
    ),
}

# Category names as spelled inside the dataset files (CUAD_v1.json question ids and
# master_clauses.csv headers). They differ from the README names in casing/wording.
DATASET_NAMES: dict[str, str] = {
    "document_name": "Document Name",
    "parties": "Parties",
    "agreement_date": "Agreement Date",
    "effective_date": "Effective Date",
    "expiration_date": "Expiration Date",
    "renewal_term": "Renewal Term",
    "notice_to_terminate_renewal": "Notice Period To Terminate Renewal",
    "governing_law": "Governing Law",
    "warranty_duration": "Warranty Duration",
    "most_favored_nation": "Most Favored Nation",
    "non_compete": "Non-Compete",
    "exclusivity": "Exclusivity",
    "no_solicit_of_customers": "No-Solicit Of Customers",
    "competitive_restriction_exception": "Competitive Restriction Exception",
    "no_solicit_of_employees": "No-Solicit Of Employees",
    "non_disparagement": "Non-Disparagement",
    "termination_for_convenience": "Termination For Convenience",
    "rofr_rofo_rofn": "Rofr/Rofo/Rofn",
    "change_of_control": "Change Of Control",
    "anti_assignment": "Anti-Assignment",
    "revenue_profit_sharing": "Revenue/Profit Sharing",
    "price_restriction": "Price Restrictions",
    "minimum_commitment": "Minimum Commitment",
    "volume_restriction": "Volume Restriction",
    "ip_ownership_assignment": "Ip Ownership Assignment",
    "joint_ip_ownership": "Joint Ip Ownership",
    "license_grant": "License Grant",
    "non_transferable_license": "Non-Transferable License",
    "affiliate_ip_license_licensor": "Affiliate License-Licensor",
    "affiliate_ip_license_licensee": "Affiliate License-Licensee",
    "unlimited_license": "Unlimited/All-You-Can-Eat-License",
    "irrevocable_or_perpetual_license": "Irrevocable Or Perpetual License",
    "source_code_escrow": "Source Code Escrow",
    "post_termination_services": "Post-Termination Services",
    "audit_rights": "Audit Rights",
    "uncapped_liability": "Uncapped Liability",
    "cap_on_liability": "Cap On Liability",
    "liquidated_damages": "Liquidated Damages",
    "insurance": "Insurance",
    "covenant_not_to_sue": "Covenant Not To Sue",
    "third_party_beneficiary": "Third Party Beneficiary",
}
KEY_BY_DATASET_NAME: dict[str, str] = {v: k for k, v in DATASET_NAMES.items()}
