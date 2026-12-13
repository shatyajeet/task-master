"""The knowledge graph: relations within 2 hops of an entity, read with one fixed query.

The walk follows relations in both directions. Only relations whose document is `ready` are
returned, each with the chunk it came from.
"""

from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import DictRow

from app.db import Database, fetch_all
from app.normalize import normalize

MAX_RELATIONS = 50
MAX_PARTIAL_MATCHES = 3

EXACT_SQL = """
SELECT id FROM entities
WHERE workspace_id = %(w)s AND normalized_name = %(name)s
ORDER BY id
"""

# strpos, not LIKE: `%` and `_` in the user's text are plain characters.
PARTIAL_SQL = """
SELECT id FROM entities
WHERE workspace_id = %(w)s AND strpos(normalized_name, %(name)s) > 0
ORDER BY char_length(name), id
LIMIT 3
"""

WALK_SQL = """
WITH RECURSIVE walk(entity_id, depth, relation_id) AS (
  SELECT id, 0, NULL::uuid FROM entities WHERE id = ANY(%(start)s)
  UNION
  SELECT CASE WHEN r.source_entity_id = w.entity_id
              THEN r.target_entity_id ELSE r.source_entity_id END,
         w.depth + 1, r.id
  FROM walk w JOIN relations r
    ON r.workspace_id = %(w)s
   AND (r.source_entity_id = w.entity_id OR r.target_entity_id = w.entity_id)
  WHERE w.depth < 2
)
SELECT DISTINCT ON (r.id) r.*, w.depth, c.page, c.text, d.filename
FROM walk w JOIN relations r ON r.id = w.relation_id
JOIN chunks c ON c.id = r.chunk_id JOIN documents d ON d.id = r.document_id AND d.status = 'ready'
ORDER BY r.id, w.depth
"""

ENTITIES_SQL = """
SELECT id, name, kind FROM entities
WHERE workspace_id = %(w)s AND id = ANY(%(ids)s)
ORDER BY name, id
"""


async def _start_entities(
    conn: AsyncConnection[DictRow], workspace_id: UUID | str, name: str
) -> list[UUID]:
    params = {"w": workspace_id, "name": name}
    rows = await fetch_all(conn, EXACT_SQL, params)
    if not rows:
        rows = await fetch_all(conn, PARTIAL_SQL, params)
    return [row["id"] for row in rows]


async def graph(db: Database, workspace_id: UUID | str, entity: str) -> dict[str, list[Any]]:
    """`{entities, relations}` around `entity`.

    Start entities are those whose normalized name equals `normalize(entity)`, or else up to 3
    whose normalized name contains it. Relations are sorted by (depth, id), at most 50.
    `entities` holds the start entities and both ends of every relation returned, by name.
    """
    name = normalize(entity)
    if name is None:
        return {"entities": [], "relations": []}
    async with db.connection() as conn:
        start = await _start_entities(conn, workspace_id, name)
        if not start:
            return {"entities": [], "relations": []}
        found = await fetch_all(conn, WALK_SQL, {"start": start, "w": workspace_id})
        found.sort(key=lambda row: (row["depth"], row["id"]))
        found = found[:MAX_RELATIONS]
        ids = set(start)
        for row in found:
            ids.update((row["source_entity_id"], row["target_entity_id"]))
        entities = await fetch_all(conn, ENTITIES_SQL, {"w": workspace_id, "ids": list(ids)})
    return {
        "entities": [{"id": e["id"], "name": e["name"], "kind": e["kind"]} for e in entities],
        "relations": [
            {
                "id": row["id"],
                "source_id": row["source_entity_id"],
                "target_id": row["target_entity_id"],
                "type": row["type"],
                "document_id": row["document_id"],
                "filename": row["filename"],
                "chunk_id": row["chunk_id"],
                "page": row["page"],
                "text": row["text"],
            }
            for row in found
        ],
    }
