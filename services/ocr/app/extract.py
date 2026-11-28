"""Turns one document into page images, hands them to the OCR workers and returns the text."""

import asyncio
from collections.abc import Callable
from concurrent.futures import BrokenExecutor, ThreadPoolExecutor
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image

from app.config import Settings
from app.convert import SPREADSHEETS, WORD_AND_SLIDES, ExtractError, to_pdf
from app.pool import OcrPool

MAX_UPLOAD_BYTES = 26214400
MAX_PAGES = 200
RENDER_SCALE = 200 / 72  # 200 DPI
PDF_TYPES = {"pdf"}
IMAGE_TYPES = {"png", "jpg", "jpeg", "tif", "tiff"}
SUPPORTED = PDF_TYPES | WORD_AND_SLIDES | SPREADSHEETS | IMAGE_TYPES

# Tests set this to watch the request's temporary folder after every page render.
render_hook: Callable[[Path], None] | None = None


def extension_of(filename: str) -> str:
    return Path(filename.replace("\\", "/")).suffix.lower().lstrip(".")


class PageSource:
    """Pages of one document. Every method runs on one dedicated thread, because pypdfium2 is not
    thread-safe."""

    count = 0

    def render(self, index: int, workdir: Path) -> tuple[Path, bool]:
        """Return the image for page index (0-based), and whether it is a file to delete."""
        raise NotImplementedError

    def close(self) -> None:
        pass


class PdfPages(PageSource):
    def __init__(self, path: Path):
        try:
            self.pdf = pdfium.PdfDocument(path)
        except pdfium.PdfiumError:
            raise ExtractError(422, "conversion_failed", "This PDF could not be read") from None
        self.count = len(self.pdf)

    def render(self, index: int, workdir: Path) -> tuple[Path, bool]:
        page = self.pdf[index]
        try:
            # pypdfium2's stubs say int, but a float scale (200 / 72) is what it accepts.
            bitmap = page.render(scale=RENDER_SCALE)  # pyright: ignore[reportArgumentType]
            image = bitmap.to_pil().convert("RGB")
        finally:
            page.close()
        target = workdir / f"page-{index + 1}.png"
        image.save(target)
        image.close()
        return target, True

    def close(self) -> None:
        self.pdf.close()


class ImagePages(PageSource):
    def __init__(self, path: Path):
        self.path = path
        try:
            with Image.open(path) as image:
                self.frames = getattr(image, "n_frames", 1)
        except (OSError, Image.DecompressionBombError):
            raise ExtractError(422, "conversion_failed", "This image could not be read") from None
        self.count = self.frames

    def render(self, index: int, workdir: Path) -> tuple[Path, bool]:
        if self.frames == 1:
            return self.path, False  # used as it is
        with Image.open(self.path) as image:
            image.seek(index)
            frame = image.convert("RGB")
        target = workdir / f"page-{index + 1}.png"
        frame.save(target)
        frame.close()
        return target, True


async def extract(
    settings: Settings, pool: OcrPool, source: Path, extension: str, workdir: Path
) -> list[dict]:
    """Return [{page, text, confidence}] in page order. source lives inside workdir."""
    if extension in WORD_AND_SLIDES or extension in SPREADSHEETS:
        source = await to_pdf(settings, source, extension, workdir)
        extension = "pdf"

    loop = asyncio.get_running_loop()
    renderer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="render")
    pages: PageSource | None = None
    pending: dict[asyncio.Future, tuple[int, Path | None]] = {}
    results: dict[int, dict] = {}

    async def collect() -> None:
        done, _ = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        for future in done:
            number, image = pending.pop(future)
            if image is not None:
                image.unlink(missing_ok=True)
            try:
                text, confidence = future.result()
            except BrokenExecutor:
                await pool.restart()
                raise ExtractError(500, "ocr_failed", "An OCR worker stopped") from None
            except Exception:
                raise ExtractError(500, "ocr_failed", "OCR failed on a page") from None
            results[number] = {"page": number, "text": text, "confidence": confidence}

    try:
        opener = PdfPages if extension in PDF_TYPES else ImagePages
        opened: PageSource = await loop.run_in_executor(renderer, opener, source)
        pages = opened
        if opened.count > MAX_PAGES:
            raise ExtractError(422, "too_many_pages", f"More than {MAX_PAGES} pages")
        in_flight = settings.ocr_workers * 2
        for index in range(opened.count):
            while len(pending) >= in_flight:
                await collect()
            image, delete = await loop.run_in_executor(renderer, opened.render, index, workdir)
            if render_hook is not None:
                render_hook(workdir)
            try:
                future = pool.submit(str(image))
            except BrokenExecutor:
                await pool.restart()
                raise ExtractError(500, "ocr_failed", "An OCR worker stopped") from None
            pending[future] = (index + 1, image if delete else None)
        while pending:
            await collect()
    finally:
        for future in pending:
            if not future.cancel() and future.done():
                future.exception()  # mark a failure as seen, so asyncio does not log it again
        if pages is not None:
            await loop.run_in_executor(renderer, pages.close)
        renderer.shutdown()
    return [results[number] for number in sorted(results)]
