import asyncio
import json
import os
from dataclasses import dataclass
from pathlib import Path

import pytest
import pytest_asyncio
from pydantic_settings import BaseSettings, SettingsConfigDict

# Set before the app is imported: the process environment wins over .env.
TOKEN = "t" * 64
os.environ["INTERNAL_TOKEN"] = TOKEN
os.environ["DATABASE_URL"] = "postgres://nobody:unused@127.0.0.1:5432/unused"

PORT = 8000


@dataclass
class Reply:
    status: int
    body: bytes

    def json(self):
        return json.loads(self.body)


async def call(app, path: str, *, host: str | None = f"127.0.0.1:{PORT}", token: str | None = None):
    """Send one GET request straight to an ASGI app and collect the reply."""
    headers = []
    if host is not None:
        headers.append((b"host", host.encode()))
    if token is not None:
        headers.append((b"x-internal-token", token.encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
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
            return {"type": "http.request", "body": b"", "more_body": False}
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


@pytest.fixture
def app():
    from app.main import app

    return app


# --- Postgres fixtures for the job worker and event tests ---------------------------------


def pytest_asyncio_loop_factories(config, item):
    """Run async tests on a selector loop, as the server does (G12): psycopg rejects Windows'
    default loop."""
    return {"selector": asyncio.SelectorEventLoop}


class _TestEnv(BaseSettings):
    """TEST_DATABASE_URL, from the process environment or the repository's .env."""

    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[3] / ".env", extra="ignore"
    )
    test_database_url: str = ""


TEST_DATABASE_URL = _TestEnv().test_database_url


@pytest.fixture(scope="session")
def _stub_server():
    """The stub LLM, started once in this process on a free port."""
    from tests.stub_llm import run_in_thread

    server = run_in_thread()
    yield server
    server.stop()


@pytest.fixture
def stub_llm(_stub_server):
    """The stub LLM with an empty script and a request count of 0. Use `.set_script(rules)`."""
    _stub_server.reset()
    return _stub_server


@pytest.fixture(scope="session")
def _fake_tavily_server():
    """The fake Tavily, started once in this process on a free port."""
    from tests.fake_tavily import run_in_thread

    server = run_in_thread()
    yield server
    server.stop()


@pytest.fixture
def fake_tavily(_fake_tavily_server):
    """The fake Tavily with no pages, no requests and no failure. Use `.set_pages(pages)`."""
    _fake_tavily_server.reset()
    return _fake_tavily_server


@pytest.fixture
def settings(stub_llm, fake_tavily):
    """Short timeouts, so the worker tests run in seconds. The LLM and Tavily are fakes."""
    from app.config import Settings

    return Settings(
        database_url=TEST_DATABASE_URL,
        internal_token=TOKEN,
        llm_base_url=stub_llm.base_url,
        llm_api_key="stub",
        llm_model="stub",
        tavily_api_key="fake",
        tavily_base_url=fake_tavily.base_url,
        web_timeout_seconds=5,
        job_poll_seconds=0.2,
        job_lock_seconds=1,
        job_heartbeat_seconds=0.3,
        job_max_attempts=3,
    )


@pytest.fixture
def registry():
    """An empty handler registry, and the default failure hooks, restored afterwards."""
    from app import jobs

    handlers, hooks = dict(jobs.HANDLERS), dict(jobs.FAILURE_HOOKS)
    jobs.HANDLERS.clear()
    yield jobs
    jobs.HANDLERS.clear()
    jobs.HANDLERS.update(handlers)
    jobs.FAILURE_HOOKS.clear()
    jobs.FAILURE_HOOKS.update(hooks)


@pytest_asyncio.fixture
async def db():
    """A Database on the test database, emptied first. Refuses any other database."""
    from app.db import Database

    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    assert TEST_DATABASE_URL.rsplit("/", 1)[-1].split("?")[0].endswith("_test")
    database = Database(TEST_DATABASE_URL)
    await database.open()
    async with database.connection() as conn:
        await conn.execute("DELETE FROM workspaces")  # cascades to jobs, runs and events
    yield database
    await database.close()


async def make_workspace(db) -> str:
    async with db.connection() as conn:
        cur = await conn.execute("INSERT INTO workspaces (name) VALUES ('test') RETURNING id")
        return (await cur.fetchone())["id"]


async def make_run(db, workspace_id) -> str:
    async with db.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO threads (workspace_id) VALUES (%s) RETURNING id", (workspace_id,)
        )
        thread_id = (await cur.fetchone())["id"]
        cur = await conn.execute(
            "INSERT INTO runs (workspace_id, thread_id, status) VALUES (%s, %s, 'running')"
            " RETURNING id",
            (workspace_id, thread_id),
        )
        return (await cur.fetchone())["id"]


async def make_job(db, workspace_id, kind="ingest", payload=None, *, notify=False) -> int:
    from psycopg.types.json import Jsonb

    async with db.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO jobs (workspace_id, kind, payload) VALUES (%s, %s, %s) RETURNING id",
            (workspace_id, kind, Jsonb(payload or {})),
        )
        job_id = (await cur.fetchone())["id"]
        if notify:
            await conn.execute("NOTIFY jobs")
        return job_id


async def get_job(db, job_id) -> dict:
    async with db.connection() as conn:
        cur = await conn.execute("SELECT * FROM jobs WHERE id = %s", (job_id,))
        return await cur.fetchone()


async def get_events(db, run_id) -> list[dict]:
    async with db.connection() as conn:
        cur = await conn.execute(
            "SELECT seq, type, data FROM run_events WHERE run_id = %s ORDER BY seq", (run_id,)
        )
        return await cur.fetchall()


async def wait_until(predicate, timeout=10.0, step=0.05):
    """Poll an async predicate until it is truthy, or fail after `timeout` seconds."""
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        value = await predicate()
        if value:
            return value
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(step)
