"""A fake Tavily: `/search` and `/extract` answered from a fixed list of pages, never the web.

Run it with `python -m tests.fake_tavily --port <port> --pages <file>`, or start it in-process with
`run_in_thread()` (the pytest fixtures do). It listens on 127.0.0.1 only.

Pages are a JSON list of `{"url", "title", "content"}`:

- `POST /search` returns, in list order, up to `max_results` pages whose title or content holds
  a word of the query (case-insensitive), as `{"results": [{title, url, content, score}]}`.
- `POST /extract` returns `{"results": [{url, raw_content}], "failed_results": [{url, error}]}`:
  each URL that is a page's URL is a result, and any other URL is a failed result.

Both need an `Authorization: Bearer <key>` header, as Tavily does, and answer 401 without one.
`GET /__requests` returns every request received (`{path, authorization, body}`), and
`POST /__reset` clears them. In-process, tests can also make it fail (`fail_status`) or answer
late (`delay_seconds`).
"""

import argparse
import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.serve import LOOP_FACTORY, run_in_loop

HOST = "127.0.0.1"
DEFAULT_MAX_RESULTS = 5


def check_pages(pages: Any) -> list[dict[str, str]]:
    if not isinstance(pages, list) or not all(
        isinstance(page, dict)
        and all(isinstance(page.get(k), str) for k in ("url", "title", "content"))
        for page in pages
    ):
        raise ValueError("pages are a JSON list of {url, title, content} strings")
    return pages


def matches(page: dict[str, str], query: str) -> bool:
    haystack = f"{page['title']}\n{page['content']}".lower()
    return any(word in haystack for word in query.lower().split())


class FakeState:
    def __init__(self, pages: list[dict[str, str]] | None = None) -> None:
        self.pages: list[dict[str, str]] = pages or []
        self.requests: list[dict[str, Any]] = []
        self.fail_status: int | None = None  # answer every search or extract with this status
        self.delay_seconds = 0.0  # wait this long before answering

    def reset(self) -> None:
        self.pages = []
        self.requests = []
        self.fail_status = None
        self.delay_seconds = 0.0


def create_app(pages: list[dict[str, str]] | None = None) -> FastAPI:
    app = FastAPI(title="TaskMaster fake Tavily")
    state = FakeState(check_pages(pages or []))
    app.state.fake = state

    async def receive(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
        """Record the request, then return its body, or the error to answer with."""
        try:
            body = await request.json()
        except ValueError:
            body = None
        authorization = request.headers.get("authorization", "")
        state.requests.append(
            {"path": request.url.path, "authorization": authorization, "body": body}
        )
        if state.delay_seconds:
            await asyncio.sleep(state.delay_seconds)
        if state.fail_status is not None:
            return None, JSONResponse({"detail": {"error": "failing"}}, state.fail_status)
        if not authorization.startswith("Bearer ") or not authorization[7:].strip():
            return None, JSONResponse({"detail": {"error": "Unauthorized"}}, 401)
        if not isinstance(body, dict):
            return None, JSONResponse({"detail": {"error": "body is not a JSON object"}}, 400)
        return body, None

    @app.post("/search")
    async def search(request: Request):
        body, error = await receive(request)
        if error is not None or body is None:
            return error
        query = body.get("query")
        if not isinstance(query, str) or not query:
            return JSONResponse({"detail": {"error": "query is required"}}, 400)
        limit = body.get("max_results", DEFAULT_MAX_RESULTS)
        found = [page for page in state.pages if matches(page, query)][: int(limit)]
        return {
            "query": query,
            "answer": None,
            "images": [],
            "results": [
                {"title": p["title"], "url": p["url"], "content": p["content"], "score": 0.5}
                for p in found
            ],
            "response_time": 0.0,
        }

    @app.post("/extract")
    async def extract(request: Request):
        body, error = await receive(request)
        if error is not None or body is None:
            return error
        urls = body.get("urls")
        if isinstance(urls, str):
            urls = [urls]
        if not isinstance(urls, list) or not urls:
            return JSONResponse({"detail": {"error": "urls is required"}}, 400)
        by_url = {page["url"]: page for page in state.pages}
        results = []
        failed = []
        for url in urls:
            page = by_url.get(url)
            if page is None:
                failed.append({"url": url, "error": "Failed to fetch url"})
            else:
                results.append({"url": url, "raw_content": page["content"], "images": []})
        return {"results": results, "failed_results": failed, "response_time": 0.0}

    @app.get("/__requests")
    async def requests_so_far() -> list[dict[str, Any]]:
        return state.requests

    @app.post("/__reset")
    async def reset() -> dict[str, int]:
        state.requests = []
        return {"count": 0}

    return app


class FakeTavily:
    """The fake running in a background thread of this process, on a free port."""

    def __init__(self, pages: list[dict[str, str]] | None = None) -> None:
        self.app = create_app(pages)
        self.state: FakeState = self.app.state.fake
        config = uvicorn.Config(self.app, host=HOST, port=0, log_level="warning")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self._run, name="fake-tavily", daemon=True)
        self.url = ""

    def _run(self) -> None:
        with asyncio.Runner(loop_factory=LOOP_FACTORY) as runner:  # the services' loop (G12)
            runner.run(self.server.serve())

    def start(self) -> FakeTavily:
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if not self.thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("the fake Tavily did not start")
            time.sleep(0.01)
        port = self.server.servers[0].sockets[0].getsockname()[1]
        self.url = f"http://{HOST}:{port}"
        return self

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)

    @property
    def base_url(self) -> str:
        """The value for TAVILY_BASE_URL."""
        return self.url

    def set_pages(self, pages: list[dict[str, str]]) -> None:
        self.state.pages = check_pages(pages)

    @property
    def requests(self) -> list[dict[str, Any]]:
        return list(self.state.requests)

    def paths(self) -> list[str]:
        return [request["path"] for request in self.state.requests]

    def reset(self) -> None:
        """No pages, no requests, and no failure."""
        self.state.reset()


def run_in_thread(pages: list[dict[str, str]] | None = None) -> FakeTavily:
    return FakeTavily(pages).start()


def main() -> None:
    parser = argparse.ArgumentParser(description="TaskMaster fake Tavily")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--pages", type=Path, help="a JSON file holding a list of pages")
    args = parser.parse_args()
    pages = check_pages(json.loads(args.pages.read_text("utf-8"))) if args.pages else []
    config = uvicorn.Config(create_app(pages), host=HOST, port=args.port, log_level="info")
    run_in_loop(uvicorn.Server(config).serve())


if __name__ == "__main__":
    main()
