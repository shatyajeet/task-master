"""The job queue and the worker lanes, against TEST_DATABASE_URL."""

import asyncio
import time

from app.jobs import Jobs
from app.worker import Worker
from tests.conftest import get_events, get_job, make_job, make_run, make_workspace, wait_until


async def test_concurrent_claims_never_return_the_same_job(db, settings):
    wid = await make_workspace(db)
    jobs = Jobs(db, settings)

    only_one = await make_job(db, wid)
    first, second = await asyncio.gather(jobs.claim(["ingest"]), jobs.claim(["ingest"]))
    winner = first or second
    assert [first, second].count(None) == 1
    assert winner is not None and winner["id"] == only_one

    ids = {await make_job(db, wid) for _ in range(5)}
    claimed = await asyncio.gather(*(jobs.claim(["ingest"]) for _ in range(5)))
    assert {job["id"] for job in claimed if job is not None} == ids
    assert None not in claimed


async def test_claim_takes_the_oldest_job_of_the_requested_kinds(db, settings):
    wid = await make_workspace(db)
    jobs = Jobs(db, settings)
    await make_job(db, wid, "ingest")
    run_job = await make_job(db, wid, "run")
    claimed = await jobs.claim(["run", "resume"])
    assert claimed is not None
    assert claimed["id"] == run_job
    assert claimed["status"] == "running" and claimed["attempts"] == 1
    assert await jobs.claim(["run", "resume"]) is None


async def test_heartbeat_keeps_the_lock_during_a_slow_handler(db, settings, registry):
    wid = await make_workspace(db)
    jobs = Jobs(db, settings)
    started = asyncio.Event()
    calls = []

    async def slow(_db, job):
        calls.append(job["id"])
        started.set()
        await asyncio.sleep(2)  # twice the 1 s lock

    registry.register_handler("ingest", slow)
    job_id = await make_job(db, wid)
    worker = Worker(db, settings)
    await worker.start()
    try:
        await asyncio.wait_for(started.wait(), 5)
        deadline = time.monotonic() + 1.8
        while time.monotonic() < deadline:
            assert await jobs.claim(["ingest"]) is None, "the lock expired during the handler"
            await asyncio.sleep(0.1)

        async def done():
            return (await get_job(db, job_id))["status"] == "done"

        await wait_until(done)
    finally:
        await worker.stop()
    assert calls == [job_id]
    assert (await get_job(db, job_id))["attempts"] == 1


async def test_a_job_abandoned_by_a_cancelled_task_is_claimed_again_after_its_lock(
    db, settings, registry
):
    wid = await make_workspace(db)
    jobs = Jobs(db, settings)
    started = asyncio.Event()

    async def forever(_db, _job):
        started.set()
        await asyncio.sleep(60)

    registry.register_handler("ingest", forever)
    job_id = await make_job(db, wid)
    worker = Worker(db, settings)
    await worker.start()
    await asyncio.wait_for(started.wait(), 5)
    await worker.stop()  # cancels the handler; nothing marks the job failed

    row = await get_job(db, job_id)
    assert row["status"] == "running"
    assert await jobs.claim(["ingest"]) is None  # the lock has not expired yet

    await asyncio.sleep(1.3)
    again = await jobs.claim(["ingest"])
    assert again is not None and again["id"] == job_id and again["attempts"] == 2


async def test_a_handler_that_always_raises_is_tried_three_times_then_failed(
    db, settings, registry
):
    wid = await make_workspace(db)
    attempts = []
    hook_calls = []

    async def broken(_db, job):
        attempts.append(job["attempts"])
        raise RuntimeError("boom")

    async def hook(_conn, job, error):
        hook_calls.append((job["id"], error))

    registry.register_handler("ingest", broken)
    registry.register_failure_hook("ingest", hook)
    job_id = await make_job(db, wid)
    worker = Worker(db, settings)
    await worker.start()

    delays: dict[int, float] = {}

    async def failed():
        # The retry delay is 10 s x attempts. Record it, then skip the wait.
        async with db.connection() as conn:
            cur = await conn.execute(
                "SELECT status, attempts, extract(epoch FROM locked_until - now()) AS delay"
                " FROM jobs WHERE id = %s",
                (job_id,),
            )
            row = await cur.fetchone()
            if row["status"] == "queued" and row["delay"] is not None and row["delay"] > 2:
                delays.setdefault(row["attempts"], float(row["delay"]))
                await conn.execute("UPDATE jobs SET locked_until = NULL WHERE id = %s", (job_id,))
        return row["status"] == "failed"

    try:
        await wait_until(failed)
        await asyncio.sleep(0.5)  # a fourth attempt, if there were one, would show up here
    finally:
        await worker.stop()

    row = await get_job(db, job_id)
    assert row["status"] == "failed" and row["attempts"] == 3
    assert attempts == [1, 2, 3]
    assert "RuntimeError: boom" in row["last_error"]
    assert hook_calls == [(job_id, row["last_error"])]
    assert 8 < delays[1] <= 10 and 18 < delays[2] <= 20


