import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.chunking import CHARS_PER_TOKEN, chunk, section_units  # noqa: E402
from docintel.preprocess import clean, page_of, page_starts  # noqa: E402

DOC = ("ARTICLE 1 DEFINITIONS\n\n1.1 Term. This Agreement   lasts three (3) years.\n\n\n\n"
       "  - 1 -\nSource: ACME CORP, 10-K, 3/1/2019\n"
       "1.2 Price. Fees are [***] per unit.\n\nCONFIDENTIAL TREATMENT REQUESTED\n")


def test_clean_removes_only_artifacts():
    c = clean(DOC)
    assert "Source:" not in c.text and "- 1 -" not in c.text
    assert "[***]" in c.text and "CONFIDENTIAL TREATMENT REQUESTED" in c.text   # legal info kept
    assert "lasts three (3) years" in c.text and "\n\n\n" not in c.text
    assert c.rules["source_footer"] == 1 and c.rules["page_number"] == 1


def test_clean_offsets_map_back_to_original():
    c = clean(DOC)
    for needle in ("three (3) years", "[***] per unit", "CONFIDENTIAL"):
        i = c.text.index(needle)
        j = c.to_original(i)
        assert DOC[j:j + len(needle)] == needle
        assert c.to_clean(j) == i


def test_page_number_kept_without_footer():
    c = clean("Payment terms\n3\nnet thirty days")         # a bare '3' with no footer is not removed
    assert "\n3\n" in c.text


def test_page_starts_ignores_whitespace_and_quotes():
    doc = 'Page one says “hello” to the parties of this agreement. Page two starts here with the term clause text.'
    pages = ['Page one says "hello"\r\nto the parties of this agreement.', "Page two starts here with\r\nthe term clause text."]
    st = page_starts(doc, pages)
    assert st == [0, doc.index("Page two")]
    assert page_of(st, doc.index("term clause")) == 2


@pytest.mark.parametrize("strategy", ["fixed", "paragraph", "section"])
@pytest.mark.parametrize("overlap", [0, 40])  # paragraph/section repeat whole units only: overlap must exceed one unit (~135 chars here)
def test_chunks_cover_text_and_respect_size(strategy, overlap):
    text = "\n\n".join(f"{i}. Heading {i}\nSome clause text number {i} " * 3 for i in range(1, 60))
    size = 100
    ch = chunk(text, strategy, size, overlap)
    assert ch[0].start == 0 and ch[-1].end == len(text)
    assert all(b.start <= a.end for a, b in zip(ch, ch[1:]))                 # no gaps
    assert all(c.end - c.start <= size * CHARS_PER_TOKEN + 1 for c in ch)
    if overlap:
        assert any(b.start < a.end for a, b in zip(ch, ch[1:]))


def test_full_is_one_chunk():
    assert len(chunk("abc", "full")) == 1


def test_fixed_does_not_cut_words():
    text = " ".join(["indemnification"] * 500)
    for c in chunk(text, "fixed", 50, 5):
        assert text[c.start:c.end].strip().split()[0] == "indemnification"


def test_section_headings_detected():
    starts = [s for s, _ in section_units(DOC)]
    assert DOC.index("ARTICLE 1") in starts and DOC.index("1.2 Price") in starts
