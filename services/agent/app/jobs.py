"""The Postgres job queue: claim, heartbeat, complete, fail, and the handler registry.

A job is leased to one worker through `locked_until`. A worker that dies simply stops sending
heartbeats, and once the lease passes, any lane can claim the job again.
"""

import logging
from collections.abc import Awaitable, Callable, Sequence

from psycopg import AsyncConnection
from psycopg.rows import DictRow

from app import events
from app.config import Settings
from app.db import Database, fetch_one

log = logging.getLogger("taskmaster.agent.jobs")

Job = DictRow
# A handler does the work for one claimed job; raising means the attempt failed.
Handler = Callable[[Database, Job], Awaitable[None]]
# A failure hook runs once, in the transaction that marks the job `failed`.
FailureHook = Callable[[AsyncConnection[DictRow], Job, str], Awaitable[None]]

HANDLERS: dict[str, Handler] = {}
FAILURE_HOOKS: dict[str, FailureHook] = {}

RETRY_DELAY_SECONDS = 10  # a failed job waits this long times its attempts
ERROR_LIMIT = 2000
ABANDONED = "abandoned"

CLAIM = """
UPDATE jobs SET status='running', attempts=attempts+1, locked_until=now()+make_interval(secs=>%(lock)s)
WHERE id = (SELECT id FROM jobs
            WHERE kind = ANY(%(kinds)s)
              AND ((status='queued' AND (locked_until IS NULL OR locked_until < now()))
                   OR (status='running' AND locked_until < now()))
            ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1)
RETURNING *;
"""  # noqa: E501


def register_handler(kind: str, handler: Handler) -> None:
    HANDLERS[kind] = handler


def register_failure_hook(kind: str, hook: FailureHook) -> None:
    FAILURE_HOOKS[kind] = hook


async def fail_document(conn: AsyncConnection[DictRow], job: Job, error: str) -> None:
    """Failure hook for `ingest`: the document becomes `failed`. A deleted document is fine."""
    await conn.execute(
        "UPDATE documents SET status='failed', error=%s"
        " WHERE id=%s AND status IN ('queued','processing')",
        (error, job["payload"]["document_id"]),
    )


async def fail_run(conn: AsyncConnection[DictRow], job: Job, error: str) -> None:
    """Failure hook for `run` and `resume`: the run becomes `failed`, with an `error` event.

    A run that already finished (for example it was cancelled) is left alone.
    """
    run_id = job["payload"]["run_id"]
    row = await fetch_one(
        conn,
        "UPDATE runs SET status='failed', error=%s, finished_at=now()"
        " WHERE id=%s AND status IN ('queued','running') RETURNING workspace_id",
        (error, run_id),
    )
    if row is not None:
        code = ABANDONED if error == ABANDONED else "job_failed"
        data = {"code": code, "message": error}
        await events.append(conn, row["workspace_id"], run_id, "error", data)


FAILURE_HOOKS.update(ingest=fail_document, run=fail_run, resume=fail_run)


class Jobs:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    async def claim(self, kinds: Sequence[str]) -> Job | None:
        """Lease the oldest runnable job of these kinds, or return None."""
        async with self.db.connection() as conn:
            return await fetch_one(
                conn, CLAIM, {"lock": self.settings.job_lock_seconds, "kinds": list(kinds)}
            )

    async def claim_runnable(self, kinds: Sequence[str]) -> Job | None:
        """Like `claim`, but a job whose lease expired too many times is failed as abandoned."""
        while True:
            job = await self.claim(kinds)
            if job is None or job["attempts"] <= self.settings.job_max_attempts:
                return job
            await self._finish_failed(job["id"], ABANDONED)

    async def heartbeat(self, job_id: int) -> None:
        async with self.db.connection() as conn:
            await conn.execute(
                "UPDATE jobs SET locked_until=now()+make_interval(secs=>%s)"
                " WHERE id=%s AND status='running'",
                (self.settings.job_lock_seconds, job_id),
            )

    async def complete(self, job_id: int) -> None:
        async with self.db.connection() as conn:
            await conn.execute(
                "UPDATE jobs SET status='done' WHERE id=%s AND status='running'", (job_id,)
            )

    async def fail(self, job_id: int, error: str) -> None:
        """Retry the job later, or, after `JOB_MAX_ATTEMPTS` attempts, mark it failed."""
        error = error[:ERROR_LIMIT]
        async with self.db.connection() as conn:
            row = await fetch_one(
                conn,
                "UPDATE jobs SET"
                " status = CASE WHEN attempts >= %(max)s THEN 'failed' ELSE 'queued' END,"
                " locked_until = CASE WHEN attempts >= %(max)s THEN locked_until"
                "   ELSE now() + make_interval(secs => %(delay)s * attempts) END,"
                " last_error = %(error)s"
                " WHERE id = %(id)s AND status = 'running' RETURNING *",
                {
                    "max": self.settings.job_max_attempts,
                    "delay": RETRY_DELAY_SECONDS,
                    "error": error,
                    "id": job_id,
                },
            )
            if row is not None and row["status"] == "failed":
                await self._run_hook(conn, row, error)

    async def _finish_failed(self, job_id: int, error: str) -> None:
        async with self.db.connection() as conn:
            row = await fetch_one(
                conn,
                "UPDATE jobs SET status='failed', last_error=%s"
                " WHERE id=%s AND status='running' RETURNING *",
                (error, job_id),
            )
            if row is not None:
                await self._run_hook(conn, row, error)

    @staticmethod
    async def _run_hook(conn: AsyncConnection[DictRow], job: Job, error: str) -> None:
        hook = FAILURE_HOOKS.get(job["kind"])
        if hook is not None:
            await hook(conn, job, error)
