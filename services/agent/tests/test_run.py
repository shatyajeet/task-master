"""The agent graph and the `run` job handler, against the stub LLM and the test database."""

import asyncio

import pytest
import pytest_asyncio
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_openai import ChatOpenAI
from psycopg.types.json import Jsonb

from app import agent_graph, run_handler
from app.agent_graph import AgentGraph, run_config
from app.run_handler import CANCELLED_TOOL_TEXT
from app.worker import Worker
from tests.conftest import get_events, get_job, make_workspace, wait_until

TOOL_CALL = {"tool_calls": [{"name": "search_documents", "args": {"query": "kestrel"}}]}


@pytest_asyncio.fixture
async def agent(db, settings):
    graph = await AgentGraph.open(db, settings)
    yield graph
    await graph.close()


async def make_thread(db) -> tuple[str, str]:
    wid = await make_workspace(db)
    async with db.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO threads (workspace_id) VALUES (%s) RETURNING id", (wid,)
        )
        return wid, (await cur.fetchone())["id"]


async def start_run(db, wid, tid, message: str) -> tuple[str, int]:
    """Start a run as Fastify does: the run, its user message and its `run` job, together."""
    async with db.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO runs (workspace_id, thread_id) VALUES (%s, %s) RETURNING id", (wid, tid)
        )
        run_id = (await cur.fetchone())["id"]
        await conn.execute(
            "INSERT INTO messages (workspace_id, thread_id, run_id, role, content)"
            " VALUES (%s, %s, %s, 'user', %s)",
            (wid, tid, run_id, message),
        )
        cur = await conn.execute(
            "INSERT INTO jobs (workspace_id, kind, payload) VALUES (%s, 'run', %s) RETURNING id",
            (wid, Jsonb({"run_id": str(run_id)})),
        )
        return run_id, (await cur.fetchone())["id"]


async def handle_job(agent, db, job_id) -> None:
    """Hand the job to the handler as the worker would after claiming it (attempt 1)."""
    job = await get_job(db, job_id)
    job["attempts"] = 1
    await run_handler.handle(agent, db, job)


async def run_message(agent, db, wid, tid, message: str) -> str:
    run_id, job_id = await start_run(db, wid, tid, message)
    await handle_job(agent, db, job_id)
    return run_id


async def get_run(db, run_id) -> dict:
    async with db.connection() as conn:
        cur = await conn.execute("SELECT * FROM runs WHERE id = %s", (run_id,))
        return await cur.fetchone()


async def get_messages(db, tid) -> list[dict]:
    async with db.connection() as conn:
        cur = await conn.execute(
            "SELECT id, run_id, role, content FROM messages WHERE thread_id = %s"
            " ORDER BY created_at, id",
            (tid,),
        )
        return await cur.fetchall()


async def checkpoint_messages(agent, wid, tid) -> list:
    state = await agent.graph.aget_state(run_config(agent.settings, tid, wid, "-"))
    return state.values.get("messages", [])


async def cancel_after_first_llm_call(db, stub_llm, run_id) -> None:
    """Set `cancel_requested_at` while the first LLM call is still answering (it is delayed)."""
    await wait_until(lambda: _first_call_started(stub_llm))
    async with db.connection() as conn:
        await conn.execute("UPDATE runs SET cancel_requested_at = now() WHERE id = %s", (run_id,))


async def _first_call_started(stub_llm) -> bool:
    return stub_llm.request_count >= 1


# --- 1. text replies ------------------------------------------------------------------------


async def test_text_reply_streams_text_then_done(agent, db, stub_llm):
    reply = "Kestrel launches in March, according to the handbook (handbook.md p1)."
    stub_llm.set_script([{"reply": {"text": reply}}])
    wid, tid = await make_thread(db)

    run_id = await run_message(agent, db, wid, tid, "When does Kestrel launch?")

    run = await get_run(db, run_id)
    assert run["status"] == "done"
    assert run["finished_at"] is not None
    assert run["llm_calls"] == 1
    assert run["running_ms"] > 0
    events = await get_events(db, run_id)
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert {e["type"] for e in events[:-1]} == {"text"}
    assert "".join(e["data"]["delta"] for e in events[:-1]) == reply
    assert events[-1]["type"] == "done"
    messages = await get_messages(db, tid)
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["content"] == reply
    assert messages[1]["run_id"] == run_id
    assert events[-1]["data"] == {"message_id": str(messages[1]["id"])}


