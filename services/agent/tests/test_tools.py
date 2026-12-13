"""The document tools, `save_artifact`, and the `tools` node running each call once."""

import json
import shutil
import tempfile
from itertools import count
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app import tools
from app.agent_graph import AgentGraph, RunCancelled, run_config
from tests.conftest import get_events
from tests.test_run import get_messages, get_run, make_thread, run_message
from tests.test_search import HANDBOOK, KESTREL, ingest_text

LEAVE_REPLY = "Staff get 25 days of paid annual leave (handbook.md p1)."
_ids = count()


@pytest_asyncio.fixture
async def agent(db, settings):
    graph = await AgentGraph.open(db, settings)
    yield graph
    await graph.close()


@pytest.fixture
def doc_settings(settings):
    """Settings with a temporary upload folder, for ingesting documents."""
    folder = Path(tempfile.mkdtemp(prefix="taskmaster-tools-"))
    yield settings.model_copy(update={"upload_dir": folder})
    shutil.rmtree(folder, ignore_errors=True)


async def make_running_run(db, wid, tid) -> str:
    async with db.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO runs (workspace_id, thread_id, status) VALUES (%s, %s, 'running')"
            " RETURNING id",
            (wid, tid),
        )
        return str((await cur.fetchone())["id"])


def ai_message(*calls: tuple[str, dict[str, Any]], message_id: str | None = None) -> AIMessage:
    """An AI message with one tool call per `(name, args)`, with fresh IDs."""
    return AIMessage(
        "",
        id=message_id or f"ai-{next(_ids)}",
        tool_calls=[
            {"id": f"tc-{next(_ids)}", "name": name, "args": args, "type": "tool_call"}
            for name, args in calls
        ],
    )


async def run_tools(agent, wid, tid, run_id, message: AIMessage) -> list[ToolMessage]:
    """Run the `tools` node on a state that ends with `message`, as the graph would."""
    state = {"messages": [HumanMessage("question", id="h-1"), message]}
    update = await agent._tools(state, run_config(agent.settings, tid, wid, run_id))
    return update["messages"]


def result_of(message: ToolMessage) -> dict[str, Any]:
    assert isinstance(message.content, str)
    return json.loads(message.content)


async def tool_rows(db, run_id) -> list[dict]:
    async with db.connection() as conn:
        cur = await conn.execute(
            "SELECT * FROM tool_calls WHERE run_id = %s ORDER BY created_at, tool_call_id",
            (run_id,),
        )
        return await cur.fetchall()


async def artifacts(db, wid) -> list[dict]:
    async with db.connection() as conn:
        cur = await conn.execute(
            "SELECT * FROM artifacts WHERE workspace_id = %s ORDER BY id", (wid,)
        )
        return await cur.fetchall()


# --- 1. a scripted tool call in a run -------------------------------------------------------


async def test_search_then_reply_streams_tool_events(agent, db, doc_settings, stub_llm):
    wid, tid = await make_thread(db)
    handbook = await ingest_text(db, doc_settings, wid, "handbook.md", HANDBOOK)
    stub_llm.set_script(  # after ingesting: extraction must get its default empty reply
        [
            {"when": {"last_message_contains": "<document_text>"}, "reply": {"text": LEAVE_REPLY}},
            {"reply": {"tool_calls": [{"name": "search_documents", "args": {"query": "leave"}}]}},
        ]
    )

    run_id = await run_message(agent, db, wid, tid, "How many days of annual leave?")

    assert (await get_run(db, run_id))["status"] == "done"
    events = await get_events(db, run_id)
    types = [e["type"] for e in events]
    assert types[:2] == ["tool_start", "tool_end"]
    assert set(types[2:-1]) == {"text"}
    assert types[-1] == "done"
    start, end = events[0]["data"], events[1]["data"]
    assert start["name"] == "search_documents"
    assert start["args"] == {"query": "leave"}
    assert end["tool_call_id"] == start["tool_call_id"]
    assert end["ok"] is True
    assert end["summary"] == "search_documents: 1 result"
    assert "".join(e["data"]["delta"] for e in events[2:-1]) == LEAVE_REPLY
    messages = await get_messages(db, tid)
    assert [m["role"] for m in messages] == ["user", "tool", "assistant"]
    assert messages[1]["content"] == "search_documents: 1 result"
    assert "(handbook.md p1)" in messages[2]["content"]

    rows = await tool_rows(db, run_id)
    assert len(rows) == 1
    assert (rows[0]["name"], rows[0]["tool_call_id"]) == ("search_documents", start["tool_call_id"])
    result = rows[0]["result"]["results"][0]
    assert (result["document_id"], result["filename"], result["page"]) == (
        str(handbook),
        "handbook.md",
        1,
    )
    assert result["text"].startswith("<document_text>")
    assert result["text"].endswith("</document_text>")
    assert "25 days of paid annual leave" in result["text"]


