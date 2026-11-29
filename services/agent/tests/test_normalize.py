import pytest

from app.normalize import normalize, relation_type

NORMALIZE = [
    ("Mira Patel", "mira patel"),
    ("mira patel.", "mira patel"),
    ("  Mira   Patel  ", "mira patel"),
    ("ＡＣＭＥ Corp", "acme corp"),  # NFKC turns full-width letters into plain ones
    ("Straße", "strasse"),  # casefold, not just lowercase
    ('"Project Kestrel"', "project kestrel"),
    ("(Q3 Review)", "q3 review"),
    ("Acme,\tInc.;", "acme, inc"),  # only the ends lose punctuation
    ("O'Brien", "o'brien"),
    ("ﬁnance team", "finance team"),  # the ligature becomes two letters
    ("...!?", None),
    ("   ", None),
]

RELATION_TYPE = [
    ("works on", "works_on"),
    ("Works-On", "works_on"),
    ("  manages  ", "manages"),
    ("located in!!", "located_in"),
    ("part_of", "part_of"),
    ("a/b  c", "a_b_c"),
    ("reports to", "reports_to"),
    ("a" * 63 + " b", "a" * 63 + "_"),  # cut to 64 characters after stripping
    ("x" * 70, "x" * 64),
    ("2nd owner", None),  # must start with a letter
    ("???", None),
    ("über", None),  # not ASCII
]


@pytest.mark.parametrize(("name", "expected"), NORMALIZE)
def test_normalize(name, expected):
    assert normalize(name) == expected


@pytest.mark.parametrize(("value", "expected"), RELATION_TYPE)
def test_relation_type(value, expected):
    assert relation_type(value) == expected


def test_each_table_has_12_pairs():
    assert len(NORMALIZE) == 12 and len(RELATION_TYPE) == 12
