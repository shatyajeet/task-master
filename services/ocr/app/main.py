"""The OCR service: POST /extract turns a document into text, page by page."""

import asyncio
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.config import PORT, Settings, get_settings
from app.convert import ExtractError
from app.extract import MAX_UPLOAD_BYTES, SUPPORTED, extension_of, extract
from app.pool import OcrPool
from app.security import SecurityMiddleware


def error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": code, "message": message}, status_code=status)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # The server accepts no request until every worker has loaded its models.
        pool = OcrPool(
            settings.ocr_workers, settings.ocr_threads_per_worker, settings.model_cache_dir
        )
        app.state.pool = pool
        # One lock covers a whole /extract request: a LibreOffice profile cannot be shared,
        # and a second document would take workers from the first.
        app.state.lock = asyncio.Lock()
        await pool.start()
        try:
            yield
        finally:
            pool.shutdown()

    app = FastAPI(title="TaskMaster OCR", lifespan=lifespan)

    @app.exception_handler(ExtractError)
    async def extract_error(_: Request, error: ExtractError) -> JSONResponse:
        return error_response(error.status, error.code, error.message)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, __: RequestValidationError) -> JSONResponse:
        return error_response(400, "bad_request", "Send multipart fields `file` and `filename`")

    @app.get("/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/extract")
    async def extract_route(
        request: Request,
        file: Annotated[UploadFile, File()],
        filename: Annotated[str | None, Form()] = None,
    ) -> dict:
        extension = extension_of(filename or file.filename or "")
        if extension not in SUPPORTED:
            raise ExtractError(415, "unsupported_type", f"Cannot read .{extension or '?'} files")
        if (file.size or 0) > MAX_UPLOAD_BYTES:
            raise ExtractError(413, "too_large", "The file is larger than 25 MB")
        async with request.app.state.lock:
            workdir = Path(tempfile.mkdtemp(prefix="taskmaster-ocr-"))
            try:
                source = workdir / f"source.{extension}"
                await asyncio.to_thread(_save, file, source)
                pages = await extract(settings, request.app.state.pool, source, extension, workdir)
            finally:
                shutil.rmtree(workdir, ignore_errors=True)
        return {"pages": pages}

    app.add_middleware(SecurityMiddleware, port=PORT, token=settings.internal_token)
    return app


def _save(upload: UploadFile, target: Path) -> None:
    with target.open("wb") as out:
        shutil.copyfileobj(upload.file, out)


app = create_app()
