"""Step 4 chunking strategies. All chunks are (start, end) character ranges of one text.

  full       the whole document as one chunk
  fixed      windows of N tokens, cut at the nearest whitespace, with overlap
  paragraph  blank-line paragraphs packed up to N tokens
  section    heading-based sections (ARTICLE / Section / 1.2 Title / ALL-CAPS line)
             packed up to N tokens; a section longer than N falls back to paragraphs

overlap: the next chunk starts this many tokens before the previous one ended
(for paragraph/section: only whole units are repeated, so an overlap smaller than one
paragraph/section repeats nothing).
Token sizes use CHARS_PER_TOKEN, measured with Gemini count_tokens (docs/04 §2).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

CHARS_PER_TOKEN = 4.8

HEADING = re.compile(
    r"^[ \t]*(?:"
    r"(?:ARTICLE|Article|SECTION|Section)[ \t]+(?:\d+|[IVXLC]+)\b"         # ARTICLE 5 / Section 12
    r"|\d{1,2}(?:\.\d{1,2}){0,3}\.?[ \t]+[A-Z][^\n]{0,80}"                 # 1.2 Term.  / 7. Termination
    r"|[A-Z][A-Z0-9 ,&'\-/]{3,60}[ \t]*$"                                  # ALL CAPS LINE
    r")", re.M)
PARA_BREAK = re.compile(r"\n[ \t]*\n")


@dataclass(frozen=True)
class Chunk:
    start: int
    end: int


def _tok(n_chars: int) -> int:
    return int(n_chars / CHARS_PER_TOKEN)


def _units(text: str, boundaries: list[int]) -> list[tuple[int, int]]:
    b = sorted({0, *boundaries, len(text)})
    return [(s, e) for s, e in zip(b, b[1:]) if e > s]


def paragraph_units(text: str) -> list[tuple[int, int]]:
    return _units(text, [m.end() for m in PARA_BREAK.finditer(text)])


def section_units(text: str) -> list[tuple[int, int]]:
    return _units(text, [m.start() for m in HEADING.finditer(text)])


def fixed(text: str, size: int, overlap: int = 0) -> list[Chunk]:
    n, step = int(size * CHARS_PER_TOKEN), int((size - overlap) * CHARS_PER_TOKEN)
    out, s = [], 0
    while s < len(text):
        e = min(len(text), s + n)
        if e < len(text):                        # cut at whitespace, not inside a word
            ws = text.rfind(" ", s + n // 2, e)
            nl = text.rfind("\n", s + n // 2, e)
            e = max(ws, nl) + 1 if max(ws, nl) != -1 else e
        out.append(Chunk(s, e))
        if e >= len(text):
            break
        s = max(s + 1, e - (n - step))
        if s < len(text) and text[s - 1] not in " \n":   # start on a word boundary too
            k = text.find(" ", s)
            s = k + 1 if k != -1 and k < e else s
    return out


def _pack(text: str, units: list[tuple[int, int]], size: int, overlap: int) -> list[Chunk]:
    max_c, ov_c = size * CHARS_PER_TOKEN, overlap * CHARS_PER_TOKEN
    flat: list[tuple[int, int]] = []
    for s, e in units:                           # split units bigger than a chunk
        if e - s <= max_c:
            flat.append((s, e))
        else:
            flat += [(c.start + s, c.end + s) for c in fixed(text[s:e], size, 0)]
    out: list[Chunk] = []
    i = 0
    while i < len(flat):
        s, j = flat[i][0], i
        while j + 1 < len(flat) and flat[j + 1][1] - s <= max_c:
            j += 1
        out.append(Chunk(s, flat[j][1]))
        if j + 1 >= len(flat):
            break
        k = j + 1                                # step back whole units to cover the overlap
        while ov_c and k - 1 > i and flat[j][1] - flat[k - 1][0] <= ov_c:
            k -= 1
        i = k
    return out


def paragraph(text: str, size: int, overlap: int = 0) -> list[Chunk]:
    return _pack(text, paragraph_units(text), size, overlap)


def section(text: str, size: int, overlap: int = 0) -> list[Chunk]:
    units = section_units(text)
    split: list[tuple[int, int]] = []
    for s, e in units:                           # long section -> its paragraphs
        if e - s > size * CHARS_PER_TOKEN:
            split += [(a + s, b + s) for a, b in paragraph_units(text[s:e])]
        else:
            split.append((s, e))
    return _pack(text, split, size, overlap)


def full(text: str, size: int = 0, overlap: int = 0) -> list[Chunk]:
    return [Chunk(0, len(text))]


STRATEGIES = {"full": full, "fixed": fixed, "paragraph": paragraph, "section": section}


def chunk(text: str, strategy: str, size: int = 0, overlap: int = 0) -> list[Chunk]:
    return STRATEGIES[strategy](text, size, overlap)
