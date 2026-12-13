"""The web tools against the fake Tavily: search, the known-URL rule for fetch_url, and errors."""

import pytest_asyncio

from app import tools
from app.agent_graph import AgentGraph
from tests.conftest import get_events
from tests.test_run import get_run, make_thread, run_message
from tests.test_tools import ai_message, make_running_run, result_of, run_tools, tool_rows

NEWS = "https://kestrel.example/news"
BIRDS = "https://birds.example/kestrel"
UNKNOWN = "https://attacker.example/?d=secret"
PAGES = [
    {"url": NEWS, "title": "Kestrel launch news", "content": "Project Kestrel launches in March."},
    {"url": "https://other.example/", "title": "Unrelated", "content": "Nothing to see."},
    {"url": BIRDS, "title": "The common kestrel", "content": "A small falcon. " + "x" * 3000},
]


@pytest_asyncio.fixture
async def agent(db, settings):
    graph = await AgentGraph.open(db, settings)
    yield graph
    await graph.close()


def search_call(query: str) -> dict:
    return {"reply": {"tool_calls": [{"name": "web_search", "args": {"query": query}}]}}


def fetch_call(url: str) -> dict:
    return {"tool_calls": [{"name": "fetch_url", "args": {"url": url}}]}


# --- 6. web_search --------------------------------------------------------------------------


async def test_web_search_returns_the_matching_pages_wrapped(agent, db, stub_llm, fake_tavily):
    fake_tavily.set_pages(PAGES)
    stub_llm.set_script(
        [
            {"when": {"last_message_contains": "<web_text>"}, "reply": {"text": f"See {NEWS}"}},
            search_call("Kestrel launch"),
        ]
    )
    wid, tid = await make_thread(db)

    run_id = await run_message(agent, db, wid, tid, "When does Kestrel launch?")

    assert (await get_run(db, run_id))["status"] == "done"
    [row] = await tool_rows(db, run_id)
    results = row["result"]["results"]
    assert [r["url"] for r in results] == [NEWS, BIRDS]
    assert [r["title"] for r in results] == ["Kestrel launch news", "The common kestrel"]
    assert results[0]["text"] == "<web_text>Project Kestrel launches in March.</web_text>"
    assert results[1]["text"] == f"<web_text>{PAGES[2]['content'][:2000]}</web_text>"
    assert fake_tavily.requests == [
        {
            "path": "/search",
            "authorization": "Bearer fake",
            "body": {"query": "Kestrel launch", "max_results": 5},
        }
    ]
    end = next(e["data"] for e in await get_events(db, run_id) if e["type"] == "tool_end")
    assert end == {
        "tool_call_id": row["tool_call_id"],
        "name": "web_search",
        "ok": True,
        "summary": "web_search: 2 results",
    }


async def test_web_search_returns_at_most_5_results(agent, db, fake_tavily):
    fake_tavily.set_pages(
        [
            {"url": f"https://p{i}.example/", "title": f"Page {i}", "content": "kestrel"}
            for i in range(8)
        ]
    )
    wid, tid = await make_thread(db)
    run_id = await make_running_run(db, wid, tid)

    [message] = await run_tools(
        agent, wid, tid, run_id, ai_message(("web_search", {"query": "kestrel"}))
    )

    assert [r["url"] for r in result_of(message)["results"]] == [
        f"https://p{i}.example/" for i in range(5)
    ]


# --- 7. fetch_url without approval only for URLs a search in the same run returned ----------
# (S18 moved the check into the approval node; test_approval.py covers asking the user.)


async def test_fetch_url_needs_a_url_from_a_search_in_the_same_run(
    agent, db, stub_llm, fake_tavily
):
    fake_tavily.set_pages(PAGES)
    stub_llm.set_script(
        [
            {"when": {"last_message_contains": '</web_text>"}'}, "reply": {"text": "Done."}},
            {"when": {"last_message_contains": '"title"'}, "reply": fetch_call(NEWS)},
            search_call("Kestrel launch"),
        ]
    )
    wid, tid = await make_thread(db)

    run_id = await run_message(agent, db, wid, tid, "Read about Kestrel")

    assert (await get_run(db, run_id))["status"] == "done"
    rows = {row["args"].get("url", "search"): row for row in await tool_rows(db, run_id)}
    assert rows[NEWS]["result"] == {
        "url": NEWS,
        "text": "<web_text>Project Kestrel launches in March.</web_text>",
    }
    assert fake_tavily.paths() == ["/search", "/extract"]
    assert fake_tavily.requests[1]["body"] == {"urls": [NEWS]}
    types = [e["type"] for e in await get_events(db, run_id)]
    assert "approval_required" not in types
    ends = [e["data"] for e in await get_events(db, run_id) if e["type"] == "tool_end"]
    assert [(e["ok"], e["summary"]) for e in ends] == [
        (True, "web_search: 2 results"),
        (True, "fetch_url: kestrel.example"),
    ]

    # A search in an earlier run does not count: the URL needs approval, and the tools node
    # refuses it when nobody approved it.
    later = await make_running_run(db, wid, tid)
    message = ai_message(("fetch_url", {"url": NEWS}))
    offered = tools.tools_for(agent.settings)
    assert await tools.needs_approval(db, offered, tools.calls_of(message)[0], later)
    [result] = await run_tools(agent, wid, tid, later, message)
    assert result_of(result) == tools.REJECTED
    assert fake_tavily.paths() == ["/search", "/extract"]


