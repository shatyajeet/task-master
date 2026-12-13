"""Approval: the `approval` interrupt, approving and rejecting, expiry, cancel and restarts."""

import asyncio
import json
import shutil
import tempfile
from pathlib import Path

import pytest
import pytest_asyncio
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from psycopg.types.json import Jsonb

from app import events, tools, worker
from app.agent_graph import AgentGraph, run_config
from app.run_handler import CANCELLED_TOOL_TEXT
from app.worker import Worker
from tests.conftest import get_events, get_job
from tests.test_run import (
    checkpoint_messages,
    get_messages,
    get_run,
    handle_job,
    make_thread,
    start_run,
)
from tests.test_tools import tool_rows
from tests.test_web import NEWS, PAGES, UNKNOWN, fetch_call, search_call

CONTENT = "# Plan\n\nKestrel launches in March.\n"
WRITE = {
    "tool_calls": [{"name": "write_file", "args": {"path": "notes/plan.md", "content": CONTENT}}]
}
# The model's next reply depends on the tool result it is given.
AFTER_WRITE = {"when": {"last_message_contains": '"bytes"'}, "reply": {"text": "Saved."}}
AFTER_REJECT = {"when": {"last_message_contains": '"rejected"'}, "reply": {"text": "Not saved."}}
AFTER_FETCH = {"when": {"last_message_contains": '</web_text>"}'}, "reply": {"text": "Read it."}}
WRITE_SCRIPT = [AFTER_WRITE, AFTER_REJECT, {"reply": WRITE}]
UNKNOWN_PAGE = {"url": UNKNOWN, "title": "Not searched", "content": "Secret page."}


@pytest.fixture
def out_settings(settings):
    """Settings with an empty, temporary WRITE_DIR."""
    folder = Path(tempfile.mkdtemp(prefix="taskmaster-approval-"))
    yield settings.model_copy(update={"write_dir": folder})
    shutil.rmtree(folder, ignore_errors=True)


@pytest_asyncio.fixture
async def agent(db, out_settings):
    graph = await AgentGraph.open(db, out_settings)
    yield graph
    await graph.close()


@pytest.fixture
def write_count(monkeypatch):
    """How many times `write_file` really ran."""
    tool = tools.TOOLS_BY_NAME["write_file"]
    real = tool.run
    counter = {"n": 0}

    async def counting(ctx, args):
        counter["n"] += 1
        return await real(ctx, args)

    monkeypatch.setattr(tool, "run", counting)
    return counter


def written(agent) -> list[str]:
    folder: Path = agent.settings.write_dir
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*"))


async def pause_on(agent, db, message: str) -> tuple[str, str, str]:
    """Start a run that stops at the approval interrupt. Returns (workspace, thread, run)."""
    wid, tid = await make_thread(db)
    run_id, job_id = await start_run(db, wid, tid, message)
    await handle_job(agent, db, job_id)
    assert (await get_run(db, run_id))["status"] == "awaiting_approval"
    return wid, tid, run_id


async def answer(db, run_id, approve: bool) -> int:
    """Record the decision and queue a `resume` job, as Fastify does (G6)."""
    async with db.connection() as conn:
        cur = await conn.execute(
            "UPDATE runs SET status = 'queued', approval_decision = %s"
            " WHERE id = %s AND status = 'awaiting_approval' RETURNING workspace_id",
            (approve, run_id),
        )
        run = await cur.fetchone()
        assert run is not None
        cur = await conn.execute(
            "INSERT INTO jobs (workspace_id, kind, payload) VALUES (%s, 'resume', %s) RETURNING id",
            (run["workspace_id"], Jsonb({"run_id": str(run_id)})),
        )
        return (await cur.fetchone())["id"]


async def cancel(db, run_id) -> None:
    """Cancel a queued run or one awaiting approval, as Fastify does (G5)."""
    async with db.connection() as conn:
        cur = await conn.execute(
            "UPDATE runs SET status = 'cancelled', cancel_requested_at = now(), finished_at = now()"
            " WHERE id = %s AND status IN ('queued', 'awaiting_approval') RETURNING workspace_id",
            (run_id,),
        )
        run = await cur.fetchone()
        assert run is not None
        await events.append(conn, run["workspace_id"], run_id, "cancelled", {})


