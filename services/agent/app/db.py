"""Postgres access for the agent: one connection pool, and one connection that only listens.

The pool is for queries. The `LISTEN` connection is separate because a pooled connection is
handed back after every use, and a notification arrives at any time. Every `NOTIFY jobs` wakes
every subscriber (the worker lanes).
"""

import asyncio
import contextlib
import logging
from typing import LiteralString

from pgvector.psycopg import register_vector_async
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

log = logging.getLogger("taskmaster.agent.db")

RECONNECT_SECONDS = 1.0


async def _configure(conn: AsyncConnection[DictRow]) -> None:
    await register_vector_async(conn)


class Database:
    def __init__(self, url: str, *, min_size: int = 2, max_size: int = 10) -> None:
        self.url = url
        self.pool: AsyncConnectionPool[AsyncConnection[DictRow]] = AsyncConnectionPool(
            url,
            min_size=min_size,
            max_size=max_size,
            open=False,
            configure=_configure,
            kwargs={"row_factory": dict_row},
        )
        self._subscribers: set[asyncio.Event] = set()
        self._listener: asyncio.Task | None = None

    async def open(self) -> None:
        """Open the pool, and start listening. When this returns, `LISTEN jobs` is in effect."""
        await self.pool.open(wait=True)
        conn = None
        try:
            conn = await self._listen_connection()
        except Exception:
            log.exception("could not start LISTEN; the poll keeps the workers going")
        self._listener = asyncio.create_task(self._listen_loop(conn), name="db-listener")

    async def close(self) -> None:
        if self._listener is not None:
            self._listener.cancel()
            await asyncio.gather(self._listener, return_exceptions=True)
            self._listener = None
        await self.pool.close()

    def connection(self) -> contextlib.AbstractAsyncContextManager[AsyncConnection[DictRow]]:
        """`async with db.connection() as conn:` commits on exit, rolls back on an error."""
        return self.pool.connection()

    @contextlib.contextmanager
    def subscribe(self):
        """Yield an event that is set on every `NOTIFY jobs` (and after a reconnect)."""
        event = asyncio.Event()
        self._subscribers.add(event)
        try:
            yield event
        finally:
            self._subscribers.discard(event)

    def _wake(self) -> None:
        for event in self._subscribers:
            event.set()

    async def _listen_connection(self) -> AsyncConnection:
        conn = await AsyncConnection.connect(self.url, autocommit=True)
        try:
            await conn.execute("LISTEN jobs")
        except BaseException:
            await conn.close()
            raise
        return conn

    async def _listen_loop(self, conn: AsyncConnection | None) -> None:
        while True:
            try:
                if conn is None:
                    conn = await self._listen_connection()
                    self._wake()  # a notification may have been missed while disconnected
                async for _ in conn.notifies():
                    self._wake()
            except asyncio.CancelledError:
                if conn is not None:
                    await conn.close()
                raise
            except Exception:
                log.exception("LISTEN connection failed; reconnecting")
            if conn is not None:
                with contextlib.suppress(Exception):
                    await conn.close()
                conn = None
            await asyncio.sleep(RECONNECT_SECONDS)


async def fetch_all(
    conn: AsyncConnection[DictRow], query: LiteralString, params=None
) -> list[DictRow]:
    cur = await conn.execute(query, params)
    return await cur.fetchall()


async def fetch_one(
    conn: AsyncConnection[DictRow], query: LiteralString, params=None
) -> DictRow | None:
    cur = await conn.execute(query, params)
    return await cur.fetchone()
