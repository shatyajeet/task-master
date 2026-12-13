"""The `run` and `resume` job handler: runs the agent graph for one run and writes its events.

A run streams `text`, `tool_start` and `tool_end` events while the graph runs, and ends with exactly
one of `approval_required` (it pauses), `done`, `cancelled` or `error`. The run's new status and its
ending event are written in one transaction, so a stream that sees the status also sees the event.
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from typing import Any

from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)
from langgraph.types import Command, StateSnapshot
from psycopg import AsyncConnection
from psycopg.rows import DictRow

from app import events, jobs, tools
from app.agent_graph import AgentGraph, LimitReached, RunCancelled, last_ai_message, run_config
from app.db import Database, fetch_all, fetch_one
from app.events import TextBuffer
from app.jobs import Job

log = logging.getLogger("taskmaster.agent.run")

CANCELLED_TOOL_TEXT = "Cancelled by the user before this tool ran."
SUMMARY_LIMIT = 200


def register(agent: AgentGraph) -> None:
    """Register the handler for `run` and `resume` jobs. The lifespan hook calls this."""

    async def handler(db: Database, job: Job) -> None:
        await handle(agent, db, job)

    jobs.register_handler("run", handler)
    jobs.register_handler("resume", handler)


def text_of(content: Any) -> str:
    """A message's text, whether its content is a string or a list of parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part if isinstance(part, str) else str(part.get("text", ""))
            for part in content
            if isinstance(part, str) or (isinstance(part, dict) and part.get("type") == "text")
        )
    return ""


async def handle(agent: AgentGraph, db: Database, job: Job) -> None:
    run = await _start(db, job)
    if run is None:
        return  # the run was cancelled, or already handled: nothing to do
    config = run_config(agent.settings, run["thread_id"], run["workspace_id"], run["id"])
    state = await agent.graph.aget_state(config)
    graph_input = await _build_input(db, job["kind"], run, state)

    writer = _RunWriter(db, run, last_ai_message(state.values.get("messages", [])))
    remaining = agent.settings.run_time_limit_seconds - run["running_ms"] / 1000
    timeout = asyncio.timeout(remaining)
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        try:
            async with timeout:
                async for mode, chunk in agent.graph.astream(
                    graph_input, config, stream_mode=["messages", "updates"]
                ):
                    await writer.on_chunk(mode, chunk)
        finally:
            await _add_running_time(db, run["id"], loop.time() - started)
    except RunCancelled:
        await writer.finish("cancelled")
        return
    except LimitReached as error:
        await writer.finish("failed", error.code)
        return
    except TimeoutError:
        if not timeout.expired():
            await writer.discard()
            raise  # a timeout from somewhere else: the job is retried
        await writer.finish("failed", "time_limit")
        return
    except Exception:
        await writer.discard()
        raise

    state = await agent.graph.aget_state(config)
    if state.interrupts:
        await writer.pause(state)
    else:
        await writer.done(state)


async def _start(db: Database, job: Job) -> DictRow | None:
    """Move the run from `queued` to `running`, or pick up a run an earlier attempt started."""
    run_id = job["payload"]["run_id"]
    async with db.connection() as conn:
        run = await fetch_one(
            conn,
            "UPDATE runs SET status = 'running' WHERE id = %s AND status = 'queued' RETURNING *",
            (run_id,),
        )
        if run is None and job["attempts"] > 1:
            # An earlier attempt failed, or its worker stopped, after the run became `running`.
            run = await fetch_one(
                conn, "SELECT * FROM runs WHERE id = %s AND status = 'running'", (run_id,)
            )
        return run


