"""Ingestion against TEST_DATABASE_URL, with OCR faked by httpx.MockTransport.

The embedding model is real (it runs locally; `python -m app.warmup` downloads it).
"""

import json
import math
import shutil
import tempfile
from pathlib import Path

import httpx
import pytest

from app import embeddings, ingest, jobs, ocr_client
from app.chunking import chunk_pages
from tests.conftest import TOKEN, make_workspace

FIXTURES = Path(__file__).parent / "fixtures"
HANDBOOK = Path(__file__).resolve().parents[3] / "evals" / "documents" / "handbook.md"


@pytest.fixture
def ingest_settings(settings):
    """Settings whose upload folder is a fresh temporary one."""
    folder = Path(tempfile.mkdtemp(prefix="taskmaster-ingest-"))
    yield settings.model_copy(update={"upload_dir": folder, "ocr_url": "http://127.0.0.1:8001"})
    shutil.rmtree(folder, ignore_errors=True)


class FakeOcr:
    """An OCR service that records its requests and answers with fixed pages (or an error)."""

    def __init__(self, pages=None, *, status=200, error=None, on_request=None):
        self.pages = pages or [
            {"page": 1, "text": "First page.\n\nSecond paragraph.", "confidence": 0.98},
            {"page": 2, "text": "Page two text.", "confidence": 0.91},
        ]
        self.status, self.error, self.on_request = status, error, on_request
        self.requests: list[httpx.Request] = []

    @property
    def transport(self):
        return httpx.MockTransport(self.handle)

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.on_request:
            await self.on_request()
        if self.status != 200:
            return httpx.Response(self.status, json={"error": self.error, "message": "nope"})
        return httpx.Response(200, json={"pages": self.pages})