async def resume(agent, db, run_id, approve: bool) -> None:
    job_id = await answer(db, run_id, approve)
    await handle_job(agent, db, job_id)


def types_of(events: list[dict]) -> list[str]:
    return [e["type"] for e in events if e["type"] != "text"]


# --- 1. write_file stops the run for approval -----------------------------------------------


async def test_write_file_stops_the_run_for_approval(agent, db, stub_llm, write_count):
    stub_llm.set_script(WRITE_SCRIPT)

    _, _, run_id = await pause_on(agent, db, "Write the plan to a file")

    run = await get_run(db, run_id)
    assert run["approval_requested_at"] is not None
    assert run["finished_at"] is None
    assert run["llm_calls"] == 1
    events = await get_events(db, run_id)
    assert types_of(events) == ["approval_required"]  # no tool_start before the user answers
    [call] = events[-1]["data"]["tool_calls"]
    assert call["name"] == "write_file"
    assert call["args"] == {"path": "notes/plan.md", "content": CONTENT}
    assert call["tool_call_id"].startswith("call_")
    assert write_count["n"] == 0
    assert written(agent) == []
    assert await tool_rows(db, run_id) == []


# --- 2. approving writes the file once ------------------------------------------------------


async def test_approving_writes_the_file_once(agent, db, stub_llm, write_count):
    stub_llm.set_script(WRITE_SCRIPT)
    _, tid, run_id = await pause_on(agent, db, "Write the plan to a file")
    call_id = (await get_events(db, run_id))[-1]["data"]["tool_calls"][0]["tool_call_id"]

    await resume(agent, db, run_id, True)

    run = await get_run(db, run_id)
    assert run["status"] == "done"
    assert run["llm_calls"] == 2
    assert write_count["n"] == 1
    target = agent.settings.write_dir / "notes" / "plan.md"
    assert target.read_bytes() == CONTENT.encode("utf-8")
    assert written(agent) == ["notes", "notes/plan.md"]
    [row] = await tool_rows(db, run_id)
    assert row["result"] == {"path": "notes/plan.md", "bytes": len(CONTENT)}
    events = await get_events(db, run_id)
    assert types_of(events) == ["approval_required", "tool_start", "tool_end", "done"]
    start, end = (e["data"] for e in events if e["type"] in ("tool_start", "tool_end"))
    assert start["tool_call_id"] == end["tool_call_id"] == call_id
    assert end == {
        "tool_call_id": call_id,
        "name": "write_file",
        "ok": True,
        "summary": "write_file: wrote notes/plan.md",
    }
    assert [m["content"] for m in await get_messages(db, tid)][-1] == "Saved."


# --- 3. rejecting writes nothing ------------------------------------------------------------


async def test_rejecting_writes_nothing_and_the_model_is_told(agent, db, stub_llm, write_count):
    stub_llm.set_script(WRITE_SCRIPT)
    wid, tid, run_id = await pause_on(agent, db, "Write the plan to a file")

    await resume(agent, db, run_id, False)

    assert (await get_run(db, run_id))["status"] == "done"
    assert write_count["n"] == 0
    assert written(agent) == []
    assert await tool_rows(db, run_id) == []  # nothing ran, so nothing is saved
    history = await checkpoint_messages(agent, wid, tid)
    assert [type(m) for m in history] == [HumanMessage, AIMessage, ToolMessage, AIMessage]
    assert json.loads(history[2].content) == {
        "error": "rejected",
        "detail": "The user rejected this action.",
    }
    assert history[3].content == "Not saved."
    events = await get_events(db, run_id)
    assert types_of(events) == ["approval_required", "tool_end", "done"]  # it never started
    end = next(e["data"] for e in events if e["type"] == "tool_end")
    assert (end["ok"], end["summary"]) == (False, "write_file: rejected")
    roles = [m["role"] for m in await get_messages(db, tid)]
    assert roles == ["user", "tool", "assistant"]  # G15: the rejection is in the history