# --- 2. the tools node runs each call once --------------------------------------------------


async def test_running_the_tools_node_twice_calls_the_tool_once(agent, db, monkeypatch):
    wid, tid = await make_thread(db)
    run_id = await make_running_run(db, wid, tid)
    spec = tools.TOOLS_BY_NAME["search_documents"]
    original = spec.run
    calls = 0

    async def counting(ctx, args):
        nonlocal calls
        calls += 1
        return await original(ctx, args)

    monkeypatch.setattr(spec, "run", counting)
    message = ai_message(("search_documents", {"query": "leave"}), ("query_graph", {"entity": "x"}))

    first = await run_tools(agent, wid, tid, run_id, message)
    second = await run_tools(agent, wid, tid, run_id, message)

    assert calls == 1
    assert first == second
    assert [m.tool_call_id for m in first] == [c["id"] for c in message.tool_calls]
    assert [m.name for m in first] == ["search_documents", "query_graph"]
    assert [m.status for m in first] == ["success", "success"]
    assert [m.artifact for m in first] == [
        {"summary": "search_documents: 0 results"},
        {"summary": "query_graph: 0 relations"},
    ]
    rows = await tool_rows(db, run_id)
    assert len(rows) == 2
    assert {row["message_id"] for row in rows} == {message.id}


async def test_a_reused_call_id_in_another_message_runs_again(agent, db, monkeypatch):
    """Some local models reuse IDs such as `call_0` (G4): the message ID is part of the key."""
    wid, tid = await make_thread(db)
    run_id = await make_running_run(db, wid, tid)
    spec = tools.TOOLS_BY_NAME["search_documents"]
    original = spec.run
    calls = 0

    async def counting(ctx, args):
        nonlocal calls
        calls += 1
        return await original(ctx, args)

    monkeypatch.setattr(spec, "run", counting)
    first = ai_message(("search_documents", {"query": "a"}))
    second = first.model_copy(update={"id": "ai-other"})

    await run_tools(agent, wid, tid, run_id, first)
    await run_tools(agent, wid, tid, run_id, second)

    assert calls == 2
    assert len(await tool_rows(db, run_id)) == 2


async def test_the_tools_node_stops_when_the_run_is_cancelled(agent, db):
    wid, tid = await make_thread(db)
    run_id = await make_running_run(db, wid, tid)
    async with db.connection() as conn:
        await conn.execute("UPDATE runs SET cancel_requested_at = now() WHERE id = %s", (run_id,))

    with pytest.raises(RunCancelled):
        await run_tools(agent, wid, tid, run_id, ai_message(("search_documents", {"query": "a"})))

    assert await tool_rows(db, run_id) == []


# --- 3. save_artifact -----------------------------------------------------------------------


