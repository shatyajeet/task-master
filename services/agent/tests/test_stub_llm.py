"""The stub LLM, checked through ChatOpenAI (the client the agent really uses)."""

import json
import os
import socket
import subprocess
import sys
import time
from functools import reduce
from pathlib import Path

import httpx
import pytest
from langchain_core.messages import AIMessageChunk, HumanMessage, SystemMessage

from app.llm import chat_model

AGENT_DIR = Path(__file__).resolve().parents[1]
JSON_MODE = {"response_format": {"type": "json_object"}}


@pytest.fixture
def model(settings):
    return chat_model(settings)


async def stream(model, *args, **kwargs) -> list[AIMessageChunk]:
    return [chunk async for chunk in model.astream(*args, **kwargs)]


async def test_chat_model_uses_the_fixed_settings(model):
    assert model.temperature == 0
    assert model.seed == 7
    assert model.max_retries == 2
    assert model.request_timeout == 120


async def test_default_reply_is_stub_reply_streaming_or_not(model, stub_llm):
    assert (await model.ainvoke("hi")).text == "stub reply"
    chunks = await stream(model, "hi")
    assert "".join(c.text for c in chunks) == "stub reply"
    assert stub_llm.request_count == 2


async def test_default_json_mode_reply_is_an_empty_extraction(model):
    expected = {"entities": [], "relations": []}
    assert json.loads((await model.ainvoke("hi", **JSON_MODE)).text) == expected
    chunks = await stream(model, "hi", **JSON_MODE)
    assert json.loads("".join(c.text for c in chunks)) == expected


async def test_text_reply_arrives_in_4_character_chunks(model, stub_llm):
    stub_llm.set_script([{"reply": {"text": "abcdefghij"}}])
    assert (await model.ainvoke("hi")).text == "abcdefghij"
    pieces = [c.text for c in await stream(model, "hi") if c.text]
    assert pieces == ["abcd", "efgh", "ij"]


async def test_json_reply_both_ways(model, stub_llm):
    stub_llm.set_script([{"reply": {"json": {"a": [1, 2], "b": "é"}}}])
    assert json.loads((await model.ainvoke("hi")).text) == {"a": [1, 2], "b": "é"}
    chunks = await stream(model, "hi")
    assert json.loads("".join(c.text for c in chunks)) == {"a": [1, 2], "b": "é"}


async def test_json_reply_fills_in_the_first_chunk_id_of_the_last_message(model, stub_llm):
    reply = {"relations": [{"chunk_id": "$chunk_id", "type": "$chunk_id is kept inside text"}]}
    stub_llm.set_script([{"reply": {"json": reply}}])
    batch = '<chunk id="0192-a">first</chunk>\n<chunk id="0192-b">second</chunk>'
    expected = {"relations": [{"chunk_id": "0192-a", "type": "$chunk_id is kept inside text"}]}
    assert json.loads((await model.ainvoke(batch, **JSON_MODE)).text) == expected
    chunks = await stream(model, batch, **JSON_MODE)
    assert json.loads("".join(c.text for c in chunks)) == expected
    # Only the last message counts; with no chunk there, the placeholder stays.
    earlier = [HumanMessage(batch), HumanMessage("no chunks here")]
    assert json.loads((await model.ainvoke(earlier, **JSON_MODE)).text) == reply


async def test_tool_call_reply_both_ways_with_counting_ids(model, stub_llm):
    stub_llm.set_script(
        [
            {
                "reply": {
                    "tool_calls": [
                        {"name": "search", "args": {"query": "kestrel budget", "limit": 3}},
                        {"name": "list_documents", "args": {}},
                    ]
                }
            }
        ]
    )
    message = await model.ainvoke("hi")
    # IDs count up per server and /__reset keeps the count, so start from where it stands.
    first = int(message.tool_calls[0]["id"].removeprefix("call_"))
    assert [(c["id"], c["name"], c["args"]) for c in message.tool_calls] == [
        (f"call_{first}", "search", {"query": "kestrel budget", "limit": 3}),
        (f"call_{first + 1}", "list_documents", {}),
    ]
    assert message.text == ""

    chunks = await stream(model, "hi")
    whole = reduce(lambda a, b: a + b, chunks)
    assert [(c["id"], c["name"], c["args"]) for c in whole.tool_calls] == [
        (f"call_{first + 2}", "search", {"query": "kestrel budget", "limit": 3}),
        (f"call_{first + 3}", "list_documents", {}),
    ]
    assert whole.response_metadata["finish_reason"] == "tool_calls"
    assert len(chunks) > 4  # the arguments were split up


