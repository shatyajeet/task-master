"""Names and relation types, normalized so the same thing written twice is stored once."""

import re
import unicodedata

EDGE_CHARACTERS = " .,;:!?\"'()[]{}`"
RELATION_TYPE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def normalize(name: str) -> str | None:
    """NFKC and casefold, one space between words, no punctuation at either end.

    Returns None when nothing is left, which makes the name invalid.
    """
    text = unicodedata.normalize("NFKC", name).casefold()
    text = " ".join(text.split())
    text = text.strip(EDGE_CHARACTERS)
    return text or None


def relation_type(value: str) -> str | None:
    """Lowercase, each run of other characters becomes `_`, at most 64 characters.

    Returns None when the result is not a valid type, and the relation is dropped.
    """
    text = re.sub(r"[\W_]+", "_", value.lower()).strip("_")[:64]
    return text if RELATION_TYPE.match(text) else None