async def test_only_the_rejected_calls_are_held_back(agent, db, stub_llm):
    both = {
        "tool_calls": [
            {"name": "search_documents", "args": {"query": "kestrel"}},
            {"name": "write_file", "args": {"path": "a.txt", "content": "x"}},
        ]
    }
    stub_llm.set_script([AFTER_REJECT, {"reply": both}])
    _, _, run_id = await pause_on(agent, db, "Search, then write")
    asked = (await get_events(db, run_id))[-1]["data"]["tool_calls"]
    assert [call["name"] for call in asked] == ["write_file"]

    await resume(agent, db, run_id, False)

    events = await get_events(db, run_id)
    starts = [e["data"]["name"] for e in events if e["type"] == "tool_start"]
    ends = [(e["data"]["name"], e["data"]["ok"]) for e in events if e["type"] == "tool_end"]
    assert starts == ["search_documents"]
    assert ends == [("search_documents", True), ("write_file", False)]
    assert [row["name"] for row in await tool_rows(db, run_id)] == ["search_documents"]
    assert written(agent) == []


async def test_a_refused_path_needs_no_approval(agent, db, stub_llm, write_count):
    bad = {"tool_calls": [{"name": "write_file", "args": {"path": "..\\x", "content": "x"}}]}
    stub_llm.set_script(
        [{"when": {"last_message_contains": "invalid_arguments"}, "reply": {"text": "No."}}]
        + [{"reply": bad}]
    )
    wid, tid = await make_thread(db)
    run_id, job_id = await start_run(db, wid, tid, "Write outside")

    await handle_job(agent, db, job_id)

    assert (await get_run(db, run_id))["status"] == "done"
    assert "approval_required" not in types_of(await get_events(db, run_id))
    [row] = await tool_rows(db, run_id)
    assert row["result"]["error"] == "invalid_arguments"
    assert write_count["n"] == 0


# --- 4. a crash after the rename, before the tool_calls insert ------------------------------


async def test_a_crash_after_writing_rewrites_the_same_file_once_saved(
    agent, db, out_settings, stub_llm, registry, monkeypatch
):
    from app import run_handler

    stub_llm.set_script(WRITE_SCRIPT)
    _, _, run_id = await pause_on(agent, db, "Write the plan to a file")
    tool = tools.TOOLS_BY_NAME["write_file"]
    real = tool.run
    replaced = asyncio.Event()
    runs = {"n": 0}

    async def stalls_once_written(ctx, args):
        runs["n"] += 1
        result = await real(ctx, args)  # the file is already renamed into place here
        if runs["n"] == 1:
            replaced.set()
            await asyncio.Event().wait()  # until the worker task is killed
        return result

    monkeypatch.setattr(tool, "run", stalls_once_written)
    run_handler.register(agent)
    jobs = Worker(db, out_settings)
    job_id = await answer(db, run_id, True)

    job = await jobs.jobs.claim(["resume"])
    assert job is not None and job["id"] == job_id
    task = asyncio.create_task(jobs._run(job))
    await asyncio.wait_for(replaced.wait(), 10)
    task.cancel()  # the worker dies after os.replace, before the tool_calls insert
    await asyncio.gather(task, return_exceptions=True)

    target = agent.settings.write_dir / "notes" / "plan.md"
    assert target.read_bytes() == CONTENT.encode("utf-8")
    assert await tool_rows(db, run_id) == []
    assert (await get_run(db, run_id))["status"] == "running"
    async with db.connection() as conn:  # the lease runs out, so the job is claimed again
        await conn.execute(
            "UPDATE jobs SET locked_until = now() - interval '1 second' WHERE id = %s", (job_id,)
        )
    job = await jobs.jobs.claim(["resume"])
    assert job is not None and job["attempts"] == 2
    await jobs._run(job)

    assert (await get_job(db, job_id))["status"] == "done"
    assert (await get_run(db, run_id))["status"] == "done"
    assert runs["n"] == 2  # written again, with the same content
    assert target.read_bytes() == CONTENT.encode("utf-8")
    assert written(agent) == ["notes", "notes/plan.md"]  # no temp file left behind
    assert len(await tool_rows(db, run_id)) == 1
    events = await get_events(db, run_id)
    assert types_of(events).count("done") == 1