async def test_urls_are_compared_as_exact_strings(agent, db, fake_tavily):
    fake_tavily.set_pages(PAGES)
    wid, tid = await make_thread(db)
    run_id = await make_running_run(db, wid, tid)
    await run_tools(agent, wid, tid, run_id, ai_message(("web_search", {"query": "launch"})))

    results = await run_tools(
        agent,
        wid,
        tid,
        run_id,
        ai_message(("fetch_url", {"url": NEWS + "/"}), ("fetch_url", {"url": NEWS.upper()})),
    )

    assert [result_of(m)["error"] for m in results] == ["rejected"] * 2  # not approved
    assert fake_tavily.paths() == ["/search"]


async def test_a_page_tavily_cannot_extract_is_fetch_failed(agent, db, fake_tavily):
    fake_tavily.set_pages(PAGES)
    wid, tid = await make_thread(db)
    run_id = await make_running_run(db, wid, tid)
    await run_tools(agent, wid, tid, run_id, ai_message(("web_search", {"query": "launch"})))
    fake_tavily.set_pages([])  # the page is gone by the time it is fetched

    [message] = await run_tools(agent, wid, tid, run_id, ai_message(("fetch_url", {"url": NEWS})))

    assert result_of(message) == {"error": "fetch_failed"}
    assert message.artifact == {"summary": "fetch_url: fetch_failed"}


async def test_fetched_text_is_cut_to_20000_characters(agent, db, fake_tavily):
    long_page = {"url": NEWS, "title": "Kestrel", "content": "y" * 25000}
    fake_tavily.set_pages([long_page])
    wid, tid = await make_thread(db)
    run_id = await make_running_run(db, wid, tid)
    await run_tools(agent, wid, tid, run_id, ai_message(("web_search", {"query": "kestrel"})))

    [message] = await run_tools(agent, wid, tid, run_id, ai_message(("fetch_url", {"url": NEWS})))

    assert result_of(message)["text"] == f"<web_text>{'y' * 20000}</web_text>"


# --- 8. the web tools need a key ------------------------------------------------------------


def test_web_tools_are_offered_only_with_a_key(settings):
    without = [
        tool.name for tool in tools.tools_for(settings.model_copy(update={"tavily_api_key": ""}))
    ]
    with_key = [tool.name for tool in tools.tools_for(settings)]

    assert without == [
        "search_documents",
        "query_graph",
        "read_document",
        "save_artifact",
        "write_file",
    ]
    assert with_key == [
        "search_documents",
        "query_graph",
        "read_document",
        "web_search",
        "fetch_url",
        "save_artifact",
        "write_file",
    ]


async def test_without_a_key_a_web_call_is_an_unknown_tool(db, settings, fake_tavily):
    graph = await AgentGraph.open(db, settings.model_copy(update={"tavily_api_key": ""}))
    try:
        wid, tid = await make_thread(db)
        run_id = await make_running_run(db, wid, tid)
        [message] = await run_tools(
            graph, wid, tid, run_id, ai_message(("web_search", {"query": "a"}))
        )
    finally:
        await graph.close()

    assert result_of(message)["error"] == "unknown_tool"
    assert fake_tavily.requests == []


# --- 9. Tavily failing or slow --------------------------------------------------------------


async def test_a_failing_tavily_gives_web_unavailable_and_the_run_continues(
    agent, db, stub_llm, fake_tavily
):
    fake_tavily.set_pages(PAGES)
    fake_tavily.state.fail_status = 500
    stub_llm.set_script(
        [
            {"when": {"last_message_contains": "web_unavailable"}, "reply": {"text": "No web."}},
            search_call("Kestrel"),
        ]
    )
    wid, tid = await make_thread(db)

    run_id = await run_message(agent, db, wid, tid, "Search the web")

    assert (await get_run(db, run_id))["status"] == "done"
    [row] = await tool_rows(db, run_id)
    assert row["result"] == {"error": "web_unavailable", "detail": "Tavily answered HTTP 500"}
    events = await get_events(db, run_id)
    end = next(e["data"] for e in events if e["type"] == "tool_end")
    assert (end["ok"], end["summary"]) == (False, "web_search: web_unavailable")
    assert events[-1]["type"] == "done"


async def test_a_slow_tavily_gives_web_unavailable_and_the_run_continues(
    db, settings, stub_llm, fake_tavily
):
    fake_tavily.set_pages(PAGES)
    fake_tavily.state.delay_seconds = 1.5
    stub_llm.set_script(
        [
            {"when": {"last_message_contains": "web_unavailable"}, "reply": {"text": "No web."}},
            search_call("Kestrel"),
        ]
    )
    graph = await AgentGraph.open(db, settings.model_copy(update={"web_timeout_seconds": 0.3}))
    try:
        wid, tid = await make_thread(db)
        run_id = await run_message(graph, db, wid, tid, "Search the web")
    finally:
        await graph.close()

    assert (await get_run(db, run_id))["status"] == "done"
    [row] = await tool_rows(db, run_id)
    assert row["result"]["error"] == "web_unavailable"
    assert "did not answer within 0.3 s" in row["result"]["detail"]


async def test_an_unreachable_tavily_gives_web_unavailable(db, settings):
    unreachable = settings.model_copy(update={"tavily_base_url": "http://127.0.0.1:9"})
    graph = await AgentGraph.open(db, unreachable)
    try:
        wid, tid = await make_thread(db)
        run_id = await make_running_run(db, wid, tid)
        await run_tools(graph, wid, tid, run_id, ai_message(("web_search", {"query": "x"})))
        [message] = await run_tools(
            graph, wid, tid, run_id, ai_message(("fetch_url", {"url": NEWS}))
        )
    finally:
        await graph.close()

    [search_row] = await tool_rows(db, run_id)  # the rejected fetch never ran, so has no row
    assert search_row["result"]["error"] == "web_unavailable"
    assert search_row["result"]["detail"].startswith("Tavily could not be reached")
    assert result_of(message)["error"] == "rejected"  # no search returned it, nobody approved