async def _build_input(db: Database, kind: str, run: DictRow, state: StateSnapshot) -> Any:
    """The graph input. `None` continues from the checkpoint, where an earlier attempt left it."""
    if kind == "resume":
        if not state.interrupts:
            return None
        return Command(resume={"approve": run["approval_decision"]})

    messages: list[BaseMessage] = state.values.get("messages", [])
    seen = {message.id for message in messages if isinstance(message, HumanMessage)}
    async with db.connection() as conn:
        rows = await fetch_all(
            conn,
            "SELECT id, run_id, content FROM messages WHERE thread_id = %s AND role = 'user'"
            " ORDER BY created_at, id",
            (run["thread_id"],),
        )
    if any(row["run_id"] == run["id"] and str(row["id"]) in seen for row in rows):
        return None  # this run's message is already in the checkpoint
    closing = _close_tool_calls(messages)
    new = [
        HumanMessage(row["content"], id=str(row["id"]))
        for row in rows
        if str(row["id"]) not in seen
    ]
    return {"messages": [*closing, *new]}


def _close_tool_calls(messages: list[BaseMessage]) -> list[ToolMessage]:
    """A `ToolMessage` for every call of the last `AIMessage` that has no result.

    Only results after that message count: some local models reuse IDs such as `call_0` (G4).
    """
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if isinstance(message, AIMessage):
            answered = {
                later.tool_call_id
                for later in messages[index + 1 :]
                if isinstance(later, ToolMessage)
            }
            return [
                ToolMessage(CANCELLED_TOOL_TEXT, tool_call_id=call.id, name=call.name)
                for call in tools.calls_of(message)
                if call.id not in answered
            ]
    return []


async def _add_running_time(db: Database, run_id, seconds: float) -> None:
    async with db.connection() as conn:
        await conn.execute(
            "UPDATE runs SET running_ms = running_ms + %s WHERE id = %s",
            (round(seconds * 1000), run_id),
        )