# --- 5. expiry ------------------------------------------------------------------------------


async def test_an_unanswered_approval_expires(agent, db, out_settings, stub_llm, write_count):
    stub_llm.set_script(WRITE_SCRIPT)
    _, _, run_id = await pause_on(agent, db, "Write the plan to a file")
    short = out_settings.model_copy(update={"approval_timeout_seconds": 1})
    sweeper = Worker(db, short)

    await sweeper.sweep()
    assert (await get_run(db, run_id))["status"] == "awaiting_approval"

    await asyncio.sleep(1.5)
    await sweeper.sweep()
    await sweeper.sweep()

    run = await get_run(db, run_id)
    assert run["status"] == "expired"
    assert run["finished_at"] is not None
    events = await get_events(db, run_id)
    assert types_of(events) == ["approval_required", "expired"]
    assert events[-1]["data"] == {}
    assert write_count["n"] == 0
    assert written(agent) == []


async def test_expiry_takes_one_transaction_per_run_and_skips_answered_runs(
    agent, db, out_settings, stub_llm
):
    stub_llm.set_script(WRITE_SCRIPT)
    _, _, first = await pause_on(agent, db, "one")
    _, _, second = await pause_on(agent, db, "two")
    _, _, answered = await pause_on(agent, db, "three")
    await answer(db, answered, True)
    async with db.connection() as conn:
        await conn.execute(
            "UPDATE runs SET approval_requested_at = now() - interval '2 seconds'"
            " WHERE id IN (%s, %s, %s)",
            (first, second, answered),
        )

    short = out_settings.model_copy(update={"approval_timeout_seconds": 1})
    assert await worker.expire_runs(db, short) == 2
    assert await worker.expire_runs(db, short) == 0

    for run_id in (first, second):
        assert (await get_run(db, run_id))["status"] == "expired"
        assert types_of(await get_events(db, run_id)).count("expired") == 1
    assert (await get_run(db, answered))["status"] == "queued"


# --- 6. a resume job for a cancelled run ----------------------------------------------------


async def test_a_resume_job_for_a_cancelled_run_does_nothing(agent, db, stub_llm, write_count):
    stub_llm.set_script(WRITE_SCRIPT)
    _, _, run_id = await pause_on(agent, db, "Write the plan to a file")
    job_id = await answer(db, run_id, True)  # approved, then cancelled before the job ran
    await cancel(db, run_id)
    before = await get_events(db, run_id)

    await handle_job(agent, db, job_id)

    assert (await get_run(db, run_id))["status"] == "cancelled"
    assert stub_llm.request_count == 1
    assert await get_events(db, run_id) == before
    assert write_count["n"] == 0
    assert written(agent) == []


# --- 8. a pending approval survives a restart -----------------------------------------------


async def test_a_pending_approval_survives_a_restart(db, out_settings, stub_llm):
    stub_llm.set_script(WRITE_SCRIPT)
    first = await AgentGraph.open(db, out_settings)
    try:
        _, _, run_id = await pause_on(first, db, "Write the plan to a file")
    finally:
        await first.close()

    second = await AgentGraph.open(db, out_settings)  # a new checkpointer and graph
    try:
        await resume(second, db, run_id, True)
    finally:
        await second.close()

    assert (await get_run(db, run_id))["status"] == "done"
    target = out_settings.write_dir / "notes" / "plan.md"
    assert target.read_bytes() == CONTENT.encode("utf-8")


# --- 9. and 10. fetch_url -------------------------------------------------------------------