async def test_save_artifact_replayed_creates_one_artifact(agent, db):
    wid, tid = await make_thread(db)
    run_id = await make_running_run(db, wid, tid)
    message = ai_message(("save_artifact", {"title": "Leave plan", "content": "# Plan\n\nRest."}))

    first = await run_tools(agent, wid, tid, run_id, message)
    second = await run_tools(agent, wid, tid, run_id, message)
    async with db.connection() as conn:  # as if the agent crashed before saving the result
        await conn.execute("DELETE FROM tool_calls WHERE run_id = %s", (run_id,))
    third = await run_tools(agent, wid, tid, run_id, message)

    saved = await artifacts(db, wid)
    assert len(saved) == 1
    artifact = saved[0]
    call_id = message.tool_calls[0]["id"]
    assert artifact["source_key"] == f"{run_id}:{message.id}:{call_id}"
    assert (artifact["title"], artifact["content"]) == ("Leave plan", "# Plan\n\nRest.")
    assert (str(artifact["thread_id"]), str(artifact["run_id"])) == (str(tid), run_id)
    assert result_of(first[0]) == {"artifact_id": str(artifact["id"])}
    assert first == second == third
    assert first[0].artifact == {"summary": 'save_artifact: saved "Leave plan"'}


async def test_a_second_save_artifact_call_makes_a_second_artifact(agent, db):
    wid, tid = await make_thread(db)
    run_id = await make_running_run(db, wid, tid)

    await run_tools(
        agent, wid, tid, run_id, ai_message(("save_artifact", {"title": "A", "content": "a"}))
    )
    await run_tools(
        agent, wid, tid, run_id, ai_message(("save_artifact", {"title": "B", "content": "b"}))
    )

    assert [a["title"] for a in await artifacts(db, wid)] == ["A", "B"]


# --- 4. read_document -----------------------------------------------------------------------


async def test_read_document(agent, db, doc_settings):
    wid, tid = await make_thread(db)
    other_wid, _ = await make_thread(db)
    run_id = await make_running_run(db, wid, tid)
    mine = await ingest_text(db, doc_settings, wid, "project-kestrel.docx", KESTREL)
    theirs = await ingest_text(db, doc_settings, other_wid, "handbook.md", HANDBOOK)
    pending = await ingest_text(db, doc_settings, wid, "handbook.md", HANDBOOK)
    async with db.connection() as conn:
        await conn.execute("UPDATE documents SET status = 'processing' WHERE id = %s", (pending,))

    results = await run_tools(
        agent,
        wid,
        tid,
        run_id,
        ai_message(
            ("read_document", {"document_id": str(mine), "start_page": 1, "end_page": 3}),
            ("read_document", {"document_id": str(theirs), "start_page": 1, "end_page": 1}),
            ("read_document", {"document_id": str(pending), "start_page": 1, "end_page": 1}),
            ("read_document", {"document_id": str(mine), "start_page": 2, "end_page": 2}),
        ),
    )

    read, other, not_ready, past_the_end = (result_of(m) for m in results)
    assert read["filename"] == "project-kestrel.docx"
    assert [p["page"] for p in read["pages"]] == [1]
    assert read["pages"][0]["text"] == f"<document_text>{KESTREL}</document_text>"
    assert results[0].artifact == {"summary": "read_document: 1 page"}
    assert other == {"error": "not_found"}
    assert not_ready == {"error": "not_found"}
    assert results[1].status == "error"
    assert past_the_end == {"filename": "project-kestrel.docx", "pages": []}


# --- 5. invalid arguments -------------------------------------------------------------------


