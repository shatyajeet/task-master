"""Local embeddings: BAAI/bge-small-en-v1.5 through fastembed (384 dimensions, normalized)."""

import asyncio
import threading
from collections.abc import Sequence

from fastembed import TextEmbedding

from app.config import get_settings

MODEL_NAME = "BAAI/bge-small-en-v1.5"
DIMENSIONS = 384
BATCH_SIZE = 32

_model: TextEmbedding | None = None
_lock = threading.Lock()


def get_model() -> TextEmbedding:
    """The one shared model. The first call loads it (and downloads it if it is not cached)."""
    global _model
    with _lock:
        if _model is None:
            cache_dir = get_settings().model_cache_dir
            _model = TextEmbedding(MODEL_NAME, cache_dir=str(cache_dir))
        return _model


def _vector(row) -> list[float]:
    return row.astype("float32").tolist()


def _embed_passages(texts: Sequence[str]) -> list[list[float]]:
    model = get_model()
    vectors: list[list[float]] = []
    for start in range(0, len(texts), BATCH_SIZE):
        batch = list(texts[start : start + BATCH_SIZE])
        vectors.extend(_vector(row) for row in model.passage_embed(batch))
    return vectors


def _embed_query(text: str) -> list[float]:
    return _vector(next(iter(get_model().query_embed(text))))


async def embed_passages(texts: Sequence[str]) -> list[list[float]]:
    """One float32 vector of length 384 per text, in order, computed in batches of 32."""
    return await asyncio.to_thread(_embed_passages, list(texts))


async def embed_query(text: str) -> list[float]:
    """The vector for a search query (float32, length 384)."""
    return await asyncio.to_thread(_embed_query, text)
