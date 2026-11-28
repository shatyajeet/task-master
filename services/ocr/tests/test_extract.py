import json

import pytest
from conftest import TOKEN, accuracy, document, joined, post_extract, truth

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.mark.parametrize(
    ("name", "minimum"),
    [
        ("contract.pdf", 0.95),
        ("project-kestrel.docx", 0.95),
        ("q3-review.pptx", 0.95),
        ("invoice-scan.png", 0.90),
    ],
)
async def test_character_accuracy(ocr_app, name, minimum):
    reply = await post_extract(ocr_app, name, document(name))
    assert reply.status == 200, reply.body
    pages = reply.json()["pages"]
    assert [page["page"] for page in pages] == list(range(1, len(pages) + 1))
    assert all(0.0 <= page["confidence"] <= 1.0 for page in pages)
    score = accuracy(joined(reply), truth(f"{name}.txt"))
    assert score >= minimum, f"{name}: {score:.4f}"


async def test_every_spreadsheet_cell_is_a_token(ocr_app):
    reply = await post_extract(ocr_app, "budget.xlsx", document("budget.xlsx"))
    assert reply.status == 200, reply.body
    tokens = set(joined(reply).split())
    cells = json.loads(truth("budget.cells.json"))
    missing = {cell: value for cell, value in cells.items() if value not in tokens}
    assert not missing


async def test_extension_is_case_insensitive_and_comes_from_the_filename_field(ocr_app):
    reply = await post_extract(ocr_app, "INVOICE.PNG", document("invoice-scan.png"))
    assert reply.status == 200
    assert "Halvorsen" in joined(reply)


async def test_unreadable_files_return_conversion_failed(ocr_app):
    for name in ("broken.pdf", "broken.png"):
        reply = await post_extract(ocr_app, name, b"this is not a document")
        assert reply.status == 422, name
        assert reply.json()["error"] == "conversion_failed"


async def test_the_internal_token_is_required(ocr_app):
    reply = await post_extract(ocr_app, "a.png", b"x", token=None)
    assert reply.status == 401
    assert (await post_extract(ocr_app, "a.png", b"x", token="x" * 64)).status == 401
    assert TOKEN != "x" * 64
