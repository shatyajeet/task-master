"""Downloads the embedding model into MODEL_CACHE_DIR and embeds one sentence with it.

node scripts/py.mjs agent -m app.warmup
"""

import time

from app.config import get_settings
from app.embeddings import DIMENSIONS, MODEL_NAME, _embed_passages


def main() -> None:
    settings = get_settings()
    settings.model_cache_dir.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    vector = _embed_passages(["TaskMaster embedding warm-up"])[0]
    seconds = time.perf_counter() - started
    assert len(vector) == DIMENSIONS, f"expected {DIMENSIONS} dimensions, got {len(vector)}"
    print(f"{MODEL_NAME} is in {settings.model_cache_dir} ({seconds:.1f} s)")


if __name__ == "__main__":
    main()
