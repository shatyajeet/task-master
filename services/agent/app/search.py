"""Hybrid search over a workspace's `ready` chunks (architecture § Search).

Two candidate lists come from one query: the 20 nearest chunks by cosine distance, and the 20
best by BM25 over the generated `tsv` column. Keyword hits scoring below half of the best
keyword score are dropped, because many weak matches on a common word ("invoice") would
otherwise outrank one exact match. The lists are merged by reciprocal rank fusion, ties broken
by chunk ID, and the top 5 are returned. `score` is the chunk's cosine similarity.
"""

from typing import Any
from uuid import UUID

from pgvector import Vector

from app.db import Database
from app.embeddings import embed_query

CANDIDATES = 20  # per list
KEYWORD_CUTOFF = 0.5  # of the best keyword score
RRF_K = 60
BM25_K1 = 1.2
BM25_B = 0.75
RESULTS = 5

# BM25 notes:
# - The query is turned into lexemes the same way the text was (English), and they are OR-ed.
#   Each lexeme is quoted for tsquery input (quotes and backslashes doubled), so nothing the
#   user types is read as a tsquery operator. No lexemes means no keyword list.
# - Document frequency comes from the hits themselves: every chunk that holds any query lexeme
#   is a hit, so the count per lexeme is exact. Chunk length is measured in characters.
SEARCH_SQL = """
WITH vector_hits AS (
  SELECT c.id, c.embedding <=> %(q)s AS distance
  FROM chunks c JOIN documents d ON d.id = c.document_id
  WHERE c.workspace_id = %(w)s AND d.status = 'ready'
  ORDER BY c.embedding <=> %(q)s, c.id
  LIMIT %(candidates)s
),
vector_list AS (
  SELECT id, row_number() OVER (ORDER BY distance, id) AS rank FROM vector_hits
),
query_lexemes AS (
  SELECT DISTINCT lexeme FROM unnest(to_tsvector('english', %(text)s))
),
keyword_query AS (
  SELECT string_agg(
           '''' || replace(replace(lexeme, '\\', '\\\\'), '''', '''''') || '''', ' | '
         )::tsquery AS q
  FROM query_lexemes
),
workspace_stats AS (
  SELECT count(*) AS n, avg(char_length(c.text)) AS avg_length
  FROM chunks c JOIN documents d ON d.id = c.document_id
  WHERE c.workspace_id = %(w)s AND d.status = 'ready'
),
term_hits AS (
  SELECT c.id, char_length(c.text) AS length, t.lexeme, cardinality(t.positions) AS tf
  FROM chunks c JOIN documents d ON d.id = c.document_id
  CROSS JOIN keyword_query k
  CROSS JOIN LATERAL unnest(c.tsv) AS t
  WHERE c.workspace_id = %(w)s AND d.status = 'ready' AND c.tsv @@ k.q
    AND t.lexeme IN (SELECT lexeme FROM query_lexemes)
),
document_frequency AS (
  SELECT lexeme, count(*) AS df FROM term_hits GROUP BY lexeme
),
keyword_scores AS (
  SELECT h.id,
         sum(ln(1 + (s.n - f.df + 0.5) / (f.df + 0.5))
             * h.tf * (%(k1)s + 1)
             / (h.tf + %(k1)s * (1 - %(b)s + %(b)s * h.length / s.avg_length))) AS score
  FROM term_hits h JOIN document_frequency f USING (lexeme) CROSS JOIN workspace_stats s
  GROUP BY h.id
  ORDER BY score DESC, h.id
  LIMIT %(candidates)s
),
keyword_list AS (
  SELECT id, row_number() OVER (ORDER BY score DESC, id) AS rank
  FROM keyword_scores
  WHERE score >= %(cutoff)s * (SELECT max(score) FROM keyword_scores)
),
fused AS (
  SELECT id, sum(1.0 / (%(rrf_k)s + rank)) AS rrf
  FROM (SELECT id, rank FROM vector_list UNION ALL SELECT id, rank FROM keyword_list) AS lists
  GROUP BY id
)
SELECT c.id, c.document_id, d.filename, c.page, c.text, 1 - (c.embedding <=> %(q)s) AS score
FROM fused f JOIN chunks c ON c.id = f.id JOIN documents d ON d.id = c.document_id
ORDER BY f.rrf DESC, c.id
LIMIT %(results)s
"""


async def search(db: Database, workspace_id: UUID | str, query: str) -> list[dict[str, Any]]:
    """The 5 best chunks for `query` from the workspace's `ready` documents, best first.

    `strict_order` lets the HNSW scan keep going past filtered-out rows, so the workspace and
    status filters still give the true nearest chunks, in distance order.
    """
    params = {
        "q": Vector(await embed_query(query)),
        "text": query,
        "w": workspace_id,
        "candidates": CANDIDATES,
        "cutoff": KEYWORD_CUTOFF,
        "rrf_k": RRF_K,
        "k1": BM25_K1,
        "b": BM25_B,
        "results": RESULTS,
    }
    async with db.connection() as conn, conn.transaction():
        await conn.execute("SET LOCAL hnsw.iterative_scan = strict_order")
        cur = await conn.execute(SEARCH_SQL, params)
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