async def make_document(db, settings, workspace_id, filename, content: bytes) -> str:
    extension = filename.rsplit(".", 1)[-1]
    async with db.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO documents (workspace_id, filename, extension, size_bytes, sha256)"
            " VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (workspace_id, filename, extension, len(content), "0" * 64),
        )
        document_id = (await cur.fetchone())["id"]
    folder = settings.upload_dir / str(workspace_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{document_id}.{extension}").write_bytes(content)
    return document_id


async def rows(db, query, *params):
    async with db.connection() as conn:
        cur = await conn.execute(query, params)
        return await cur.fetchall()


async def delete_document(db, document_id):
    async with db.connection() as conn:
        await conn.execute("DELETE FROM documents WHERE id = %s", (document_id,))


async def test_ingesting_handbook_gives_one_page_the_golden_chunk_count_and_ready(
    db, ingest_settings
):
    expected = json.loads((FIXTURES / "chunking_expected.json").read_text("utf-8"))
    wid = await make_workspace(db)
    ocr = FakeOcr()
    content = HANDBOOK.read_bytes()
    document_id = await make_document(db, ingest_settings, wid, "handbook.md", content)

    await ingest.ingest(db, document_id, ingest_settings, transport=ocr.transport)

    [document] = await rows(db, "SELECT * FROM documents WHERE id = %s", document_id)
    pages = await rows(db, "SELECT * FROM document_pages WHERE document_id = %s", document_id)
    chunks = await rows(
        db,
        "SELECT ordinal, page, vector_dims(embedding) AS dims FROM chunks"
        " WHERE document_id = %s ORDER BY ordinal",
        document_id,
    )
    assert document["status"] == "ready" and document["error"] is None
    assert document["page_count"] == 1
    assert [(p["page"], p["confidence"]) for p in pages] == [(1, None)]
    assert len(chunks) == expected["documents"]["handbook.md"]
    assert [c["ordinal"] for c in chunks] == list(range(len(chunks)))
    assert {c["dims"] for c in chunks} == {384}
    assert ocr.requests == []  # text files never go to OCR


async def test_ingesting_twice_gives_the_same_chunks_and_calls_ocr_once(db, ingest_settings):
    wid = await make_workspace(db)
    ocr = FakeOcr()
    document_id = await make_document(db, ingest_settings, wid, "report.pdf", b"%PDF-fake")

    async def chunk_rows():
        return await rows(
            db,
            "SELECT ordinal, page, text FROM chunks WHERE document_id = %s ORDER BY ordinal",
            document_id,
        )

    await ingest.ingest(db, document_id, ingest_settings, transport=ocr.transport)
    first = await chunk_rows()
    await ingest.ingest(db, document_id, ingest_settings, transport=ocr.transport)
    second = await chunk_rows()

    assert first == second and len(first) == 2
    assert len(ocr.requests) == 1
    request = ocr.requests[0]
    assert request.url.path == "/extract"
    assert request.headers["x-internal-token"] == TOKEN
    assert b'name="file"; filename="report.pdf"' in request.content
    [document] = await rows(
        db, "SELECT status, page_count FROM documents WHERE id = %s", document_id
    )
    assert (document["status"], document["page_count"]) == ("ready", 2)
    pages = await rows(
        db,
        "SELECT page, confidence FROM document_pages WHERE document_id = %s ORDER BY page",
        document_id,
    )
    assert [(p["page"], round(p["confidence"], 2)) for p in pages] == [(1, 0.98), (2, 0.91)]


async def test_embeddings_are_repeatable_and_normalized():
    texts = ["The quarterly budget was approved.", "Project Kestrel launches in March."]
    first = await embeddings.embed_passages(texts)
    second = await embeddings.embed_passages(texts)
    assert first == second
    for vector in first:
        assert len(vector) == 384
        assert abs(math.sqrt(sum(x * x for x in vector)) - 1) < 1e-3
    query = await embeddings.embed_query("when does Kestrel launch?")
    assert len(query) == 384 and abs(math.sqrt(sum(x * x for x in query)) - 1) < 1e-3
    many = await embeddings.embed_passages([f"passage number {i}" for i in range(70)])
    assert len(many) == 70  # three batches of 32


async def test_deleting_the_document_during_ocr_completes_without_error(db, ingest_settings):
    wid = await make_workspace(db)
    document_id = await make_document(db, ingest_settings, wid, "scan.pdf", b"%PDF-fake")

    async def delete_now():
        await delete_document(db, document_id)

    ocr = FakeOcr(on_request=delete_now)
    await ingest.ingest(db, document_id, ingest_settings, transport=ocr.transport)  # no exception
    assert await rows(db, "SELECT 1 FROM documents WHERE id = %s", document_id) == []
    assert await rows(db, "SELECT 1 FROM document_pages WHERE document_id = %s", document_id) == []


async def test_deleting_the_document_during_embedding_completes_without_error(
    db, ingest_settings, monkeypatch
):
    wid = await make_workspace(db)
    document_id = await make_document(db, ingest_settings, wid, "notes.md", b"Some notes.")
    real = embeddings.embed_passages

    async def delete_then_embed(texts):
        await delete_document(db, document_id)
        return await real(texts)

    monkeypatch.setattr(ingest, "embed_passages", delete_then_embed)
    await ingest.ingest(db, document_id, ingest_settings)  # no exception
    assert await rows(db, "SELECT 1 FROM chunks WHERE document_id = %s", document_id) == []


async def test_a_document_that_is_already_gone_completes_the_job(db, ingest_settings):
    wid = await make_workspace(db)
    document_id = await make_document(db, ingest_settings, wid, "gone.md", b"x")
    await delete_document(db, document_id)
    await ingest.ingest(db, document_id, ingest_settings)
    await ingest.handle_ingest(db, {"payload": {"document_id": document_id}})


async def test_the_handler_is_registered_for_ingest_jobs():
    assert jobs.HANDLERS["ingest"] is ingest.handle_ingest


async def test_text_files_drop_the_bom_and_replace_invalid_bytes(db, ingest_settings):
    wid = await make_workspace(db)
    content = b"\xef\xbb\xbfCaf\xc3\xa9 \xff done"
    document_id = await make_document(db, ingest_settings, wid, "odd.txt", content)
    await ingest.ingest(db, document_id, ingest_settings)
    [page] = await rows(db, "SELECT text FROM document_pages WHERE document_id = %s", document_id)
    assert page["text"] == "Café � done"


async def test_an_ocr_limit_error_fails_the_document_and_a_server_error_is_retried(
    db, ingest_settings
):
    wid = await make_workspace(db)
    document_id = await make_document(db, ingest_settings, wid, "big.pdf", b"%PDF-fake")

    broken = FakeOcr(status=500, error="ocr_failed")
    with pytest.raises(ocr_client.OcrError) as caught:
        await ingest.ingest(db, document_id, ingest_settings, transport=broken.transport)
    assert caught.value.retryable
    [document] = await rows(db, "SELECT status FROM documents WHERE id = %s", document_id)
    assert document["status"] == "processing"

    too_long = FakeOcr(status=422, error="too_many_pages")
    await ingest.ingest(db, document_id, ingest_settings, transport=too_long.transport)
    [document] = await rows(db, "SELECT status, error FROM documents WHERE id = %s", document_id)
    assert (document["status"], document["error"]) == ("failed", "nope")
    assert await rows(db, "SELECT 1 FROM chunks WHERE document_id = %s", document_id) == []


async def test_ready_removes_entities_that_have_no_relations(db, ingest_settings):
    wid = await make_workspace(db)
    async with db.connection() as conn:
        await conn.execute(
            "INSERT INTO entities (workspace_id, kind, name, normalized_name)"
            " VALUES (%s, 'person', 'Nobody', 'nobody')",
            (wid,),
        )
    document_id = await make_document(db, ingest_settings, wid, "a.md", b"Hello.")
    await ingest.ingest(db, document_id, ingest_settings)
    assert await rows(db, "SELECT 1 FROM entities WHERE workspace_id = %s", wid) == []


def test_chunk_count_golden_matches_the_handbook_text():
    pages = [{"page": 1, "text": HANDBOOK.read_bytes().decode("utf-8")}]
    expected = json.loads((FIXTURES / "chunking_expected.json").read_text("utf-8"))
    assert len(chunk_pages(pages)) == expected["documents"]["handbook.md"]
