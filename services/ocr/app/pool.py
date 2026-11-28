"""The OCR worker pool: OCR_WORKERS processes, each holding one warm RapidOCR engine.

Every worker uses the same fixed thread count (OCR_THREADS_PER_WORKER), never derived from the
number of workers, so the text is identical whatever OCR_WORKERS is.
"""

import asyncio
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

_engine = None


def create_engine(model_dir: str, threads: int):
    """One RapidOCR engine with models from model_dir. Runs in the worker (and in warmup)."""
    from rapidocr import RapidOCR

    return RapidOCR(
        params={
            "Global.model_root_dir": str(model_dir),
            "Global.log_level": "warning",
            "EngineConfig.onnxruntime.intra_op_num_threads": threads,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
    )


def warm_engine(engine) -> None:
    """OCR one small image of text, so the first real request does not pay for loading the models.

    RapidOCR loads (and downloads) the recognition and classification models only when the
    detector finds text, so a truly blank image would leave them unloaded.
    """
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (480, 120), "white")
    font = ImageFont.load_default(48)
    ImageDraw.Draw(image).text((20, 30), "TaskMaster OCR", fill="black", font=font)
    engine(np.asarray(image))


def init_worker(model_dir: str, threads: int) -> None:
    global _engine
    _engine = create_engine(model_dir, threads)
    warm_engine(_engine)


def read_text(engine, image) -> tuple[str, float]:
    """Text is the recognized lines joined with newlines; confidence is the mean line score."""
    result = engine(image)
    texts = list(result.txts or ())
    scores = list(result.scores or ())
    confidence = round(sum(scores) / len(scores), 4) if scores else 0.0
    return "\n".join(texts), confidence


def ocr_page(image_path: str) -> tuple[str, float]:
    assert _engine is not None, "init_worker did not run"
    return read_text(_engine, image_path)


def worker_pid() -> int:
    return os.getpid()


class OcrPool:
    def __init__(self, workers: int, threads: int, model_dir: Path):
        self.workers = workers
        self.threads = threads
        self.model_dir = model_dir
        self._executor: ProcessPoolExecutor | None = None
        self.ready = False

    def _create(self) -> ProcessPoolExecutor:
        return ProcessPoolExecutor(
            max_workers=self.workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=init_worker,
            initargs=(str(self.model_dir), self.threads),
        )

    async def start(self) -> set[int]:
        """Start every worker and wait until each has loaded its models. Returns their PIDs."""
        self.ready = False
        self._executor = self._create()
        loop = asyncio.get_running_loop()
        # A worker is not idle until its initializer finishes, so these tasks start one worker each.
        pids = await asyncio.gather(
            *(loop.run_in_executor(self._executor, worker_pid) for _ in range(self.workers))
        )
        self.ready = True
        return set(pids)

    async def restart(self) -> None:
        self.shutdown()
        await self.start()

    def submit(self, image_path: str) -> asyncio.Future[tuple[str, float]]:
        assert self._executor is not None, "the pool is not started"
        return asyncio.get_running_loop().run_in_executor(self._executor, ocr_page, image_path)

    def shutdown(self) -> None:
        self.ready = False
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    def worker_pids(self) -> list[int]:
        """PIDs of the live worker processes (for tests)."""
        if self._executor is None:
            return []
        return list(getattr(self._executor, "_processes", {}))