async def test_first_matching_rule_wins(model, stub_llm):
    stub_llm.set_script(
        [
            {"when": {"last_message_contains": "alpha"}, "reply": {"text": "first"}},
            {"when": {"last_message_contains": "alpha"}, "reply": {"text": "second"}},
            {"reply": {"text": "anything"}},
        ]
    )
    assert (await model.ainvoke("an alpha message")).text == "first"
    assert (await model.ainvoke("a beta message")).text == "anything"


async def test_last_message_contains_looks_only_at_the_last_message(model, stub_llm):
    stub_llm.set_script([{"when": {"last_message_contains": "needle"}, "reply": {"text": "found"}}])
    first = [HumanMessage("a needle"), SystemMessage("x"), HumanMessage("plain")]
    last = [HumanMessage("plain"), HumanMessage("a needle")]
    assert (await model.ainvoke(first)).text == "stub reply"
    assert (await model.ainvoke(last)).text == "found"


async def test_json_mode_condition_matches_both_ways(model, stub_llm):
    stub_llm.set_script(
        [
            {"when": {"json_mode": True}, "reply": {"json": {"mode": "json"}}},
            {"when": {"json_mode": False}, "reply": {"text": "plain"}},
        ]
    )
    assert json.loads((await model.ainvoke("hi", **JSON_MODE)).text) == {"mode": "json"}
    assert (await model.ainvoke("hi")).text == "plain"


async def test_delay_ms_delays_the_reply(model, stub_llm):
    stub_llm.set_script([{"reply": {"text": "slow"}, "delay_ms": 300}])
    started = time.monotonic()
    await model.ainvoke("hi")
    assert time.monotonic() - started >= 0.28


async def test_chunk_delay_ms_spreads_a_streamed_reply_out(model, stub_llm):
    stub_llm.set_script([{"reply": {"text": "abcdefghijkl"}, "chunk_delay_ms": 150}])
    started = time.monotonic()
    arrivals: list[float] = []
    async for chunk in model.astream("hi"):
        if chunk.text:
            arrivals.append(time.monotonic() - started)
    # Three pieces: no pause before the first, then two of 150 ms.
    assert len(arrivals) == 3
    assert arrivals[0] < 0.14
    assert arrivals[2] - arrivals[0] >= 0.28


async def test_models_and_control_routes(stub_llm):
    async with httpx.AsyncClient(base_url=stub_llm.url) as client:
        models = (await client.get("/v1/models")).json()
        assert [m["id"] for m in models["data"]] == ["stub"]

        reply = await client.post("/__script", json=[{"reply": {"text": "swapped"}}])
        assert reply.json() == {"rules": 1}
        body = {"model": "stub", "messages": [{"role": "user", "content": "hi"}]}
        completion = (await client.post("/v1/chat/completions", json=body)).json()
        assert completion["choices"][0]["message"]["content"] == "swapped"

        assert (await client.get("/__requests")).json() == {"count": 1}
        assert (await client.post("/__reset")).json() == {"count": 0}
        assert (await client.get("/__requests")).json() == {"count": 0}

        bad = await client.post("/__script", json={"not": "a list"})
        assert bad.status_code == 400


async def test_running_as_a_process_serves_the_script_file():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    script = AGENT_DIR / "tests" / "scripts" / "default.json"
    env = {**os.environ, "PYTHONPATH": f"{AGENT_DIR};{AGENT_DIR.parents[1]}"}
    process = subprocess.Popen(
        [sys.executable, "-m", "tests.stub_llm", "--port", str(port), "--script", str(script)],
        cwd=AGENT_DIR,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
            for _ in range(100):
                try:
                    models = await client.get("/v1/models")
                    break
                except httpx.TransportError:
                    time.sleep(0.1)
            else:
                pytest.fail("the stub LLM process did not answer")
            assert models.status_code == 200
    finally:
        process.terminate()
        process.wait(timeout=10)
