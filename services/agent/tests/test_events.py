"""Run events and the text buffer, against TEST_DATABASE_URL."""

import asyncio
import time

from psycopg import AsyncConnection

from app import events
from app.events import TextBuffer
from tests.conftest import get_events, make_run, make_workspace


async def test_100_concurrent_appends_get_seqs_1_to_100(db):
    wid = await make_workspace(db)
    run_id = await make_run(db, wid)

    async def one(i):
        async with db.connection() as conn:
            return await events.append(conn, wid, run_id, "text", {"delta": str(i)})

    returned = await asyncio.gather(*(one(i) for i in range(100)))

    assert sorted(returned) == list(range(1, 101))
    stored = await get_events(db, run_id)
    assert [e["seq"] for e in stored] == list(range(1, 101))
    assert {e["data"]["delta"] for e in stored} == {str(i) for i in range(100)}


async def test_seqs_are_per_run(db):
    wid = await make_workspace(db)
    first, second = await make_run(db, wid), await make_run(db, wid)
    async with db.connection() as conn:
        seqs = [
            await events.append(conn, wid, first, "text", {"delta": "a"}),
            await events.append(conn, wid, second, "text", {"delta": "b"}),
            await events.append(conn, wid, first, "done", {"message_id": "m"}),
        ]
    assert seqs == [1, 1, 2]


async def test_append_notifies_only_when_the_transaction_commits(db):
    wid = await make_workspace(db)
    run_id = await make_run(db, wid)
    listener = await AsyncConnection.connect(db.url, autocommit=True)
    await listener.execute("LISTEN run_events")
    received = []

    async def collect():
        async for note in listener.notifies(timeout=1.0):
            received.append(note.payload)

    task = asyncio.create_task(collect())
    try:
        async with db.connection() as conn:
            await events.append(conn, wid, run_id, "text", {"delta": "a"})
            await asyncio.sleep(0.3)
            assert received == []  # not committed yet
        await task
    finally:
        await listener.close()
    assert received == [f"{run_id}:1"]


async def test_ten_deltas_within_50_ms_make_one_text_event(db):
    wid = await make_workspace(db)
    run_id = await make_run(db, wid)

    async def emit(text):
        async with db.connection() as conn:
            await events.append(conn, wid, run_id, "text", {"delta": text})

    buffer = TextBuffer(emit)
    started = time.perf_counter()
    for i in range(10):
        await buffer.add(str(i))
        await asyncio.sleep(0)  # yield to the loop; a real sleep(0.004) takes ~15 ms on Windows
    assert time.perf_counter() - started < 0.05
    await asyncio.sleep(0.3)

    stored = await get_events(db, run_id)
    assert [(e["type"], e["data"]) for e in stored] == [("text", {"delta": "0123456789"})]


async def test_deltas_spread_over_time_make_one_event_per_100_ms(db):
    wid = await make_workspace(db)
    run_id = await make_run(db, wid)
    seen = []

    async def emit(text):
        seen.append(text)

    buffer = TextBuffer(emit)
    await buffer.add("a")
    await buffer.add("b")
    await asyncio.sleep(0.25)
    await buffer.add("c")
    await asyncio.sleep(0.25)
    assert seen == ["ab", "c"]
    assert await get_events(db, run_id) == []


async def test_flush_puts_buffered_text_before_the_next_event(db):
    wid = await make_workspace(db)
    run_id = await make_run(db, wid)

    async def emit(text):
        async with db.connection() as conn:
            await events.append(conn, wid, run_id, "text", {"delta": text})

    buffer = TextBuffer(emit)
    await buffer.add("hello ")
    await buffer.add("world")
    await buffer.flush()  # before the 100 ms timer
    async with db.connection() as conn:
        await events.append(conn, wid, run_id, "done", {"message_id": "m"})
    await buffer.flush()  # nothing left: no empty event
    await asyncio.sleep(0.2)  # the cancelled timer must not emit again

    stored = await get_events(db, run_id)
    assert [(e["seq"], e["type"]) for e in stored] == [(1, "text"), (2, "done")]
    assert stored[0]["data"] == {"delta": "hello world"}


async def test_text_that_could_not_be_stored_is_kept_for_the_next_flush():
    calls = []

    async def emit(text):
        calls.append(text)
        if len(calls) == 1:
            raise RuntimeError("database down")

    buffer = TextBuffer(emit)
    await buffer.add("abc")
    try:
        await buffer.flush()
    except RuntimeError:
        pass
    await buffer.add("def")
    await buffer.flush()
    assert calls == ["abc", "abcdef"]
