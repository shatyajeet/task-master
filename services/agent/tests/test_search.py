"""Search against TEST_DATABASE_URL, on eval documents ingested with the real embedding model.

`project-kestrel.docx` is ingested "as text": the fake OCR returns its ground-truth text.
"""

import shutil
import tempfile
from pathlib import Path

import httpx
import pytest

from app import ingest, search
from tests.conftest import TOKEN, make_workspace
from tests.test_ingest import FakeOcr, make_document

DOCUMENTS = Path(__file__).resolve().parents[3] / "evals" / "documents"
HANDBOOK = (DOCUMENTS / "handbook.md").read_text("utf-8")
KESTREL = (DOCUMENTS / "truth" / "project-kestrel.docx.txt").read_text("utf-8")
LEAVE_QUESTION = "How many days of annual leave?"
RESULT_KEYS = ["chunk_id", "document_id", "filename", "page", "score", "text"]


@pytest.fixture
def search_settings(settings):
    folder = Path(tempfile.mkdtemp(prefix="taskmaster-search-"))
    yield settings.model_copy(update={"upload_dir": folder, "ocr_url": "http://127.0.0.1:8001"})
    shutil.rmtree(folder, ignore_errors=True)


async def ingest_text(db, settings, workspace_id, filename: str, text: str) -> str:
    """A `ready` document holding `text`. A non-text file gets `text` back from the fake OCR."""
    document_id = await make_document(db, settings, workspace_id, filename, text.encode())
    ocr = FakeOcr([{"page": 1, "text": text, "confidence": 0.99}])
    await ingest.ingest(db, document_id, settings, transport=ocr.transport)
    return document_id


async def set_status(db, document_id, status: str) -> None:
    async with db.connection() as conn:
        await conn.execute("UPDATE documents SET status = %s WHERE id = %s", (status, document_id))


async def test_the_leave_question_ranks_the_handbook_leave_chunk_first(db, search_settings):
    wid = await make_workspace(db)
    handbook = await ingest_text(db, search_settings, wid, "handbook.md", HANDBOOK)
    kestrel = await ingest_text(db, search_settings, wid, "project-kestrel.docx", KESTREL)

    results = await search.search(db, wid, LEAVE_QUESTION)

    assert 1 <= len(results) <= 5
    first = results[0]
    assert sorted(first) == RESULT_KEYS
    assert (first["document_id"], first["filename"], first["page"]) == (handbook, "handbook.md", 1)
    assert "25 days of paid annual leave" in first["text"]
    assert {r["document_id"] for r in results} == {handbook, kestrel}
    scores = [r["score"] for r in results]
    assert scores == sorted(scores, reverse=True)
    assert all(isinstance(s, float) and -1.0 <= s <= 1.0 for s in scores)


async def test_search_returns_at_most_5_results(db, search_settings):
    wid = await make_workspace(db)
    for number in range(7):
        await ingest_text(db, search_settings, wid, f"leave-{number}.md", HANDBOOK)

    results = await search.search(db, wid, LEAVE_QUESTION)

    assert len(results) == 5


async def test_search_never_returns_another_workspace_or_a_document_not_ready(db, search_settings):
    mine = await make_workspace(db)
    other = await make_workspace(db)
    ready = await ingest_text(db, search_settings, mine, "handbook.md", HANDBOOK)
    processing = await ingest_text(db, search_settings, mine, "handbook-copy.md", HANDBOOK)
    failed = await ingest_text(db, search_settings, mine, "handbook-old.md", HANDBOOK)
    await set_status(db, processing, "processing")
    await set_status(db, failed, "failed")
    for number in range(6):  # more and closer-or-equal chunks elsewhere than the limit
        await ingest_text(db, search_settings, other, f"other-{number}.md", HANDBOOK)

    results = await search.search(db, mine, LEAVE_QUESTION)

    assert [r["document_id"] for r in results] == [ready]
    others = await search.search(db, other, LEAVE_QUESTION)
    assert len(others) == 5 and ready not in {r["document_id"] for r in others}


async def test_search_in_an_empty_workspace_returns_nothing(db, search_settings):
    wid = await make_workspace(db)

    assert await search.search(db, wid, LEAVE_QUESTION) == []


# --- The HTTP routes -----------------------------------------------------------------------


@pytest.fixture
def client(db):
    """The agent's routes over ASGI, on the test database. The lifespan (workers) is not run."""
    from app.main import create_app

    application = create_app()
    application.state.db = db
    transport = httpx.ASGITransport(app=application)
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000")


async def test_post_search_returns_the_results(db, search_settings, client):
    wid = await make_workspace(db)
    handbook = await ingest_text(db, search_settings, wid, "handbook.md", HANDBOOK)

    async with client:
        reply = await client.post(
            "/search",
            json={"workspace_id": str(wid), "query": LEAVE_QUESTION},
            headers={"X-Internal-Token": TOKEN},
        )

    assert reply.status_code == 200
    [result] = reply.json()["results"]
    assert sorted(result) == RESULT_KEYS
    assert (result["document_id"], result["filename"]) == (str(handbook), "handbook.md")


async def test_post_graph_returns_entities_and_relations(db, client):
    wid = await make_workspace(db)

    async with client:
        reply = await client.post(
            "/graph",
            json={"workspace_id": str(wid), "entity": "Nobody"},
            headers={"X-Internal-Token": TOKEN},
        )

    assert reply.status_code == 200
    assert reply.json() == {"entities": [], "relations": []}


async def test_the_routes_need_the_token_and_a_valid_body(db, client):
    wid = str(await make_workspace(db))

    async with client:
        no_token = await client.post("/search", json={"workspace_id": wid, "query": "x"})
        empty = await client.post(
            "/search",
            json={"workspace_id": wid, "query": ""},
            headers={"X-Internal-Token": TOKEN},
        )
        too_long = await client.post(
            "/graph",
            json={"workspace_id": wid, "entity": "x" * 201},
            headers={"X-Internal-Token": TOKEN},
        )
        bad_id = await client.post(
            "/graph",
            json={"workspace_id": "not-a-uuid", "entity": "x"},
            headers={"X-Internal-Token": TOKEN},
        )

    assert no_token.status_code == 401
    assert (empty.status_code, too_long.status_code, bad_id.status_code) == (422, 422, 422)
