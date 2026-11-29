import json
import os
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest
import pytest_asyncio

# Set before the app is imported: the process environment wins over .env.
TOKEN = "t" * 64
os.environ["INTERNAL_TOKEN"] = TOKEN

PORT = 8001
DOCUMENTS = Path(__file__).resolve().parents[3] / "evals" / "documents"


@dataclass
class Reply:
    status: int
    body: bytes

    def json(self):
        return json.loads(self.body)


async def _send_request(app, method: str, path: str, headers: list, body: bytes) -> Reply:
    """Send one request straight to an ASGI app and collect the reply."""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", PORT),
    }
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    status = 0
    chunks = []

    async def send(message):
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    return Reply(status, b"".join(chunks))


async def call(app, path: str, *, host: str | None = f"127.0.0.1:{PORT}", token: str | None = None):
    """Send one GET request straight to an ASGI app and collect the reply."""
    headers = []
    if host is not None:
        headers.append((b"host", host.encode()))
    if token is not None:
        headers.append((b"x-internal-token", token.encode()))
    return await _send_request(app, "GET", path, headers, b"")


async def post_extract(app, filename: str, data: bytes, *, token: str | None = TOKEN) -> Reply:
    """POST /extract with a multipart body: the field `filename`, then the field `file`."""
    boundary = uuid.uuid4().hex
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="filename"\r\n\r\n{filename}\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="upload.bin"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    )
    body = head.encode() + data + f"\r\n--{boundary}--\r\n".encode()
    headers = [
        (b"host", f"127.0.0.1:{PORT}".encode()),
        (b"content-type", f"multipart/form-data; boundary={boundary}".encode()),
        (b"content-length", str(len(body)).encode()),
    ]
    if token is not None:
        headers.append((b"x-internal-token", token.encode()))
    return await _send_request(app, "POST", "/extract", headers, body)


def document(name: str) -> bytes:
    return (DOCUMENTS / name).read_bytes()


def truth(name: str) -> str:
    return (DOCUMENTS / "truth" / name).read_text(encoding="utf-8")


def normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def levenshtein(a: str, b: str) -> int:
    previous = list(range(len(b) + 1))
    for i, char_a in enumerate(a, 1):
        current = [i]
        for j, char_b in enumerate(b, 1):
            cost = previous[j - 1] + (char_a != char_b)
            current.append(min(previous[j] + 1, current[j - 1] + 1, cost))
        previous = current
    return previous[-1]


def accuracy(ocr_text: str, truth_text: str) -> float:
    """1 - Levenshtein(norm(ocr), norm(truth)) / len(norm(truth))."""
    expected = normalize(truth_text)
    return 1 - levenshtein(normalize(ocr_text), expected) / len(expected)


def joined(reply: Reply) -> str:
    return "\n".join(page["text"] for page in reply.json()["pages"])


@pytest.fixture
def app():
    from app.main import app

    return app


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def ocr_app():
    """The service with 2 workers and its lifespan running, shared by every test that needs OCR."""
    from app.config import Settings
    from app.main import create_app

    service = create_app(Settings(internal_token=TOKEN, ocr_workers=2, ocr_threads_per_worker=4))
    async with service.router.lifespan_context(service):
        yield service