@pytest.mark.parametrize("approve", [True, False])
async def test_fetching_an_unknown_url_needs_approval(agent, db, stub_llm, fake_tavily, approve):
    fake_tavily.set_pages([*PAGES, UNKNOWN_PAGE])
    stub_llm.set_script([AFTER_FETCH, AFTER_REJECT, {"reply": fetch_call(UNKNOWN)}])

    wid, tid, run_id = await pause_on(agent, db, "Read this page")

    [call] = (await get_events(db, run_id))[-1]["data"]["tool_calls"]
    assert (call["name"], call["args"]) == ("fetch_url", {"url": UNKNOWN})
    assert fake_tavily.paths() == []  # nothing fetched before the user answers

    await resume(agent, db, run_id, approve)

    assert (await get_run(db, run_id))["status"] == "done"
    reply = (await checkpoint_messages(agent, wid, tid))[-1]
    if approve:
        assert fake_tavily.paths() == ["/extract"]
        assert fake_tavily.requests[0]["body"] == {"urls": [UNKNOWN]}
        [row] = await tool_rows(db, run_id)
        assert row["result"] == {"url": UNKNOWN, "text": "<web_text>Secret page.</web_text>"}
        assert reply.content == "Read it."
    else:
        assert fake_tavily.paths() == []
        assert await tool_rows(db, run_id) == []
        assert reply.content == "Not saved."  # the AFTER_REJECT reply: it saw `rejected`


async def test_fetching_a_url_a_search_returned_needs_no_approval(agent, db, stub_llm, fake_tavily):
    fake_tavily.set_pages(PAGES)
    stub_llm.set_script(
        [
            AFTER_FETCH,
            {"when": {"last_message_contains": '"title"'}, "reply": fetch_call(NEWS)},
            search_call("Kestrel launch"),
        ]
    )
    wid, tid = await make_thread(db)
    run_id, job_id = await start_run(db, wid, tid, "Read about Kestrel")

    await handle_job(agent, db, job_id)

    assert (await get_run(db, run_id))["status"] == "done"
    assert types_of(await get_events(db, run_id)) == [
        "tool_start",
        "tool_end",
        "tool_start",
        "tool_end",
        "done",
    ]
    assert fake_tavily.paths() == ["/search", "/extract"]


async def test_a_rejected_fetch_stays_rejected_after_a_search_in_the_same_message(
    agent, db, stub_llm, fake_tavily
):
    # The URL is unknown when the approval node asks, so the user is asked. The search in the same
    # message then returns it, but the user's answer still decides.
    fake_tavily.set_pages(PAGES)
    together = {
        "tool_calls": [
            {"name": "web_search", "args": {"query": "Kestrel launch"}},
            {"name": "fetch_url", "args": {"url": NEWS}},
        ]
    }
    stub_llm.set_script([AFTER_REJECT, {"reply": together}])
    _, _, run_id = await pause_on(agent, db, "Search and read")
    asked = (await get_events(db, run_id))[-1]["data"]["tool_calls"]
    assert [call["name"] for call in asked] == ["fetch_url"]

    await resume(agent, db, run_id, False)

    assert fake_tavily.paths() == ["/search"]
    assert [row["name"] for row in await tool_rows(db, run_id)] == ["web_search"]


# --- 11. cancelled while awaiting approval, then a new message ------------------------------


async def test_a_new_message_after_a_cancelled_approval_drops_it(agent, db, stub_llm, write_count):
    stub_llm.set_script(WRITE_SCRIPT)
    wid, tid, first = await pause_on(agent, db, "Write the plan to a file")
    await cancel(db, first)

    stub_llm.set_script([{"reply": {"text": "Sure, what next?"}}])
    second, job_id = await start_run(db, wid, tid, "Never mind")
    await handle_job(agent, db, job_id)

    assert (await get_run(db, second))["status"] == "done"
    assert types_of(await get_events(db, second)) == ["done"]
    state = await agent.graph.aget_state(run_config(agent.settings, tid, wid, second))
    assert state.interrupts == ()
    assert state.next == ()
    history = state.values["messages"]
    assert [type(m) for m in history] == [
        HumanMessage,
        AIMessage,
        ToolMessage,
        HumanMessage,
        AIMessage,
    ]
    assert history[2].content == CANCELLED_TOOL_TEXT
    assert history[2].tool_call_id == history[1].tool_calls[0]["id"]
    assert history[4].content == "Sure, what next?"
    assert write_count["n"] == 0
    assert written(agent) == []