async def test_a_job_with_a_notify_is_picked_up_in_under_200_ms(db, settings, registry):
    # A 5 s poll proves the NOTIFY did it: the poll alone could not be this quick.
    settings = settings.model_copy(update={"job_poll_seconds": 5})
    wid = await make_workspace(db)
    picked_up = asyncio.Event()
    picked_at = []

    async def handler(_db, _job):
        picked_at.append(time.perf_counter())
        picked_up.set()

    registry.register_handler("ingest", handler)
    worker = Worker(db, settings)
    await worker.start()
    try:
        await asyncio.sleep(0.5)  # both lanes are idle and waiting
        inserted = time.perf_counter()
        await make_job(db, wid, notify=True)
        await asyncio.wait_for(picked_up.wait(), 2)
    finally:
        await worker.stop()
    assert picked_at[0] - inserted < 0.2


async def test_a_job_whose_lease_expired_too_many_times_is_abandoned(db, settings, registry):
    wid = await make_workspace(db)
    run_id = await make_run(db, wid)
    jobs = Jobs(db, settings)
    job_id = await make_job(db, wid, "run", {"run_id": str(run_id)})
    async with db.connection() as conn:
        await conn.execute(
            "UPDATE jobs SET status='running', attempts=3, locked_until=now() - interval '1 s'"
            " WHERE id=%s",
            (job_id,),
        )

    assert await jobs.claim_runnable(["run"]) is None  # failed instead of returned

    row = await get_job(db, job_id)
    assert row["status"] == "failed" and row["last_error"] == "abandoned"
    # The default hook for `run` failed the run and wrote an error event.
    async with db.connection() as conn:
        cur = await conn.execute(
            "SELECT status, error, finished_at FROM runs WHERE id=%s", (run_id,)
        )
        run = await cur.fetchone()
    assert run["status"] == "failed" and run["error"] == "abandoned" and run["finished_at"]
    events = await get_events(db, run_id)
    assert [(e["type"], e["data"]["code"]) for e in events] == [("error", "abandoned")]


async def test_default_hook_fails_the_document_of_an_ingest_job(db, settings, registry):
    wid = await make_workspace(db)
    async with db.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO documents (workspace_id, filename, extension, size_bytes, sha256)"
            " VALUES (%s, 'a.txt', 'txt', 1, %s) RETURNING id",
            (wid, "0" * 64),
        )
        doc_id = (await cur.fetchone())["id"]

    async def broken(_db, _job):
        raise ValueError("cannot read")

    registry.register_handler("ingest", broken)
    await make_job(db, wid, "ingest", {"document_id": str(doc_id)})
    settings = settings.model_copy(update={"job_max_attempts": 1})
    worker = Worker(db, settings)
    await worker.start()

    async def document_failed():
        async with db.connection() as conn:
            cur = await conn.execute("SELECT status, error FROM documents WHERE id=%s", (doc_id,))
            row = await cur.fetchone()
        return row if row["status"] == "failed" else None

    try:
        row = await wait_until(document_failed)
    finally:
        await worker.stop()
    assert row["error"] == "ValueError: cannot read"


async def test_a_job_without_a_handler_stays_queued(db, settings, registry):
    wid = await make_workspace(db)
    job_id = await make_job(db, wid)
    worker = Worker(db, settings)
    await worker.start()
    await asyncio.sleep(0.6)
    await worker.stop()
    row = await get_job(db, job_id)
    assert row["status"] == "queued" and row["attempts"] == 0


async def test_a_successful_handler_completes_the_job(db, settings, registry):
    wid = await make_workspace(db)
    seen = []

    async def handler(_db, job):
        seen.append(job["payload"])

    registry.register_handler("run", handler)
    job_id = await make_job(db, wid, "run", {"run_id": "r1"})

    async def done():
        return (await get_job(db, job_id))["status"] == "done"

    worker = Worker(db, settings)
    await worker.start()
    try:
        await wait_until(done)
    finally:
        await worker.stop()
    assert seen == [{"run_id": "r1"}]


async def test_sweep_deletes_events_of_runs_finished_long_ago(db, settings):
    from app import events

    wid = await make_workspace(db)
    old, recent, active = [await make_run(db, wid) for _ in range(3)]
    async with db.connection() as conn:
        await conn.execute(
            "UPDATE runs SET status='done', finished_at=now() - interval '2 hours' WHERE id=%s",
            (old,),
        )
        await conn.execute(
            "UPDATE runs SET status='done', finished_at=now() WHERE id=%s", (recent,)
        )
        for run in (old, recent, active):
            await events.append(conn, wid, run, "text", {"delta": "x"})

    await Worker(db, settings).sweep()  # the default TTL is 3600 s

    assert await get_events(db, old) == []
    assert len(await get_events(db, recent)) == 1
    assert len(await get_events(db, active)) == 1