class _RunWriter:
    """Turns the graph's stream into run events, and writes the run's ending."""

    def __init__(self, db: Database, run: DictRow, last_ai: AIMessage | None) -> None:
        self.db = db
        self.run = run
        self.last_ai = last_ai  # the calls an `approval` update lets through come from here
        self.buffer = TextBuffer(self._emit_text)
        self._conn: AsyncConnection[DictRow] | None = None  # the ending's transaction, if open

    async def _emit_text(self, text: str) -> None:
        await self._append("text", {"delta": text})

    async def _append(self, type: str, data: dict[str, Any]) -> None:
        if self._conn is not None:
            await events.append(self._conn, self.run["workspace_id"], self.run["id"], type, data)
            return
        async with self.db.connection() as conn:
            await events.append(conn, self.run["workspace_id"], self.run["id"], type, data)

    @contextlib.asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncConnection[DictRow]]:
        """One transaction that the buffered text is also flushed into."""
        async with self.db.connection() as conn:
            self._conn = conn
            try:
                yield conn
            finally:
                self._conn = None

    async def on_chunk(self, mode: str, chunk: Any) -> None:
        if mode == "messages":
            message, metadata = chunk
            if isinstance(message, AIMessageChunk) and metadata.get("langgraph_node") == "agent":
                await self.buffer.add(text_of(message.content))
        elif mode == "updates":
            for node, update in chunk.items():
                await self._on_update(node, update)

    async def _on_update(self, node: str, update: Any) -> None:
        messages = update.get("messages", []) if isinstance(update, dict) else []
        if node == "agent":
            self.last_ai = last_ai_message(messages) or self.last_ai
        elif node == "approval" and self.last_ai is not None:
            rejected = _rejected_calls(update, self.last_ai)
            calls = [call for call in tools.calls_of(self.last_ai) if call.id not in rejected]
            if calls:
                await self.buffer.flush()
                async with self._transaction():
                    for call in calls:
                        data = {"tool_call_id": call.id, "name": call.name, "args": call.args}
                        await self._append("tool_start", data)
        elif node == "tools":
            results = [message for message in messages if isinstance(message, ToolMessage)]
            if results:
                await self.buffer.flush()
                async with self._transaction() as conn:
                    for result in results:
                        await self._tool_end(conn, result)

    async def _tool_end(self, conn: AsyncConnection[DictRow], result: ToolMessage) -> None:
        # The tools node puts the summary in the message's artifact, which the model never sees.
        artifact = result.artifact if isinstance(result.artifact, dict) else {}
        summary = str(artifact.get("summary") or text_of(result.content))[:SUMMARY_LIMIT]
        await self._append(
            "tool_end",
            {
                "tool_call_id": result.tool_call_id,
                "name": result.name,
                "ok": result.status != "error",
                "summary": summary,
            },
        )
        await conn.execute(  # G15: the thread history keeps the step after events are deleted
            "INSERT INTO messages (workspace_id, thread_id, run_id, role, content, tool_name)"
            " VALUES (%s, %s, %s, 'tool', %s, %s)",
            (self.run["workspace_id"], self.run["thread_id"], self.run["id"], summary, result.name),
        )

    async def pause(self, state: StateSnapshot) -> None:
        """The graph stopped at the approval interrupt."""
        tool_calls: list[Any] = []
        for interrupt in state.interrupts:
            if isinstance(interrupt.value, dict):
                tool_calls.extend(interrupt.value.get("tool_calls", []))
        async with self._transaction() as conn:
            changed = await fetch_one(
                conn,
                "UPDATE runs SET status = 'awaiting_approval', approval_requested_at = now()"
                " WHERE id = %s AND status = 'running' RETURNING id",
                (self.run["id"],),
            )
            if changed is not None:
                await self.buffer.flush()
                await self._append("approval_required", {"tool_calls": tool_calls})

    async def done(self, state: StateSnapshot) -> None:
        """The graph reached its end: save the reply as the assistant message."""
        reply = last_ai_message(state.values.get("messages", []))
        if reply is None:
            raise RuntimeError("the graph ended without a reply")
        async with self._transaction() as conn:
            changed = await fetch_one(
                conn,
                "UPDATE runs SET status = 'done', finished_at = now()"
                " WHERE id = %s AND status = 'running' RETURNING id",
                (self.run["id"],),
            )
            if changed is None:
                return
            message = await fetch_one(
                conn,
                "INSERT INTO messages (workspace_id, thread_id, run_id, role, content)"
                " VALUES (%s, %s, %s, 'assistant', %s) RETURNING id",
                (
                    self.run["workspace_id"],
                    self.run["thread_id"],
                    self.run["id"],
                    text_of(reply.content),
                ),
            )
            assert message is not None  # INSERT ... RETURNING always returns its row
            await self.buffer.flush()
            await self._append("done", {"message_id": str(message["id"])})

    async def finish(self, status: str, code: str | None = None) -> None:
        """End the run as `cancelled`, or as `failed` with a limit's error code (G10)."""
        async with self._transaction() as conn:
            changed = await fetch_one(
                conn,
                "UPDATE runs SET status = %s, error = %s, finished_at = now()"
                " WHERE id = %s AND status = 'running' RETURNING id",
                (status, code, self.run["id"]),
            )
            if changed is None:
                return
            await self.buffer.flush()
            if status == "cancelled":
                await self._append("cancelled", {})
            else:
                await self._append("error", {"code": code, "message": LIMIT_MESSAGES[code or ""]})

    async def discard(self) -> None:
        """On an unexpected error: store any buffered text, so no timer outlives the attempt."""
        try:
            await self.buffer.flush()
        except Exception:
            log.exception("could not store buffered text for run %s", self.run["id"])


def _rejected_calls(update: Any, ai: AIMessage) -> set[str]:
    """The IDs of the calls the user rejected, from the `approval` node's update. They never start:
    the `tools` node answers them with a `rejected` result."""
    approval = update.get("approval") if isinstance(update, dict) else None
    if not isinstance(approval, dict) or approval.get("message_id") != ai.id:
        return set()
    if approval.get("approve") is True:
        return set()
    return set(approval.get("tool_call_ids", []))


LIMIT_MESSAGES = {
    "llm_call_limit": "The run stopped after reaching its limit of LLM calls.",
    "time_limit": "The run stopped after reaching its time limit.",
}
