"""Downloads RapidOCR's models into MODEL_CACHE_DIR and runs OCR once on a blank image.

    node scripts/py.mjs ocr -m app.warmup
"""

import time

from app.config import get_settings
from app.pool import create_engine, warm_engine


def main() -> None:
    settings = get_settings()
    settings.model_cache_dir.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    engine = create_engine(str(settings.model_cache_dir), settings.ocr_threads_per_worker)
    warm_engine(engine)
    seconds = time.perf_counter() - started
    print(f"RapidOCR models are in {settings.model_cache_dir} ({seconds:.1f} s)")


if __name__ == "__main__":
    main()
