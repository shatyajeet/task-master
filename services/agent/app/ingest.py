"""The `ingest` job: pages, then chunks with embeddings, then entities, then `ready`.

Each stage commits, so a retry resumes where the last attempt stopped. Running twice is safe:
pages are kept, and chunks are replaced. A document deleted during ingestion is not an error.
"""

import logging
from pathlib import Path

import httpx
from pgvector import Vector
from psycopg import AsyncConnection
from psycopg.errors import ForeignKeyViolation
from psycopg.rows import DictRow

from app import extraction, jobs, ocr_client
from app.chunking import chunk_pages
from app.config import Settings, get_settings
from app.db import Database, fetch_all, fetch_one
from app.embeddings import embed_passages

log = logging.getLogger("taskmaster.agent.ingest")

TEXT_EXTENSIONS = {"txt", "md"}

DELETE_ORPHAN_ENTITIES = """
DELETE FROM entities e WHERE e.workspace_id = %s AND NOT EXISTS (
  SELECT 1 FROM relations r WHERE r.source_entity_id = e.id OR r.target_entity_id = e.id)
"""


def document_path(settings: Settings, document: DictRow) -> Path:
    name = f"{document['id']}.{document['extension']}"
    return settings.upload_dir / str(document["workspace_id"]) / name


async def _fail(db: Database, document_id: str, message: str) -> None:
    async with db.connection() as conn:
        await conn.execute(
            "UPDATE documents SET status='failed', error=%s WHERE id=%s",
            (message[:2000], document_id),
        )


async def _load(conn: AsyncConnection[DictRow], document_id: str) -> DictRow | None:
    return await fetch_one(conn, "SELECT * FROM documents WHERE id = %s", (document_id,))


async def _read_pages(
    db: Database, settings: Settings, document: DictRow, transport: httpx.AsyncBaseTransport | None
) -> list[dict] | None:
    """Stage 2's pages: read from the file or from OCR. None means the file is gone."""
    path = document_path(settings, document)
    try:
        if document["extension"] in TEXT_EXTENSIONS:
            text = path.read_bytes().decode("utf-8", errors="replace").removeprefix("﻿")
            return [{"page": 1, "text": text, "confidence": None}]
        return await ocr_client.extract(settings, path, document["filename"], transport=transport)
    except FileNotFoundError:
        async with db.connection() as conn:
            if await _load(conn, document["id"]) is None:
                return None  # deleted while we were starting: the file went with it
        raise


async def _stage_pages(
    db: Database, settings: Settings, document: DictRow, transport: httpx.AsyncBaseTransport | None
) -> bool:
    """Save the document's pages unless it has them. False means the document failed."""
    async with db.connection() as conn:
        have = await fetch_one(
            conn,
            "SELECT 1 AS one FROM document_pages WHERE document_id = %s LIMIT 1",
            (document["id"],),
        )
    if have is not None:
        return True
    try:
        pages = await _read_pages(db, settings, document, transport)
    except ocr_client.OcrError as error:
        if error.retryable:
            raise
        await _fail(db, document["id"], error.message)  # a limit or a timeout: final
        return False
    if pages is None:
        return True
    wid, did = document["workspace_id"], document["id"]
    async with db.connection() as conn:
        async with conn.cursor() as cur:
            await cur.executemany(
                "INSERT INTO document_pages (workspace_id, document_id, page, text, confidence)"
                " VALUES (%s, %s, %s, %s, %s)",
                [(wid, did, p["page"], p["text"], p["confidence"]) for p in pages],
            )
        await conn.execute(
            "UPDATE documents SET page_count = %s WHERE id = %s", (len(pages), document["id"])
        )
    return True


async def _stage_chunks(db: Database, document: DictRow) -> None:
    """Replace the document's chunks (and, by cascade, its relations) with fresh ones."""
    async with db.connection() as conn:
        pages = await fetch_all(
            conn,
            "SELECT page, text FROM document_pages WHERE document_id = %s ORDER BY page",
            (document["id"],),
        )
    chunks = chunk_pages(pages)
    vectors = await embed_passages([chunk.text for chunk in chunks])
    wid, did = document["workspace_id"], document["id"]
    async with db.connection() as conn:
        await conn.execute("DELETE FROM chunks WHERE document_id = %s", (document["id"],))
        if chunks:
            async with conn.cursor() as cur:
                await cur.executemany(
                    "INSERT INTO chunks (workspace_id, document_id, page, ordinal, text, embedding)"
                    " VALUES (%s, %s, %s, %s, %s, %s)",
                    [
                        (wid, did, c.page, c.ordinal, c.text, Vector(v))
                        for c, v in zip(chunks, vectors, strict=True)
                    ],
                )


async def _stage_extraction(db: Database, settings: Settings, document: DictRow) -> None:
    """Entities and relations from the chunks, through the LLM."""
    await extraction.extract(db, document["id"], settings)


async def _stage_ready(db: Database, document: DictRow) -> None:
    async with db.connection() as conn:
        await conn.execute(DELETE_ORPHAN_ENTITIES, (document["workspace_id"],))
        await conn.execute(
            "UPDATE documents SET status='ready', error=NULL WHERE id = %s", (document["id"],)
        )


async def ingest(
    db: Database,
    document_id: str,
    settings: Settings | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """Run every stage for one document. Returns quietly if the document is or becomes gone."""
    settings = settings or get_settings()
    try:
        async with db.connection() as conn:
            document = await fetch_one(
                conn,
                "UPDATE documents SET status='processing', error=NULL WHERE id = %s RETURNING *",
                (document_id,),
            )
        if document is None:
            return
        if not await _stage_pages(db, settings, document, transport):
            return
        await _stage_chunks(db, document)
        await _stage_extraction(db, settings, document)
        await _stage_ready(db, document)
    except ForeignKeyViolation:
        log.info("document %s was deleted during ingestion", document_id)


async def handle_ingest(db: Database, job: jobs.Job) -> None:
    await ingest(db, job["payload"]["document_id"])


jobs.register_handler("ingest", handle_ingest)
