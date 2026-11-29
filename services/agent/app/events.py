"""Run events: appended to `run_events` and announced with `NOTIFY run_events`.

Fastify listens for the notification and forwards new rows as SSE (see contracts.md, Run events).
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

log = logging.getLogger("taskmaster.agent.events")

TEXT_FLUSH_SECONDS = 0.1

_APPEND = """
INSERT INTO run_events (workspace_id, run_id, seq, type, data)
VALUES (%(wid)s, %(rid)s,
        COALESCE((SELECT max(seq) FROM run_events WHERE run_id = %(rid)s), 0) + 1,
        %(type)s, %(data)s)
RETURNING seq
"""


async def append(
    conn: AsyncConnection[DictRow], workspace_id, run_id, type: str, data: dict
) -> int:
    """Insert the run's next event and notify, in the caller's transaction. Returns its seq.

    Appends to one run are serialised by a transaction-level advisory lock on the run, so
    concurrent callers get seq 1, 2, 3 ... with no gaps and no duplicates. The lock is held until
    the caller's transaction ends, so callers should commit soon after appending.
    `pg_notify` is `NOTIFY` with a parameter, since `NOTIFY` itself cannot take one.
    """
    run_key = str(run_id)
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (run_key,))
    cur = await conn.execute(
        _APPEND, {"wid": workspace_id, "rid": run_id, "type": type, "data": Jsonb(data)}
    )
    row = await cur.fetchone()
    assert row is not None  # INSERT ... RETURNING always returns its row
    seq = row["seq"]
    await conn.execute("SELECT pg_notify('run_events', %s)", (f"{run_key}:{seq}",))
    return seq


class TextBuffer:
    """Collects text deltas and emits them as one `text` event every 100 ms.

    `emit(text)` stores one event. A timer starts at the first delta after a flush. Call
    `flush()` before appending any other event, so the text comes first, and once more at the end.
    """

    def __init__(
        self,
        emit: Callable[[str], Awaitable[None]],
        interval: float = TEXT_FLUSH_SECONDS,
    ) -> None:
        self._emit = emit
        self._interval = interval
        self._parts: list[str] = []
        self._timer: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    async def add(self, delta: str) -> None:
        if not delta:
            return
        self._parts.append(delta)
        if self._timer is None:
            self._timer = asyncio.create_task(self._flush_later())

    async def flush(self) -> None:
        timer, self._timer = self._timer, None
        if timer is not None:
            timer.cancel()
            await asyncio.gather(timer, return_exceptions=True)
        await self._emit_pending()

    async def _flush_later(self) -> None:
        await asyncio.sleep(self._interval)
        self._timer = None  # no await since the sleep: flush() cannot cancel us from here on
        try:
            await self._emit_pending()
        except Exception:
            log.exception("could not store buffered text; it is kept for the next flush")

    async def _emit_pending(self) -> None:
        async with self._lock:
            if not self._parts:
                return
            text = "".join(self._parts)
            self._parts.clear()
            try:
                await self._emit(text)
            except BaseException:
                self._parts.insert(0, text)
                raise
