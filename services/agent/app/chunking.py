"""Splits a document's pages into overlapping chunks. Pure functions, no I/O."""

import re
import unicodedata
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

CHUNK_SIZE = 1000  # characters, before the overlap is added
MIN_LINE_CUT = CHUNK_SIZE // 2  # a line break earlier than this leaves too small a piece
OVERLAP = 150  # characters taken from the end of the previous chunk
PARAGRAPH_SEPARATOR = "\n\n"


class Chunk(NamedTuple):
    page: int
    ordinal: int
    text: str


def normalize(text: str) -> str:
    """Line endings to `\\n`, NFC, no trailing spaces, and at most one blank line in a row."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = unicodedata.normalize("NFC", text)
    text = "\n".join(line.rstrip(" ") for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text)


def _cut_point(paragraph: str) -> int | None:
    """Where to cut a paragraph longer than CHUNK_SIZE: the index of the character to drop.

    OCR text has no blank lines (the OCR service joins its lines with one `\\n`), so a whole page
    is one paragraph. A line break keeps lines whole, so it is preferred: the last `\\n` in the
    second half, positions MIN_LINE_CUT to CHUNK_SIZE. Otherwise the last whitespace at or before
    CHUNK_SIZE. None means there is no whitespace, and the caller cuts at CHUNK_SIZE exactly.
    """
    for i in range(CHUNK_SIZE, MIN_LINE_CUT - 1, -1):
        if paragraph[i] == "\n":
            return i
    return next((i for i in range(CHUNK_SIZE, 0, -1) if paragraph[i].isspace()), None)


def _split_long(paragraph: str) -> list[str]:
    """Cut a paragraph over CHUNK_SIZE into pieces of at most CHUNK_SIZE characters.

    Each cut is at `_cut_point` (that character is dropped), or at CHUNK_SIZE exactly when there
    is none.
    """
    pieces = []
    while len(paragraph) > CHUNK_SIZE:
        cut = _cut_point(paragraph)
        if cut is None:
            pieces.append(paragraph[:CHUNK_SIZE])
            paragraph = paragraph[CHUNK_SIZE:]
        else:
            pieces.append(paragraph[:cut])
            paragraph = paragraph[cut + 1 :]
    if paragraph.strip():
        pieces.append(paragraph)
    return pieces


def _pack(paragraphs: Iterable[str]) -> list[str]:
    """Join paragraphs greedily with a blank line, up to CHUNK_SIZE characters."""
    packed: list[str] = []
    current = ""
    for paragraph in paragraphs:
        for piece in _split_long(paragraph) if len(paragraph) > CHUNK_SIZE else [paragraph]:
            if not current:
                current = piece
            elif len(current) + len(PARAGRAPH_SEPARATOR) + len(piece) <= CHUNK_SIZE:
                current += PARAGRAPH_SEPARATOR + piece
            else:
                packed.append(current)
                current = piece
    if current:
        packed.append(current)
    return packed


def _overlap(previous: str) -> str:
    """The last OVERLAP characters of `previous`, cut forward so they begin at a whole word.

    Returns "" when the tail holds no whitespace to begin after.
    """
    if len(previous) <= OVERLAP:
        return previous
    tail = previous[-OVERLAP:]
    if previous[-OVERLAP - 1].isspace():
        return tail
    for i, char in enumerate(tail):
        if char.isspace():
            return tail[i + 1 :]
    return ""


def chunk_pages(pages: Iterable[Mapping[str, Any]]) -> list[Chunk]:
    """Chunks for pages given as `{"page": int, "text": str}`, in the order given.

    Chunks never cross pages, and `ordinal` counts across the whole document from 0.
    """
    chunks: list[Chunk] = []
    for page in pages:
        paragraphs = [p for p in normalize(page["text"]).split(PARAGRAPH_SEPARATOR) if p.strip()]
        previous = ""
        for body in _pack(paragraphs):
            prefix = _overlap(previous) if previous else ""
            text = prefix + PARAGRAPH_SEPARATOR + body if prefix else body
            chunks.append(Chunk(page["page"], len(chunks), text))
            previous = text
    return chunks
