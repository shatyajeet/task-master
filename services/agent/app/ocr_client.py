"""Calls the OCR service: `POST {OCR_URL}/extract` with the file and its name."""

from pathlib import Path
from typing import Any

import httpx

from app.config import Settings

OCR_TIMEOUT_SECONDS = 1800  # a 200-page document takes about 12 minutes
RETRYABLE_CODES = {"ocr_failed"}  # the service has already restarted its worker pool


class OcrError(Exception):
    """The OCR service refused or failed. `retryable` errors are worth another attempt."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"OCR {status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.retryable = code in RETRYABLE_CODES or (status >= 500 and code != "timeout")


async def extract(
    settings: Settings,
    path: Path,
    filename: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    """Pages `[{page, text, confidence}]` of the file, in page order. Raises OcrError."""
    content = path.read_bytes()
    async with httpx.AsyncClient(
        base_url=settings.ocr_url,
        timeout=OCR_TIMEOUT_SECONDS,
        transport=transport,
        headers={"X-Internal-Token": settings.internal_token},
    ) as client:
        response = await client.post(
            "/extract", files={"file": (filename, content)}, data={"filename": filename}
        )
    if response.status_code != 200:
        try:
            body = response.json()
            code, message = str(body["error"]), str(body["message"])
        except ValueError, KeyError, TypeError:
            code, message = "unknown", response.text[:200]
        raise OcrError(response.status_code, code, message)
    return response.json()["pages"]
