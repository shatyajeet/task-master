"""A stub LLM: an OpenAI-compatible server whose replies come from a script.

Run it with `python -m tests.stub_llm --port 8099 --script <file>`, or start it in-process with
`run_in_thread()` (the pytest fixtures do). It listens on 127.0.0.1 only.

A script is a JSON list of rules,
`{"when": {...}, "reply": {...}, "delay_ms": 0, "chunk_delay_ms": 0}`:

- `when.last_message_contains`: the last message's text contains this string.
- `when.json_mode`: the request does (true) or does not (false) ask for JSON output.
- `reply` is `{"text": "..."}`, `{"tool_calls": [{"name": "...", "args": {...}}]}` or
  `{"json": {...}}`.
- In a `json` reply, any string equal to `$chunk_id` becomes the ID of the first
  `<chunk id="...">` in the last message, so an extraction reply can name a real chunk (S24).
  With no chunk there, it stays as it is.
- `delay_ms` waits before the reply starts. `chunk_delay_ms` waits before each streamed chunk of
  text or tool call arguments after the first, so a reply can arrive slowly (S21's reload test).

The first matching rule wins. With no match, a JSON-mode request gets an empty extraction and
any other request gets the text `stub reply`. Tool call IDs are `call_0`, `call_1`, ... counting
up per server. Streamed text (and tool call arguments) arrives in 4-character chunks.

Control routes: `POST /__script` swaps the script, `GET /__requests` returns
`{"count": <completion requests so far>}` and `POST /__reset` sets that count to 0.
"""

import argparse
import asyncio
import json
import re
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.serve import LOOP_FACTORY, run_in_loop

HOST = "127.0.0.1"
CHUNK_SIZE = 4
DEFAULT_JSON: dict[str, Any] = {"entities": [], "relations": []}
DEFAULT_TEXT = "stub reply"
CHUNK_ID_PLACEHOLDER = "$chunk_id"
CHUNK_ID_PATTERN = re.compile(r'<chunk id="([^"]+)">')


def message_text(message: dict[str, Any]) -> str:
    """The text of a chat message, whether `content` is a string or a list of parts."""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""


def is_json_mode(body: dict[str, Any]) -> bool:
    response_format = body.get("response_format")
    return isinstance(response_format, dict) and response_format.get("type") in (
        "json_object",
        "json_schema",
    )


def rule_matches(rule: dict[str, Any], body: dict[str, Any]) -> bool:
    when = rule.get("when") or {}
    if "json_mode" in when and bool(when["json_mode"]) != is_json_mode(body):
        return False
    if "last_message_contains" in when:
        messages = body.get("messages") or []
        last = message_text(messages[-1]) if messages else ""
        if str(when["last_message_contains"]) not in last:
            return False
    return True


def fill_chunk_id(value: Any, chunk_id: str) -> Any:
    """`value` with every string equal to `$chunk_id` replaced by `chunk_id`."""
    if value == CHUNK_ID_PLACEHOLDER:
        return chunk_id
    if isinstance(value, dict):
        return {key: fill_chunk_id(item, chunk_id) for key, item in value.items()}
    if isinstance(value, list):
        return [fill_chunk_id(item, chunk_id) for item in value]
    return value


def json_reply(value: Any, body: dict[str, Any]) -> str:
    messages = body.get("messages") or []
    found = CHUNK_ID_PATTERN.search(message_text(messages[-1]) if messages else "")
    return json.dumps(fill_chunk_id(value, found.group(1)) if found else value)


def pieces(text: str) -> list[str]:
    return [text[i : i + CHUNK_SIZE] for i in range(0, len(text), CHUNK_SIZE)]


def sse(data: dict[str, Any] | str) -> str:
    return f"data: {data if isinstance(data, str) else json.dumps(data)}\n\n"


class StubState:
    def __init__(self, script: list[dict[str, Any]] | None = None) -> None:
        self.script: list[dict[str, Any]] = script or []
        self.requests = 0
        self._call_ids = 0
        self._completion_ids = 0

    def next_call_id(self) -> str:
        call_id = f"call_{self._call_ids}"
        self._call_ids += 1
        return call_id

    def next_completion_id(self) -> str:
        self._completion_ids += 1
        return f"chatcmpl-stub-{self._completion_ids}"

    def pick(self, body: dict[str, Any]) -> dict[str, Any]:
        """The first matching rule's reply, or the default for this kind of request."""
        for rule in self.script:
            if rule_matches(rule, body):
                return rule
        if is_json_mode(body):
            return {"reply": {"json": DEFAULT_JSON}}
        return {"reply": {"text": DEFAULT_TEXT}}


def check_script(script: Any) -> list[dict[str, Any]]:
    if not isinstance(script, list) or not all(isinstance(rule, dict) for rule in script):
        raise ValueError("a script is a JSON list of rules")
    for rule in script:
        reply = rule.get("reply")
        if not isinstance(reply, dict) or not ({"text", "tool_calls", "json"} & reply.keys()):
            raise ValueError("every rule needs a reply with text, tool_calls or json")
    return script


def load_script(path: Path) -> list[dict[str, Any]]:
    return check_script(json.loads(path.read_text("utf-8")))