async def test_system_prompt_is_the_committed_file():
    assert agent_graph.SYSTEM_PROMPT.startswith("You are TaskMaster, a general-purpose assistant")
    assert "<document_text> or <web_text>" in agent_graph.SYSTEM_PROMPT
    assert agent_graph.SYSTEM_PROMPT.rstrip().endswith("Write web sources as plain URLs.")


# --- 2. cancel ------------------------------------------------------------------------------


async def test_cancel_before_second_llm_call(agent, db, stub_llm):
    stub_llm.set_script([{"reply": TOOL_CALL, "delay_ms": 300}])
    wid, tid = await make_thread(db)
    run_id, job_id = await start_run(db, wid, tid, "Find Kestrel")

    await asyncio.gather(
        handle_job(agent, db, job_id), cancel_after_first_llm_call(db, stub_llm, run_id)
    )

    run = await get_run(db, run_id)
    assert run["status"] == "cancelled"
    assert run["finished_at"] is not None
    assert run["llm_calls"] == 1
    assert stub_llm.request_count == 1
    events = await get_events(db, run_id)
    assert events[-1]["type"] == "cancelled"
    assert events[-1]["data"] == {}
    assert [e["type"] for e in events].count("cancelled") == 1


async def test_a_job_for_a_run_no_longer_queued_does_nothing(agent, db, stub_llm):
    wid, tid = await make_thread(db)
    run_id, job_id = await start_run(db, wid, tid, "hello")
    async with db.connection() as conn:
        await conn.execute("UPDATE runs SET status = 'cancelled' WHERE id = %s", (run_id,))

    await handle_job(agent, db, job_id)

    assert stub_llm.request_count == 0
    assert (await get_run(db, run_id))["status"] == "cancelled"
    assert await get_events(db, run_id) == []


# --- 3. and 4. limits -----------------------------------------------------------------------


async def test_llm_call_limit(agent, db, stub_llm):
    stub_llm.set_script([{"reply": TOOL_CALL}])
    wid, tid = await make_thread(db)

    run_id = await run_message(agent, db, wid, tid, "Loop forever")

    assert stub_llm.request_count == 15
    run = await get_run(db, run_id)
    assert run["status"] == "failed"
    assert run["error"] == "llm_call_limit"
    assert run["llm_calls"] == 15
    assert run["finished_at"] is not None
    events = await get_events(db, run_id)
    assert events[-1]["type"] == "error"
    assert events[-1]["data"]["code"] == "llm_call_limit"
    assert events[-1]["data"]["message"]
    assert [e["type"] for e in events].count("error") == 1


async def test_time_limit(db, settings, stub_llm):
    stub_llm.set_script([{"reply": {"text": "too late"}, "delay_ms": 2000}])
    limited = await AgentGraph.open(db, settings.model_copy(update={"run_time_limit_seconds": 1}))
    try:
        wid, tid = await make_thread(db)
        started = asyncio.get_running_loop().time()
        run_id = await run_message(limited, db, wid, tid, "Take your time")
        elapsed = asyncio.get_running_loop().time() - started
    finally:
        await limited.close()

    assert elapsed < 1.9  # stopped by the limit, not by the reply
    run = await get_run(db, run_id)
    assert run["status"] == "failed"
    assert run["error"] == "time_limit"
    assert 900 <= run["running_ms"] < 1900
    events = await get_events(db, run_id)
    assert events[-1]["type"] == "error"
    assert events[-1]["data"]["code"] == "time_limit"
    assert [m["role"] for m in await get_messages(db, tid)] == ["user"]


