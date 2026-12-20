"""Legal glossary (Step 6): definitions, other wordings, examples and disambiguation rules.

Aligned with CUAD categories (`cuad_key`). Entries with cuad_key=None are concepts CUAD does
not annotate (force majeure, indemnification, termination for cause, ...): they are used only
to tell the model what a clause is NOT, and they would need our own annotations to be scored.

Wording facts used here were measured on dev contracts that are not in the Step 6 eval sample
(docs/06_context_engineering.md §2), e.g. 44 % of CUAD "Cap on Liability" spans are exclusions
of damage types and only 7 % of "Termination for Convenience" spans use the word convenience.
Examples are short, generic sentences written for this glossary (not copied from CUAD).
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Entry:
    term: str
    cuad_key: str | None
    definition: str
    also_called: tuple[str, ...] = ()
    examples: tuple[str, ...] = ()
    not_this: tuple[str, ...] = ()
    triggers: tuple[str, ...] = ()          # regexes; selective context includes the entry if one matches

    def basic(self) -> str:
        return f"- {self.term}: {self.definition}"

    def detailed(self) -> str:
        lines = [f"### {self.term}" + (f" (field: {self.cuad_key})" if self.cuad_key else " (not a field; for disambiguation)"),
                 f"Definition: {self.definition}"]
        if self.also_called:
            lines.append("Also written as: " + "; ".join(f'"{a}"' for a in self.also_called))
        if self.examples:
            lines.append("Examples: " + " | ".join(f'"{e}"' for e in self.examples))
        if self.not_this:
            lines.append("Not this: " + " ".join(f"- {n}" for n in self.not_this))
        return "\n".join(lines)


GLOSSARY: tuple[Entry, ...] = (
    Entry("Document name", "document_name",
          "The title of the agreement as printed at its start.",
          ("Agreement title", "heading of the contract"),
          ("MASTER SUPPLY AGREEMENT", "Amendment No. 2 to License Agreement"),
          ("An exhibit or schedule title inside the contract.", "A defined term such as 'this Agreement'."),
          (r".",)),
    Entry("Parties", "parties",
          "The persons or companies that enter into the contract and are bound by it.",
          ("by and between", "entered into between", "the undersigned", "Licensor / Licensee", "Supplier / Customer"),
          ('This Agreement is made between Acme Inc., a Delaware corporation ("Acme"), and Beta LLC ("Beta").',),
          ("Affiliates, guarantors or third parties that are only mentioned.", "Collective names such as 'the Parties'."),
          (r".",)),
    Entry("Agreement date", "agreement_date",
          "The date the contract is dated or signed.",
          ("dated as of", "made and entered into on", "this ___ day of", "executed on"),
          ("This Agreement is dated as of May 8, 2014.", "made this 8th day of May, 2014"),
          ("The effective date when it is stated separately.", "Dates of other agreements referred to."),
          (r"dated (as of|this)|day of \w+|made (and entered into )?(on|as of)",)),
    Entry("Effective date", "effective_date",
          "The date from which the contract has legal effect. Often the same as the agreement date "
          "('effective as of the date first written above').",
          ("effective as of", "Effective Date", "commencement date", "shall commence on", "shall become effective"),
          ('effective as of January 1, 2020 (the "Effective Date")', "This Agreement shall become effective upon signature by both parties."),
          ("The start of a renewal period.", "The effective date of an amendment's predecessor agreement."),
          (r"effective (as of|date|on)|shall (commence|become effective)",)),
    Entry("Expiration date / initial term", "expiration_date",
          "When the first (initial) term of the contract ends: a date, a period counted from the "
          "effective or agreement date, or perpetual (no end, continues until terminated or until an event).",
          ("initial term", "term of this Agreement", "shall expire on", "shall continue until", "shall remain in force for"),
          ("The term of this Agreement shall be three (3) years from the Effective Date.", "This Agreement expires on December 31, 2023."),
          ("Termination rights (a party may end the contract early): that is termination, not expiration.",
           "The length of renewal periods: that is the renewal term."),
          (r"initial term|shall expire|expiration|perpetu|term of this agreement",)),
    Entry("Renewal term", "renewal_term",
          "The length of each extension after the initial term, including automatic renewals and "
          "renewals one party can trigger by notice.",
          ("automatically renew", "shall be extended", "successive periods", "evergreen", "renewal period"),
          ("thereafter it shall renew automatically for successive one-year periods",),
          ("The initial term itself.", "An option to negotiate a new agreement (no renewal unless it states a period)."),
          (r"renew|successive (periods|terms)|evergreen",)),
    Entry("Notice to terminate renewal", "notice_to_terminate_renewal",
          "How much advance notice a party must give to stop the next automatic renewal.",
          ("unless either party gives notice of non-renewal", "notice of its intention not to renew", "prior to the end of the then-current term"),
          ("unless either party gives written notice of non-renewal at least ninety (90) days before the end of the term",),
          ("Notice needed to terminate for convenience or for breach during the term.",),
          (r"non-?renewal|not to renew|renew",)),
    Entry("Governing law", "governing_law",
          "The law of the state or country that governs the interpretation of the contract.",
          ("governed by the laws of", "construed in accordance with the laws of", "choice of law"),
          ("This Agreement shall be governed by the laws of the State of New York, without regard to its conflict of laws rules.",),
          ("Courts, venue or jurisdiction for disputes (where to sue) unless the same sentence names the governing law.",
           "Arbitration rules (e.g. ICC, AAA)."),
          (r"governed by|governing law|construed in accordance",)),
    Entry("Warranty duration", "warranty_duration",
          "How long a product or service warranty lasts.",
          ("warranty period", "warrants ... for a period of", "free from defects for"),
          ("Supplier warrants that the Products will be free from defects for twelve (12) months after delivery.",),
          ("Representations about facts at signing (no period).", "The term of the contract."),
          (r"warrant(y|ies) period|warrants? .{0,80}(days|months|years)",)),
    Entry("Anti-assignment", "anti_assignment",
          "A party needs consent of, or must notify, the other party before it transfers the contract "
          "(or rights under it) to someone else. Quote the whole sentence including its exceptions "
          "(e.g. assignment to affiliates or in a merger).",
          ("may not assign", "shall not be assignable", "without the prior written consent", "change of control deemed an assignment"),
          ("Neither party may assign this Agreement without the prior written consent of the other party, except to an Affiliate.",),
          ("A general clause that the agreement binds successors and assigns (no consent or notice).",),
          (r"assign",)),
    Entry("License grant", "license_grant",
          "One party gives the other the right to use its intellectual property, product, brand, software or content.",
          ("hereby grants", "license to use", "right to use", "sublicense", "non-exclusive, royalty-free license"),
          ("Licensor hereby grants to Licensee a non-exclusive license to use the Software in the Territory.",),
          ("Ownership transfer of IP (assignment).", "A promise not to sue.", "Permission to use a party's name only in a press release."),
          (r"grants?\b.{0,80}licen[cs]e|licen[cs]e to",)),
    Entry("Cap on liability", "cap_on_liability",
          "Any limit on what a party can recover after a breach: a maximum amount, an exclusion of "
          "damage types (indirect, consequential, special, punitive, lost profits), or a time limit "
          "for bringing claims. In CUAD 44 % of these clauses are damage-type exclusions.",
          ("in no event shall ... be liable", "shall not exceed", "aggregate liability", "exclusive remedy",
           "consequential damages", "limitation of liability"),
          ("In no event shall either party be liable for any indirect, incidental or consequential damages.",
           "Supplier's total liability shall not exceed the fees paid in the twelve months before the claim."),
          ("Indemnification obligations (one party pays the other's losses).", "Insurance amounts."),
          (r"in no event|consequential|limitation of liability|shall not exceed|aggregate liability",)),
    Entry("Termination for convenience", "termination_for_convenience",
          "A party may end the contract without any reason, just by giving notice and waiting the notice period. "
          "Only 7 % of CUAD examples use the word 'convenience'; most say 'may terminate at any time upon N days notice'.",
          ("may terminate at any time", "for any reason or no reason", "without cause", "upon thirty (30) days written notice"),
          ("Either party may terminate this Agreement at any time upon sixty (60) days prior written notice.",),
          ("Termination for breach, insolvency or other cause.",
           "Non-renewal at the end of a term (that is notice to terminate renewal).",
           "A sentence that says the contract may NOT be terminated for convenience: that is not_found."),
          (r"terminat\w*.{0,60}(at any time|without cause|for any reason|convenience)|(at any time|for any reason).{0,60}terminat",)),
    Entry("Audit rights", "audit_rights",
          "A party may inspect or audit the other party's books, records, facilities or systems to check compliance "
          "(often royalties or payments).",
          ("audit", "inspect", "examine the books and records", "right of access", "independent accountant"),
          ("Licensor may, once per year, audit Licensee's books and records relating to royalties.",),
          ("A duty only to keep records, with no right for the other party to inspect them.",),
          (r"audit|inspect|books and records",)),
    Entry("Exclusivity", "exclusivity",
          "An exclusive dealing commitment: exclusive appointment or license, buying all requirements from one party, "
          "or a ban on selling, licensing or working with others, during or after the contract.",
          ("exclusive distributor", "sole and exclusive", "shall not appoint any other", "all of its requirements"),
          ("Company appoints Distributor as its exclusive distributor of the Products in the Territory.",),
          ("A non-exclusive license or appointment.", "Confidentiality obligations."),
          (r"exclusiv|sole and exclusive|all of its requirements",)),
    # ---------------------------------------------------------------- not annotated in CUAD
    Entry("Termination for cause", None,
          "Ending the contract because the other party breached it or became insolvent. Not termination for convenience.",
          ("material breach", "fails to cure", "insolvency", "bankruptcy"),
          triggers=(r"breach|insolven|bankrupt",)),
    Entry("Force majeure", None,
          "Events outside a party's control (war, natural disaster, epidemic) that excuse delay or non-performance. "
          "Not a cap on liability and not termination for convenience. CUAD has no category for it.",
          ("act of God", "beyond its reasonable control", "force majeure event"),
          triggers=(r"force majeure|act of god|beyond (its|their) reasonable control",)),
    Entry("Indemnification", None,
          "One party promises to cover the other party's losses from third-party claims. It shifts liability; "
          "it is not a cap on liability. CUAD has no category for it.",
          ("indemnify", "hold harmless", "defend"),
          triggers=(r"indemn|hold harmless",)),
    Entry("Confidentiality", None,
          "Duty to keep information secret. Not exclusivity and not a non-compete. CUAD has no category for it.",
          ("confidential information", "non-disclosure"),
          triggers=(r"confidential",)),
)

FIELD_ENTRIES = tuple(e for e in GLOSSARY if e.cuad_key)
EXTRA_ENTRIES = tuple(e for e in GLOSSARY if not e.cuad_key)
CONTEXT_CONFIGS = ("none", "basic", "detailed", "selective")


def context(config: str, text: str = "") -> str:
    """Domain context block added to the system instruction."""
    if config == "none":
        return ""
    if config == "basic":
        return "Legal glossary (short definitions):\n" + "\n".join(e.basic() for e in FIELD_ENTRIES)
    if config == "detailed":
        return "Legal glossary:\n\n" + "\n\n".join(e.detailed() for e in GLOSSARY)
    if config == "selective":
        hit = [e for e in GLOSSARY if any(re.search(p, text, re.I) for p in e.triggers)]
        return ("Legal glossary (entries for terms that appear in this contract):\n\n"
                + "\n\n".join(e.detailed() for e in hit)) if hit else ""
    raise ValueError(config)
