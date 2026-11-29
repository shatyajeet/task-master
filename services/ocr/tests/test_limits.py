import io
import subprocess
import time

import pypdfium2 as pdfium
import pytest
from conftest import TOKEN, document, post_extract

pytestmark = pytest.mark.asyncio(loop_scope="session")


def blank_pdf(pages: int) -> bytes:
    pdf = pdfium.PdfDocument.new()
    for _ in range(pages):
        pdf.new_page(595, 842)
    buffer = io.BytesIO()
    pdf.save(buffer)
    pdf.close()
    return buffer.getvalue()


def soffice_pids() -> set[str]:
    """PIDs of every LibreOffice process (soffice.exe and soffice.bin) running now."""
    out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True).stdout
    rows = [line.split('","') for line in out.splitlines() if line.lower().startswith('"soffice')]
    return {row[1] for row in rows}


async def test_201_pages_is_too_many(ocr_app):
    reply = await post_extract(ocr_app, "long.pdf", blank_pdf(201))
    assert reply.status == 422
    assert reply.json()["error"] == "too_many_pages"


async def test_an_exe_is_unsupported(ocr_app):
    reply = await post_extract(ocr_app, "setup.exe", b"MZ")
    assert reply.status == 415
    assert reply.json()["error"] == "unsupported_type"


async def test_a_file_over_25_mb_is_too_large(ocr_app):
    reply = await post_extract(ocr_app, "big.pdf", b"\0" * 26214401)
    assert reply.status == 413
    assert reply.json()["error"] == "too_large"
    # Exactly at the limit is not rejected for its size (it fails later, being no PDF).
    at_limit = await post_extract(ocr_app, "big.pdf", b"\0" * 26214400)
    assert at_limit.status == 422


async def test_a_slow_conversion_times_out_and_leaves_no_libreoffice():
    from app.config import Settings
    from app.main import create_app

    before = soffice_pids()  # LibreOffice windows the user has open are not ours
    # A one-worker pool is enough: the conversion is killed before any page is rendered.
    service = create_app(Settings(internal_token=TOKEN, ocr_workers=1, ocr_timeout_seconds=0.001))
    async with service.router.lifespan_context(service):
        for name in ("project-kestrel.docx", "budget.xlsx"):
            reply = await post_extract(service, name, document(name))
            assert reply.status == 504, (name, reply.body)
            assert reply.json()["error"] == "timeout"
    deadline = time.monotonic() + 10
    while soffice_pids() - before and time.monotonic() < deadline:
        time.sleep(0.5)
    assert soffice_pids() - before == set()
