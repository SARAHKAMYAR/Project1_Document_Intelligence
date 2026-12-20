"""Step 4 preprocessing: conservative cleaning with an offset map, and page mapping.

Rules (each one measured in docs/04_preprocessing_chunking.md):
  * remove EDGAR footer lines  "Source: <COMPANY>, <FORM>, <date>"
  * remove a bare page-number line only when it sits next to such a footer
  * collapse runs of spaces/tabs to one space and 3+ newlines to 2
  * keep everything else: redaction markers [***], confidential-treatment legends,
    headings, numbering, defined terms.

Every cleaned character maps back to an original offset, so evidence found in the
cleaned text can be reported in CUAD (original) coordinates.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field

SOURCE_LINE = re.compile(r"^[ \t]*Source:[^\n]*,[^\n]*\d{1,2}/\d{1,2}/\d{2,4}[ \t]*$", re.M)
PAGE_NUM_LINE = re.compile(r"^[ \t]*(?:-[ \t]*)?(?:Page[ \t]+)?\d{1,3}(?:[ \t]+of[ \t]+\d{1,3})?(?:[ \t]*-)?[ \t]*$", re.M | re.I)
SPACES = re.compile(r"[ \t\xa0]{2,}")
NEWLINES = re.compile(r"\n[ \t]*\n(?:[ \t]*\n)+")


@dataclass
class Cleaned:
    text: str
    removed_chars: int
    rules: dict[str, int]
    _clean_starts: list[int] = field(repr=False, default_factory=list)
    _orig_starts: list[int] = field(repr=False, default_factory=list)

    def to_original(self, i: int) -> int:
        """Map an offset in the cleaned text to the original text."""
        k = bisect.bisect_right(self._clean_starts, i) - 1
        return self._orig_starts[k] + (i - self._clean_starts[k])

    def to_clean(self, j: int) -> int:
        """Map an original offset to the cleaned text (removed text maps to the next kept char)."""
        k = bisect.bisect_right(self._orig_starts, j) - 1
        if k < 0:
            return 0
        seg_len = (self._clean_starts[k + 1] - self._clean_starts[k]) if k + 1 < len(self._clean_starts) \
            else len(self.text) - self._clean_starts[k]
        return self._clean_starts[k] + min(j - self._orig_starts[k], seg_len)


def _removals(text: str) -> tuple[list[tuple[int, int, str]], dict[str, int]]:
    """Return (start, end, replacement) edits, non-overlapping, sorted."""
    edits: list[tuple[int, int, str]] = []
    rules = {"source_footer": 0, "page_number": 0, "spaces": 0, "blank_lines": 0}
    footers = [(m.start(), m.end()) for m in SOURCE_LINE.finditer(text)]
    for s, e in footers:
        edits.append((s, min(e + 1, len(text)), ""))
        rules["source_footer"] += 1
    if footers:
        for m in PAGE_NUM_LINE.finditer(text):
            if not m.group().strip():
                continue
            near = any(abs(m.start() - fe) <= 40 or abs(fs - m.end()) <= 40 for fs, fe in footers)
            if near:
                edits.append((m.start(), min(m.end() + 1, len(text)), ""))
                rules["page_number"] += 1
    edits.sort()
    merged: list[tuple[int, int, str]] = []
    for s, e, r in edits:                      # drop overlaps
        if merged and s < merged[-1][1]:
            continue
        merged.append((s, e, r))
    return merged, rules


def clean(text: str) -> Cleaned:
    edits, rules = _removals(text)
    # whitespace edits on the parts that remain
    keep: list[tuple[int, int]] = []
    pos = 0
    for s, e, _ in edits:
        if pos < s:
            keep.append((pos, s))
        pos = max(pos, e)
    if pos < len(text):
        keep.append((pos, len(text)))

    out: list[str] = []
    clean_starts: list[int] = []
    orig_starts: list[int] = []
    n = 0
    for ks, ke in keep:
        seg = text[ks:ke]
        last = 0
        for m in re.finditer(f"{SPACES.pattern}|{NEWLINES.pattern}", seg):
            if last < m.start():
                clean_starts.append(n); orig_starts.append(ks + last)
                out.append(seg[last:m.start()]); n += m.start() - last
            rep = "\n\n" if "\n" in m.group() else " "
            rules["blank_lines" if rep == "\n\n" else "spaces"] += 1
            clean_starts.append(n); orig_starts.append(ks + m.start())
            out.append(rep); n += len(rep)
            last = m.end()
        if last < len(seg):
            clean_starts.append(n); orig_starts.append(ks + last)
            out.append(seg[last:]); n += len(seg) - last
    cleaned = "".join(out)
    return Cleaned(cleaned, len(text) - len(cleaned), rules, clean_starts or [0], orig_starts or [0])


# ----------------------------------------------------------------------------- pages
def _squash(s: str) -> tuple[str, list[int]]:
    """Lowercase alphanumerics only, with index back to s."""
    chars, idx = [], []
    for i, ch in enumerate(s):
        if ch.isalnum():
            chars.append(ch.lower()); idx.append(i)
    return "".join(chars), idx


def page_starts(doc_text: str, pdf_pages: list[str], anchor: int = 40) -> list[int | None]:
    """Offset in doc_text where each PDF page starts (None if not found).

    Works on alphanumeric-only lowercase text, so quote styles, whitespace and
    line breaks do not matter. Search moves forward only (reading order).
    """
    sq, idx = _squash(doc_text)
    out: list[int | None] = []
    pos = 0
    for p in pdf_pages:
        ps, _ = _squash(p)
        found = None
        for off in (0, 20, 60, 120):          # skip a page header if the start does not match
            a = ps[off:off + anchor]
            if len(a) < 12:
                continue
            k = sq.find(a, pos)
            if k != -1:
                found = k
                # step back over the skipped header characters when they also match
                back = sq.rfind(ps[:off + anchor], max(0, pos), k + anchor) if off else k
                found = back if back != -1 else k
                break
        if found is None:
            out.append(None)
            continue
        out.append(idx[found])
        pos = found + 1
    return out


def page_of(starts: list[int | None], offset: int) -> int:
    """1-based page number for an offset, using the known page starts."""
    known = [(s, i) for i, s in enumerate(starts) if s is not None]
    page = 1
    for s, i in known:
        if s <= offset:
            page = i + 1
        else:
            break
    return page