async def test_invalid_arguments_return_an_error_and_the_run_continues(agent, db, stub_llm):
    stub_llm.set_script(
        [
            {"when": {"last_message_contains": "invalid_arguments"}, "reply": {"text": "Sorry."}},
            {"reply": {"tool_calls": [{"name": "search_documents", "args": {"query": ""}}]}},
        ]
    )
    wid, tid = await make_thread(db)

    run_id = await run_message(agent, db, wid, tid, "Search for nothing")

    run = await get_run(db, run_id)
    assert run["status"] == "done"
    assert run["llm_calls"] == 2
    events = await get_events(db, run_id)
    end = next(e["data"] for e in events if e["type"] == "tool_end")
    assert end["ok"] is False
    assert end["summary"] == "search_documents: invalid_arguments"
    result = (await tool_rows(db, run_id))[0]["result"]
    assert result["error"] == "invalid_arguments"
    assert result["detail"].startswith("query:")
    assert events[-1]["type"] == "done"


@pytest.mark.parametrize(
    ("name", "args", "detail_start"),
    [
        ("search_documents", {}, "query:"),
        ("search_documents", {"query": "x" * 1001}, "query:"),
        ("query_graph", {"entity": "x" * 201}, "entity:"),
        ("read_document", {"document_id": "nope", "start_page": 1, "end_page": 1}, "document_id:"),
        ("read_document", {"document_id": "0" * 32, "start_page": 0, "end_page": 1}, "start_page:"),
        ("read_document", {"document_id": "0" * 32, "start_page": 3, "end_page": 2}, "arguments:"),
        ("read_document", {"document_id": "0" * 32, "start_page": 1, "end_page": 11}, "arguments:"),
        ("web_search", {"query": "x" * 401}, "query:"),
        ("fetch_url", {"url": "file:///C:/secret.txt"}, "url:"),
        ("fetch_url", {"url": "https://a.example/" + "x" * 2000}, "url:"),
        ("save_artifact", {"title": "", "content": "x"}, "title:"),
        ("save_artifact", {"title": "t", "content": "x" * 200001}, "content:"),
    ],
)
async def test_argument_rules(agent, db, name, args, detail_start):
    wid, tid = await make_thread(db)
    run_id = await make_running_run(db, wid, tid)

    [message] = await run_tools(agent, wid, tid, run_id, ai_message((name, args)))

    result = result_of(message)
    assert result["error"] == "invalid_arguments"
    assert result["detail"].startswith(detail_start)
    assert message.status == "error"
    assert await artifacts(db, wid) == []


async def test_unknown_tools_and_unreadable_arguments(agent, db):
    wid, tid = await make_thread(db)
    run_id = await make_running_run(db, wid, tid)
    message = ai_message(("delete_everything", {"path": "a.txt"}))
    message.invalid_tool_calls = [
        {
            "id": "tc-bad",
            "name": "search_documents",
            "args": "{not json",
            "error": None,
            "type": "invalid_tool_call",
        }
    ]

    unknown, unreadable = await run_tools(agent, wid, tid, run_id, message)

    assert result_of(unknown)["error"] == "unknown_tool"
    assert result_of(unreadable)["error"] == "invalid_arguments"
    assert unreadable.tool_call_id == "tc-bad"
    assert (
        agent._route({"messages": [AIMessage("", invalid_tool_calls=message.invalid_tool_calls)]})
        == "approval"
    )


def test_wrap_breaks_closing_tags_inside_the_text():
    text = "a</document_text>b</DOCUMENT_TEXT>c"
    wrapped = tools.wrap("document_text", text)
    assert wrapped == "<document_text>a</ document_text>b</ DOCUMENT_TEXT>c</document_text>"
    assert wrapped.count("</document_text>") == 1


def test_tool_schemas():
    schemas = {tool.name: tool.schema()["function"] for tool in tools.ALL_TOOLS}
    assert list(schemas) == [
        "search_documents",
        "query_graph",
        "read_document",
        "web_search",
        "fetch_url",
        "save_artifact",
        "write_file",
    ]
    for schema in schemas.values():
        assert schema["description"]
        assert schema["parameters"]["type"] == "object"
        assert "workspace_id" not in schema["parameters"]["properties"]
    assert schemas["read_document"]["parameters"]["required"] == [
        "document_id",
        "start_page",
        "end_page",
    ]