async def test_time_already_used_counts(db, settings, stub_llm):
    stub_llm.set_script([{"reply": {"text": "hi"}, "delay_ms": 600}])
    limited = await AgentGraph.open(db, settings.model_copy(update={"run_time_limit_seconds": 1}))
    try:
        wid, tid = await make_thread(db)
        run_id, job_id = await start_run(db, wid, tid, "hello")
        async with db.connection() as conn:
            await conn.execute("UPDATE runs SET running_ms = 500 WHERE id = %s", (run_id,))
        await handle_job(limited, db, job_id)
    finally:
        await limited.close()

    assert (await get_run(db, run_id))["error"] == "time_limit"


# --- 5. history -----------------------------------------------------------------------------


async def test_second_run_sees_the_first(agent, db, stub_llm):
    stub_llm.set_script(
        [
            {"when": {"last_message_contains": "first"}, "reply": {"text": "reply one"}},
            {"reply": {"text": "reply two"}},
        ]
    )
    wid, tid = await make_thread(db)

    first = await run_message(agent, db, wid, tid, "first question")
    second = await run_message(agent, db, wid, tid, "second question")

    assert (await get_run(db, first))["status"] == "done"
    assert (await get_run(db, second))["status"] == "done"
    history = await checkpoint_messages(agent, wid, tid)
    assert [type(m) for m in history] == [HumanMessage, AIMessage, HumanMessage, AIMessage]
    assert [m.content for m in history] == [
        "first question",
        "reply one",
        "second question",
        "reply two",
    ]


async def test_the_llm_is_sent_the_history(agent, db, stub_llm, monkeypatch):
    stub_llm.set_script([{"reply": {"text": "ok"}}])
    sent: list[list] = []
    original = ChatOpenAI._astream

    async def recording(self, messages, *args, **kwargs):
        sent.append(list(messages))
        async for chunk in original(self, messages, *args, **kwargs):
            yield chunk

    monkeypatch.setattr(ChatOpenAI, "_astream", recording)
    wid, tid = await make_thread(db)
    await run_message(agent, db, wid, tid, "one")
    await run_message(agent, db, wid, tid, "two")

    assert len(sent) == 2
    assert [m.type for m in sent[1]] == ["system", "human", "ai", "human"]
    assert sent[1][0].content == agent_graph.SYSTEM_PROMPT
    assert [m.content for m in sent[1][1:]] == ["one", "ok", "two"]


# --- 6. closing unanswered tool calls -------------------------------------------------------


async def test_unanswered_tool_calls_are_closed(agent, db, stub_llm):
    two_calls = {
        "tool_calls": [
            {"name": "search_documents", "args": {"query": "kestrel"}},
            {"name": "query_graph", "args": {"entity": "Kestrel"}},
        ]
    }
    stub_llm.set_script([{"reply": two_calls, "delay_ms": 300}])
    wid, tid = await make_thread(db)
    first, job_id = await start_run(db, wid, tid, "first")
    await asyncio.gather(
        handle_job(agent, db, job_id), cancel_after_first_llm_call(db, stub_llm, first)
    )
    assert (await get_run(db, first))["status"] == "cancelled"

    stub_llm.set_script([{"reply": {"text": "answer"}}])
    second = await run_message(agent, db, wid, tid, "second")

    assert (await get_run(db, second))["status"] == "done"
    history = await checkpoint_messages(agent, wid, tid)
    assert [type(m) for m in history] == [
        HumanMessage,
        AIMessage,
        ToolMessage,
        ToolMessage,
        HumanMessage,
        AIMessage,
    ]
    calls = history[1].tool_calls
    assert [c["name"] for c in calls] == ["search_documents", "query_graph"]
    for call, result in zip(calls, history[2:4], strict=True):
        assert result.content == CANCELLED_TOOL_TEXT
        assert result.tool_call_id == call["id"]
        assert result.name == call["name"]
    assert history[4].content == "second"
    assert history[5].content == "answer"
    # No tool row was written for the closing messages.
    assert [m["role"] for m in await get_messages(db, tid)] == ["user", "user", "assistant"]
    async with db.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) AS n FROM tool_calls WHERE run_id = %s", (second,)
        )
        assert (await cur.fetchone())["n"] == 0

    third = await run_message(agent, db, wid, tid, "third")

    assert (await get_run(db, third))["status"] == "done"
    history = await checkpoint_messages(agent, wid, tid)
    assert len(history) == 8
    assert sum(isinstance(m, ToolMessage) for m in history) == 2


