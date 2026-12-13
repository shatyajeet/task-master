"""The agent graph: `agent` calls the LLM, `approval` may pause for the user, `tools` runs tools.

```
start -> agent --no tool calls--> end
           |
           +--tool calls--> approval -> tools -> agent
```

The graph is checkpointed to Postgres (schema `langgraph`) by `AsyncPostgresSaver`, keyed by the
thread's ID, so a thread's history lives in its checkpoint. `tools` runs each call once (see
`app.tools`); `approval` passes through for now: step S18 fills it in.
"""

import json
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage, trim_messages
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

from app import tools
from app.config import Settings
from app.db import Database, fetch_one
from app.llm import chat_model

SYSTEM_PROMPT = (Path(__file__).parent / "prompts" / "system.md").read_text("utf-8")
HISTORY_MESSAGES = 30  # the LLM sees at most this many of the thread's latest messages
SAVER_POOL_SIZE = 4


class RunCancelled(Exception):
    """The user asked to cancel the run, and the agent noticed before its next LLM call."""


class LimitReached(Exception):
    """The run hit a limit (G10). `code` is `llm_call_limit` or `time_limit`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def run_config(settings: Settings, thread_id, workspace_id, run_id) -> RunnableConfig:
    # Every LLM call takes at most 3 graph steps (agent, approval, tools), so the LLM call limit,
    # not LangGraph's recursion limit (25 steps by default), is what stops a long tool loop.
    return {
        "configurable": {
            "thread_id": str(thread_id),
            "workspace_id": str(workspace_id),
            "run_id": str(run_id),
        },
        "recursion_limit": 3 * settings.run_llm_call_limit + 10,
    }


def last_ai_message(messages: list[Any]) -> AIMessage | None:
    for message in reversed(messages):
        if isinstance(message, AIMessage):
            return message
    return None


class AgentGraph:
    """The compiled graph and its checkpointer. Open it once, in the lifespan hook."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        pool: AsyncConnectionPool[AsyncConnection[DictRow]],
    ) -> None:
        self.db = db
        self.settings = settings
        self._pool = pool
        self.saver = AsyncPostgresSaver(pool)
        self.graph: CompiledStateGraph = self._build().compile(checkpointer=self.saver)

    @classmethod
    async def open(cls, db: Database, settings: Settings) -> AgentGraph:
        """Connect the checkpointer to DATABASE_URL, in schema `langgraph`, and run its setup."""
        pool: AsyncConnectionPool[AsyncConnection[DictRow]] = AsyncConnectionPool(
            settings.database_url,
            min_size=1,
            max_size=SAVER_POOL_SIZE,
            open=False,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
                "options": "-c search_path=langgraph",
            },
        )
        await pool.open(wait=True)
        try:
            agent = cls(db, settings, pool)
            await agent.saver.setup()
        except BaseException:
            await pool.close()
            raise
        return agent

    async def close(self) -> None:
        await self._pool.close()

    def _build(self) -> StateGraph:
        builder = StateGraph(MessagesState)
        builder.add_node("agent", self._agent)
        builder.add_node("approval", self._approval)
        builder.add_node("tools", self._tools)
        builder.add_edge(START, "agent")
        builder.add_conditional_edges("agent", self._route, ["approval", END])
        builder.add_edge("approval", "tools")
        builder.add_edge("tools", "agent")
        return builder

    async def _agent(self, state: MessagesState, config: RunnableConfig) -> dict[str, Any]:
        await self._count_llm_call(config.get("configurable", {})["run_id"])  # set by run_config
        history = trim_messages(
            state["messages"],
            max_tokens=HISTORY_MESSAGES,
            token_counter=len,
            strategy="last",
            start_on="human",
            include_system=False,
        )
        offered = [tool.schema() for tool in tools.tools_for(self.settings)]
        model = chat_model(self.settings).bind_tools(offered)
        reply = await model.ainvoke([SystemMessage(SYSTEM_PROMPT), *history])
        return {"messages": [reply]}

    async def _count_llm_call(self, run_id: str) -> None:
        """Before every LLM call: stop if cancelled or at the limit, else count the call."""
        async with self.db.connection() as conn:
            run = await fetch_one(
                conn,
                "SELECT cancel_requested_at, llm_calls FROM runs WHERE id = %s FOR UPDATE",
                (run_id,),
            )
            if run is None or run["cancel_requested_at"] is not None:
                raise RunCancelled()
            if run["llm_calls"] >= self.settings.run_llm_call_limit:
                raise LimitReached("llm_call_limit")
            await conn.execute("UPDATE runs SET llm_calls = llm_calls + 1 WHERE id = %s", (run_id,))

    async def _check_cancelled(self, run_id: str) -> None:
        """Before every tool call: stop if the user asked to cancel the run."""
        async with self.db.connection() as conn:
            run = await fetch_one(
                conn, "SELECT cancel_requested_at FROM runs WHERE id = %s", (run_id,)
            )
        if run is None or run["cancel_requested_at"] is not None:
            raise RunCancelled()

    @staticmethod
    def _route(state: MessagesState) -> str:
        last = state["messages"][-1]
        if isinstance(last, AIMessage) and (last.tool_calls or last.invalid_tool_calls):
            return "approval"
        return END

    @staticmethod
    async def _approval(state: MessagesState) -> dict[str, Any]:
        return {}  # step S18: interrupt when a call needs approval

    async def _tools(self, state: MessagesState, config: RunnableConfig) -> dict[str, Any]:
        """Run each call of the last `AIMessage` in order, or return its saved result."""
        ai = last_ai_message(state["messages"])
        if ai is None:
            return {}
        if ai.id is None:
            raise RuntimeError("the AI message has no ID")  # add_messages gives every message one
        ids = config.get("configurable", {})  # set by run_config
        offered = tools.tools_for(self.settings)
        results: list[ToolMessage] = []
        for call in tools.calls_of(ai):
            await self._check_cancelled(ids["run_id"])
            context = tools.ToolContext(
                db=self.db,
                settings=self.settings,
                workspace_id=ids["workspace_id"],
                thread_id=ids["thread_id"],
                run_id=ids["run_id"],
                message_id=ai.id,
                tool_call_id=call.id,
            )
            result = await tools.call_tool(context, call, offered)
            results.append(
                ToolMessage(
                    json.dumps(result, ensure_ascii=False),
                    tool_call_id=call.id,
                    name=call.name,
                    status="error" if "error" in result else "success",
                    artifact={"summary": tools.summarize(call.name, call.args, result)},
                )
            )
        return {"messages": results}
