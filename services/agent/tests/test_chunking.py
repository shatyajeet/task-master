"""chunk_pages against a golden file, plus the rules the golden file cannot show by itself."""

import json
import re
from pathlib import Path

from app.chunking import CHUNK_SIZE, OVERLAP, chunk_pages

FIXTURES = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_chunk_pages_matches_the_golden_file():
    pages = load("chunking_input.json")["pages"]
    expected = load("chunking_expected.json")["chunks"]
    actual = [chunk._asdict() for chunk in chunk_pages(pages)]
    assert actual == expected


def test_chunks_follow_the_rules():
    pages = load("chunking_input.json")["pages"]
    chunks = chunk_pages(pages)
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))
    page_numbers = [c.page for c in chunks]
    assert page_numbers == sorted(page_numbers)  # chunks never cross pages
    assert 6 not in page_numbers  # a page of whitespace has no chunks
    for chunk in chunks:
        assert chunk.text.strip()
        assert "\r" not in chunk.text and "\n\n\n" not in chunk.text
        assert len(chunk.text) <= CHUNK_SIZE + OVERLAP + 2

    # Page 2 is one long paragraph, so each later chunk starts with an overlap taken from the end
    # of the chunk before: at most 150 characters, beginning at a whole word.
    page_two = [c for c in chunks if c.page == 2]
    assert len(page_two) == 4
    for previous, chunk in zip(page_two, page_two[1:], strict=False):
        head = chunk.text.split("\n\n")[0]
        assert 0 < len(head) <= OVERLAP
        assert previous.text.endswith(head)
        assert previous.text[-len(head) - 1].isspace()
        assert len(head) > OVERLAP - 10  # the cut-back loses less than one word


def test_an_ocr_page_without_blank_lines_is_cut_at_line_breaks():
    # OCR text is one line per text line with no blank line, so the page is one long paragraph.
    pages = load("chunking_input.json")["pages"]
    text = next(p["text"] for p in pages if p["page"] == 8)
    assert "\n\n" not in text and len(text) > 2 * CHUNK_SIZE
    lines = set(text.split("\n"))
    chunks = [c for c in chunk_pages(pages) if c.page == 8]
    assert len(chunks) == 3
    for index, chunk in enumerate(chunks):
        # after the first, a chunk is an overlap, a blank line, and then the body
        body = chunk.text if index == 0 else chunk.text.split("\n\n", 1)[1]
        assert len(body) <= CHUNK_SIZE
        assert set(body.split("\n")) <= lines  # every line in the body is a whole input line
    assert "\n".join(c.text.split("\n\n")[-1] for c in chunks) == text  # nothing lost or added


def test_a_long_line_is_still_cut_at_whitespace_when_no_line_break_is_late_enough():
    early_break = "short line\n" + " ".join(f"word{i:03d}" for i in range(200))
    first, *_ = chunk_pages([{"page": 1, "text": early_break}])
    assert first.text.startswith("short line\nword000 ")  # not cut at the early line break
    assert 900 < len(first.text) <= CHUNK_SIZE
    assert re.fullmatch(r"word\d{3}", first.text.split()[-1])  # cut between words


def test_a_page_with_no_whitespace_is_hard_split_without_overlap():
    text = "".join(chr(97 + i % 26) for i in range(2300))
    chunks = chunk_pages([{"page": 1, "text": text}])
    assert [len(c.text) for c in chunks] == [1000, 1000, 300]
    assert "".join(c.text for c in chunks) == text


def test_no_pages_and_empty_pages_give_no_chunks():
    assert chunk_pages([]) == []
    assert chunk_pages([{"page": 1, "text": ""}, {"page": 2, "text": " \r\n\r\n "}]) == []


def test_ordinals_continue_across_pages():
    pages = [{"page": 1, "text": "one"}, {"page": 2, "text": "two"}, {"page": 3, "text": "three"}]
    assert [(c.page, c.ordinal) for c in chunk_pages(pages)] == [(1, 0), (2, 1), (3, 2)]
