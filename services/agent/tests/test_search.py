"""Search against TEST_DATABASE_URL, on eval documents ingested with the real embedding model.

`project-kestrel.docx` is ingested "as text": the fake OCR returns its ground-truth text.
The hybrid tests add 40 invoices that differ from `invoice-scan.png` only in their values:
vector search alone cannot tell them apart, and BM25 can.
"""

import shutil
import tempfile
from pathlib import Path

import httpx
import pytest
from pgvector import Vector

from app import ingest, search
from app.embeddings import embed_passages, embed_query
from tests.conftest import TOKEN, make_workspace
from tests.test_ingest import FakeOcr, make_document

DOCUMENTS = Path(__file__).resolve().parents[3] / "evals" / "documents"
HANDBOOK = (DOCUMENTS / "handbook.md").read_text("utf-8")
KESTREL = (DOCUMENTS / "truth" / "project-kestrel.docx.txt").read_text("utf-8")
INVOICE = (DOCUMENTS / "truth" / "invoice-scan.png.txt").read_text("utf-8")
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
    assert all(isinstance(r["score"], float) and -1.0 <= r["score"] <= 1.0 for r in results)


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


# --- Hybrid search: vector and BM25, merged by filtered reciprocal rank fusion ---------------

CUSTOMERS = ["Fjord Analytics", "Bluepeak Storage", "Granite Freight", "Lumen Retail"]


def distractor_invoice(n: int) -> str:
    """Like invoice-scan.png, but never number 20481, reference KES-7731, date 2026-03-14 or
    customer Northwind Labs."""
    return "\n".join(
        [
            "Halvorsen Instruments",
            f"Invoice {20401 + 2 * n}",
            f"Date 2026-{n % 12 + 1:02d}-{n % 27 + 1:02d}",
            f"Customer {CUSTOMERS[n % len(CUSTOMERS)]}",
            f"Order reference KES-{5000 + n}",
            "Payment due within 30 days",
            "Item Qty Price Total",
            f"Sensor {n % 9 + 1} 12.50 {(n % 9 + 1) * 12.5:.2f}",
            f"Cable {n % 7 + 2} 2.20 {(n % 7 + 2) * 2.2:.2f}",
        ]
    )


_VECTORS: dict[str, list[float]] = {}  # embeddings by text, shared by the tests


async def add_documents(db, workspace_id, texts: dict[str, str], status="ready") -> dict:
    """Documents of one chunk each, inserted directly (faster than ingesting 40 of them)."""
    missing = [text for text in texts.values() if text not in _VECTORS]
    _VECTORS.update(zip(missing, await embed_passages(missing), strict=True))
    vectors = [_VECTORS[text] for text in texts.values()]
    ids = {}
    async with db.connection() as conn:
        for (filename, text), vector in zip(texts.items(), vectors, strict=True):
            cur = await conn.execute(
                "INSERT INTO documents (workspace_id, filename, extension, size_bytes, sha256,"
                " status) VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
                (
                    workspace_id,
                    filename,
                    filename.rsplit(".", 1)[1],
                    len(text.encode()),
                    "0" * 64,
                    status,
                ),
            )
            ids[filename] = (await cur.fetchone())["id"]
            await conn.execute(
                "INSERT INTO chunks (workspace_id, document_id, page, ordinal, text, embedding)"
                " VALUES (%s, %s, 1, 0, %s, %s)",
                (workspace_id, ids[filename], text, Vector(vector)),
            )
    return ids


@pytest.fixture
async def invoices_workspace(db):
    """Three eval texts and 40 distractor invoices in one workspace: (workspace_id, ids)."""
    wid = await make_workspace(db)
    texts = {"handbook.md": HANDBOOK, "project-kestrel.docx": KESTREL, "invoice-scan.png": INVOICE}
    texts |= {f"invoice-{n:02d}.pdf": distractor_invoice(n) for n in range(40)}
    return wid, await add_documents(db, wid, texts)


def filenames(results) -> list[str]:
    return [r["filename"] for r in results]


@pytest.mark.parametrize(
    "query", ["Invoice 20481", "order reference KES-7731", "invoice dated 2026-03-14"]
)
async def test_an_exact_value_finds_its_invoice_among_40_similar_ones(
    invoices_workspace, db, query
):
    wid, _ = invoices_workspace

    results = await search.search(db, wid, query)

    assert "invoice-scan.png" in filenames(results), filenames(results)


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("How many days of annual leave?", "handbook.md"),
        ("How much holiday do staff get?", "handbook.md"),  # no word in common with the text
        ("Is there money for food on trips?", "handbook.md"),
        ("Who funds Project Kestrel?", "project-kestrel.docx"),
        ("Which invoice was for Northwind Labs?", "invoice-scan.png"),
    ],
)
async def test_questions_still_find_their_document(invoices_workspace, db, query, expected):
    wid, _ = invoices_workspace

    results = await search.search(db, wid, query)

    assert expected in filenames(results), filenames(results)
    assert len(results) == 5


async def test_score_is_the_cosine_similarity(invoices_workspace, db):
    wid, _ = invoices_workspace
    query = "Invoice 20481"
    vector = Vector(await embed_query(query))

    results = await search.search(db, wid, query)

    async with db.connection() as conn:
        for result in results:
            cur = await conn.execute(
                "SELECT 1 - (embedding <=> %s) AS score FROM chunks WHERE id = %s",
                (vector, result["chunk_id"]),
            )
            assert result["score"] == pytest.approx(float((await cur.fetchone())["score"]))


async def test_keyword_hits_never_come_from_another_workspace_or_a_document_not_ready(db):
    mine = await make_workspace(db)
    other = await make_workspace(db)
    ids = await add_documents(db, mine, {"handbook.md": HANDBOOK})
    await add_documents(db, mine, {"waiting.png": INVOICE}, status="processing")
    await add_documents(db, mine, {"broken.png": INVOICE}, status="failed")
    await add_documents(db, other, {"elsewhere.png": INVOICE})

    results = await search.search(db, mine, "Invoice 20481 KES-7731")

    assert [r["document_id"] for r in results] == [ids["handbook.md"]]


@pytest.mark.parametrize(
    "query",
    [
        "the of and",  # only stop words: no keyword list at all
        "?!",
        "C:\\temp\\O'Brien's \"file\" 'x' & | ! ( ) :* <-> \\",
        "x" * 1000,
    ],
)
async def test_odd_queries_fall_back_to_vector_results_without_errors(
    invoices_workspace, db, query
):
    wid, _ = invoices_workspace

    results = await search.search(db, wid, query)

    assert len(results) == 5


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
