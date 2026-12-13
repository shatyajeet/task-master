"""The agent's job workers (G7): two lanes, each handling one job at a time.

- lane 1 runs `ingest` jobs, so a long OCR never blocks chat;
- lane 2 runs `run` and `resume` jobs.

A lane claims a job, runs its handler with a heartbeat beside it, and when there is nothing to
claim, waits for `NOTIFY jobs` or `JOB_POLL_SECONDS`, whichever comes first. A separate sweep
task expires old approvals and deletes old run events.
"""

import asyncio
import contextlib
import logging
from collections.abc import Sequence

from app import events
from app import jobs as jobs_module
from app.config import Settings
from app.db import Database, fetch_one
from app.jobs import Job, Jobs

log = logging.getLogger("taskmaster.agent.worker")

LANES: tuple[tuple[str, ...], ...] = (("ingest",), ("run", "resume"))

EXPIRE_ONE_RUN = """
UPDATE runs SET status='expired', finished_at=now()
WHERE id = (SELECT id FROM runs
            WHERE status='awaiting_approval'
              AND approval_requested_at < now() - make_interval(secs=>%(timeout)s)
            ORDER BY approval_requested_at, id LIMIT 1 FOR UPDATE SKIP LOCKED)
  AND status='awaiting_approval'
RETURNING id, workspace_id
"""

DELETE_OLD_EVENTS = """
DELETE FROM run_events WHERE run_id IN
  (SELECT id FROM runs WHERE finished_at < now() - make_interval(secs=>%s))
"""


async def expire_runs(db: Database, settings: Settings) -> int:
    """Move runs that waited too long for approval to `expired`, one transaction per run.

    Each run gets its `expired` event in the same transaction as its new status. A run that
    Fastify approves or cancels at the same moment is either locked (skipped this pass) or no
    longer `awaiting_approval`, so only one of them wins. Returns how many runs expired.
    """
    expired = 0
    while True:
        async with db.connection() as conn:
            run = await fetch_one(
                conn, EXPIRE_ONE_RUN, {"timeout": settings.approval_timeout_seconds}
            )
            if run is None:
                return expired
            await events.append(conn, run["workspace_id"], run["id"], "expired", {})
        expired += 1


class Worker:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.jobs = Jobs(db, settings)
        self._tasks: list[asyncio.Task] = []

    async def start(self) -> None:
        for kinds in LANES:
            self._tasks.append(asyncio.create_task(self._lane(kinds), name=f"lane-{kinds[0]}"))
        self._tasks.append(asyncio.create_task(self._sweep_loop(), name="sweep"))

    async def stop(self) -> None:
        """Cancel the lanes. A job in flight keeps its lease; it is claimed again after it."""
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    async def _lane(self, kinds: Sequence[str]) -> None:
        with self.db.subscribe() as wake:
            while True:
                try:
                    wake.clear()  # before claiming, so a NOTIFY during the claim is not lost
                    job = await self._claim(kinds)
                    if job is not None:
                        await self._run(job)
                        continue
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("lane %s failed; it keeps running", kinds[0])
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(wake.wait(), self.settings.job_poll_seconds)

    async def _claim(self, kinds: Sequence[str]) -> Job | None:
        # Only kinds with a handler are claimed, so a job waits in the queue until one exists.
        runnable = [kind for kind in kinds if kind in jobs_module.HANDLERS]
        if not runnable:
            return None
        return await self.jobs.claim_runnable(runnable)

    async def _run(self, job: Job) -> None:
        handler = jobs_module.HANDLERS[job["kind"]]
        heartbeat = asyncio.create_task(self._heartbeat(job["id"]))
        try:
            await handler(self.db, job)
        except asyncio.CancelledError:
            raise  # shutting down: leave the lease to expire
        except Exception as error:
            log.exception("job %s (%s) failed", job["id"], job["kind"])
            await self.jobs.fail(job["id"], f"{type(error).__name__}: {error}")
        else:
            await self.jobs.complete(job["id"])
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

    async def _heartbeat(self, job_id: int) -> None:
        while True:
            await asyncio.sleep(self.settings.job_heartbeat_seconds)
            try:
                await self.jobs.heartbeat(job_id)
            except Exception:
                log.exception("heartbeat for job %s failed", job_id)

    async def sweep(self) -> None:
        await expire_runs(self.db, self.settings)
        async with self.db.connection() as conn:
            await conn.execute(DELETE_OLD_EVENTS, (self.settings.run_events_ttl_seconds,))

    async def _sweep_loop(self) -> None:
        while True:
            try:
                await self.sweep()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("sweep failed; it keeps running")
            await asyncio.sleep(self.settings.job_poll_seconds)