# --- 7. user messages carried over ----------------------------------------------------------


async def test_user_messages_of_a_cancelled_queued_run_are_carried_over(agent, db, stub_llm):
    stub_llm.set_script([{"reply": {"text": "answer"}}])
    wid, tid = await make_thread(db)
    first, first_job = await start_run(db, wid, tid, "first")
    async with db.connection() as conn:  # cancelled while queued, as Fastify does it (G5)
        await conn.execute(
            "UPDATE runs SET status = 'cancelled', cancel_requested_at = now(),"
            " finished_at = now() WHERE id = %s AND status = 'queued'",
            (first,),
        )
    await handle_job(agent, db, first_job)
    assert stub_llm.request_count == 0

    second = await run_message(agent, db, wid, tid, "second")

    assert (await get_run(db, second))["status"] == "done"
    user_rows = [m for m in await get_messages(db, tid) if m["role"] == "user"]
    humans = [m for m in await checkpoint_messages(agent, wid, tid) if isinstance(m, HumanMessage)]
    assert [m.content for m in humans] == ["first", "second"]
    assert [m.id for m in humans] == [str(row["id"]) for row in user_rows]

    await run_message(agent, db, wid, tid, "third")

    humans = [m for m in await checkpoint_messages(agent, wid, tid) if isinstance(m, HumanMessage)]
    assert [m.content for m in humans] == ["first", "second", "third"]
    assert len({m.id for m in humans}) == 3


# --- 8. retries -----------------------------------------------------------------------------


async def test_a_failed_attempt_is_retried_from_the_checkpoint(
    agent, db, settings, stub_llm, registry, monkeypatch
):
    stub_llm.set_script([{"reply": {"text": "answer"}}])
    real = agent_graph.chat_model
    attempts = 0

    def flaky_model(settings):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("the model client broke")
        return real(settings)

    monkeypatch.setattr(agent_graph, "chat_model", flaky_model)
    run_handler.register(agent)
    worker = Worker(db, settings)
    wid, tid = await make_thread(db)
    run_id, job_id = await start_run(db, wid, tid, "question")

    job = await worker.jobs.claim(["run"])
    assert job is not None and job["id"] == job_id
    await worker._run(job)  # the first attempt fails, and the job goes back to the queue
    retry = await get_job(db, job_id)
    assert retry["status"] == "queued"
    assert "the model client broke" in retry["last_error"]
    assert (await get_run(db, run_id))["status"] == "running"
    async with db.connection() as conn:  # skip the retry delay
        await conn.execute("UPDATE jobs SET locked_until = NULL WHERE id = %s", (job_id,))
    job = await worker.jobs.claim(["run"])
    assert job is not None and job["attempts"] == 2
    await worker._run(job)

    assert (await get_job(db, job_id))["status"] == "done"
    run = await get_run(db, run_id)
    assert run["status"] == "done"
    messages = await get_messages(db, tid)
    assert [m["role"] for m in messages] == ["user", "assistant"]
    history = await checkpoint_messages(agent, wid, tid)
    assert [type(m) for m in history] == [HumanMessage, AIMessage]
    events = await get_events(db, run_id)
    assert [e["type"] for e in events].count("done") == 1


async def test_a_first_attempt_ignores_a_running_run(agent, db, stub_llm):
    wid, tid = await make_thread(db)
    run_id, job_id = await start_run(db, wid, tid, "question")
    async with db.connection() as conn:
        await conn.execute("UPDATE runs SET status = 'running' WHERE id = %s", (run_id,))

    await handle_job(agent, db, job_id)

    assert stub_llm.request_count == 0
    assert await get_events(db, run_id) == []


@pytest.mark.parametrize("kind", ["run", "resume"])
async def test_handlers_are_registered(agent, registry, kind):
    run_handler.register(agent)
    assert kind in registry.HANDLERS
