"""Semantic search over a workspace's chunks: the query's embedding against the HNSW index."""

from typing import Any
from uuid import UUID

from pgvector import Vector

from app.db import Database
from app.embeddings import embed_query

SEARCH_SQL = """
SELECT c.id, c.document_id, d.filename, c.page, c.text, 1 - (c.embedding <=> %(q)s) AS score
FROM chunks c JOIN documents d ON d.id = c.document_id
WHERE c.workspace_id = %(w)s AND d.status = 'ready'
ORDER BY c.embedding <=> %(q)s, c.id
LIMIT 5
"""


async def search(db: Database, workspace_id: UUID | str, query: str) -> list[dict[str, Any]]:
    """The 5 chunks closest to `query`, from the workspace's `ready` documents, best first.

    `strict_order` lets the HNSW scan keep going past filtered-out rows, so the workspace and
    status filters still give the true nearest chunks, in distance order.
    """
    vector = Vector(await embed_query(query))
    async with db.connection() as conn, conn.transaction():
        await conn.execute("SET LOCAL hnsw.iterative_scan = strict_order")
        cur = await conn.execute(SEARCH_SQL, {"q": vector, "w": workspace_id})
        rows = await cur.fetchall()
    return [
        {
            "chunk_id": row["id"],
            "document_id": row["document_id"],
            "filename": row["filename"],
            "page": row["page"],
            "text": row["text"],
            "score": float(row["score"]),
        }
        for row in rows
    ]