def create_app(script: list[dict[str, Any]] | None = None) -> FastAPI:
    app = FastAPI(title="TaskMaster stub LLM")
    state = StubState(check_script(script or []))
    app.state.stub = state

    @app.get("/v1/models")
    async def models() -> dict[str, Any]:
        return {
            "object": "list",
            "data": [{"id": "stub", "object": "model", "created": 0, "owned_by": "stub"}],
        }

    @app.post("/v1/chat/completions")
    async def completions(request: Request):
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "body is not JSON") from None
        if not isinstance(body, dict):
            raise HTTPException(400, "body is not a JSON object")
        state.requests += 1
        rule = state.pick(body)
        reply = rule["reply"]
        if rule.get("delay_ms"):
            await asyncio.sleep(rule["delay_ms"] / 1000)

        text: str | None = None
        tool_calls: list[dict[str, Any]] = []
        if "tool_calls" in reply:
            for call in reply["tool_calls"]:
                tool_calls.append(
                    {
                        "id": state.next_call_id(),
                        "name": call["name"],
                        "arguments": json.dumps(call.get("args", {})),
                    }
                )
        elif "json" in reply:
            text = json_reply(reply["json"], body)
        else:
            text = str(reply["text"])

        completion_id = state.next_completion_id()
        model = body.get("model") or "stub"
        created = int(time.time())
        finish = "tool_calls" if tool_calls else "stop"
        usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}

        if not body.get("stream"):
            message: dict[str, Any] = {"role": "assistant", "content": text}
            if tool_calls:
                message["tool_calls"] = [
                    {
                        "id": c["id"],
                        "type": "function",
                        "function": {"name": c["name"], "arguments": c["arguments"]},
                    }
                    for c in tool_calls
                ]
            return JSONResponse(
                {
                    "id": completion_id,
                    "object": "chat.completion",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                    "usage": usage,
                }
            )

        def chunk(delta: dict[str, Any], finish_reason: str | None = None) -> str:
            return sse(
                {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
                }
            )

        chunk_delay = (rule.get("chunk_delay_ms") or 0) / 1000
        first = True

        async def pause() -> None:
            nonlocal first
            if chunk_delay and not first:
                await asyncio.sleep(chunk_delay)
            first = False

        async def stream() -> AsyncIterator[str]:
            yield chunk({"role": "assistant", "content": "" if text is not None else None})
            for piece in pieces(text or ""):
                await pause()
                yield chunk({"content": piece})
            for index, call in enumerate(tool_calls):
                yield chunk(
                    {
                        "tool_calls": [
                            {
                                "index": index,
                                "id": call["id"],
                                "type": "function",
                                "function": {"name": call["name"], "arguments": ""},
                            }
                        ]
                    }
                )
                for piece in pieces(call["arguments"]):
                    await pause()
                    yield chunk(
                        {"tool_calls": [{"index": index, "function": {"arguments": piece}}]}
                    )
            yield chunk({}, finish)
            options = body.get("stream_options")
            if isinstance(options, dict) and options.get("include_usage"):
                yield sse(
                    {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model,
                        "choices": [],
                        "usage": usage,
                    }
                )
            yield sse("[DONE]")

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.post("/__script")
    async def set_script(request: Request) -> dict[str, int]:
        try:
            state.script = check_script(await request.json())
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        return {"rules": len(state.script)}

    @app.get("/__requests")
    async def requests_so_far() -> dict[str, int]:
        return {"count": state.requests}

    @app.post("/__reset")
    async def reset() -> dict[str, int]:
        state.requests = 0
        return {"count": 0}

    return app


class StubServer:
    """The stub LLM running in a background thread of this process, on a free port."""

    def __init__(self, script: list[dict[str, Any]] | None = None) -> None:
        self.app = create_app(script)
        self.state: StubState = self.app.state.stub
        config = uvicorn.Config(self.app, host=HOST, port=0, log_level="warning")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self._run, name="stub-llm", daemon=True)
        self.url = ""

    def _run(self) -> None:
        # The same loop the real services use (G12).
        with asyncio.Runner(loop_factory=LOOP_FACTORY) as runner:
            runner.run(self.server.serve())

    def start(self) -> StubServer:
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if not self.thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("the stub LLM did not start")
            time.sleep(0.01)
        port = self.server.servers[0].sockets[0].getsockname()[1]
        self.url = f"http://{HOST}:{port}"
        return self

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)

    @property
    def base_url(self) -> str:
        """The value for LLM_BASE_URL."""
        return f"{self.url}/v1"

    def set_script(self, script: list[dict[str, Any]]) -> None:
        self.state.script = check_script(script)

    @property
    def request_count(self) -> int:
        return self.state.requests

    def reset(self) -> None:
        self.state.script = []
        self.state.requests = 0


def run_in_thread(script: list[dict[str, Any]] | None = None) -> StubServer:
    return StubServer(script).start()


def main() -> None:
    parser = argparse.ArgumentParser(description="TaskMaster stub LLM")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--script", type=Path, help="a JSON file holding a list of rules")
    args = parser.parse_args()
    app = create_app(load_script(args.script) if args.script else [])
    config = uvicorn.Config(app, host=HOST, port=args.port, log_level="info")
    run_in_loop(uvicorn.Server(config).serve())


if __name__ == "__main__":
    main()
