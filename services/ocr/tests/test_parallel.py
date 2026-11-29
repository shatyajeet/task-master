import asyncio
import io
import os
import signal
from collections import Counter

import pypdfium2 as pdfium
import pytest
from conftest import DOCUMENTS, TOKEN, post_extract

import app.extract as extract_module

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.fixture(scope="module")
def six_pages() -> bytes:
    """A 6-page PDF: contract.pdf and invoice-scan.png, three times each, alternating."""
    from PIL import Image

    contract = pdfium.PdfDocument(DOCUMENTS / "contract.pdf")
    # pypdfium2's stubs say int, but a float scale (200 / 72) is what it accepts.
    first = contract[0].render(scale=200 / 72).to_pil().convert("RGB")  # pyright: ignore[reportArgumentType]
    contract.close()
    invoice = Image.open(DOCUMENTS / "invoice-scan.png").convert("RGB")
    pages = [first, invoice] * 3
    buffer = io.BytesIO()
    pages[0].save(buffer, "PDF", save_all=True, append_images=pages[1:], resolution=200)
    return buffer.getvalue()


async def test_two_workers_give_the_same_reply_as_one(ocr_app, six_pages):
    from app.config import Settings
    from app.main import create_app

    two = await post_extract(ocr_app, "six.pdf", six_pages)
    assert two.status == 200, two.body
    assert [page["page"] for page in two.json()["pages"]] == [1, 2, 3, 4, 5, 6]

    one_worker = create_app(Settings(internal_token=TOKEN, ocr_workers=1, ocr_threads_per_worker=4))
    async with one_worker.router.lifespan_context(one_worker):
        one = await post_extract(one_worker, "six.pdf", six_pages)
    assert one.status == 200, one.body
    assert one.json() == two.json()  # every text and confidence, exactly


async def test_never_more_than_four_page_images_at_once(ocr_app, six_pages, monkeypatch):
    counts = []
    monkeypatch.setattr(
        extract_module,
        "render_hook",
        lambda workdir: counts.append(len(list(workdir.glob("page-*.png")))),
    )
    reply = await post_extract(ocr_app, "six.pdf", six_pages)
    assert reply.status == 200, reply.body
    assert len(counts) == 6  # sampled after every render
    assert max(counts) <= 4, counts


async def test_two_requests_at_once_run_one_after_the_other(ocr_app, six_pages, monkeypatch):
    renders = []
    monkeypatch.setattr(extract_module, "render_hook", lambda workdir: renders.append(workdir.name))
    first, second = await asyncio.gather(
        post_extract(ocr_app, "six.pdf", six_pages), post_extract(ocr_app, "six.pdf", six_pages)
    )
    assert first.status == second.status == 200
    assert first.json() == second.json()
    assert len(renders) == 12
    # Each request's renders form one unbroken run: the second starts after the first finishes.
    assert renders[:6] == [renders[0]] * 6
    assert renders[6:] == [renders[6]] * 6
    assert renders[0] != renders[6]
    assert Counter(renders).most_common(1)[0][1] == 6


async def test_a_killed_worker_gives_ocr_failed_and_the_next_request_works(
    ocr_app, six_pages, monkeypatch
):
    pool = ocr_app.state.pool
    seen = []

    def kill_one_worker(workdir):
        seen.append(workdir)
        if len(seen) == 2:
            os.kill(pool.worker_pids()[0], signal.SIGTERM)

    monkeypatch.setattr(extract_module, "render_hook", kill_one_worker)
    failed = await post_extract(ocr_app, "six.pdf", six_pages)
    assert failed.status == 500, failed.body
    assert failed.json()["error"] == "ocr_failed"

    monkeypatch.setattr(extract_module, "render_hook", None)
    assert len(pool.worker_pids()) == 2
    healthy = await post_extract(ocr_app, "six.pdf", six_pages)
    assert healthy.status == 200, healthy.body
    assert len(healthy.json()["pages"]) == 6
