"""The agent's tools, and how the `tools` node runs one call of them exactly once.

Each tool has a pydantic argument model, which is also the JSON schema the model is offered, and
returns a JSON object. Every tool reads the workspace from the run's config, never from the
model's arguments. Text from documents and web pages is wrapped in `<document_text>` or
`<web_text>` tags, which the system prompt says are data.

A call is keyed by `(run_id, message_id, tool_call_id)` (G4). If `tool_calls` already holds a
result for the key, that result is returned and the tool does not run again.

Some calls need the user's approval first (`needs_approval`): every `write_file`, and a
`fetch_url` of a URL that no `web_search` in the same run returned. The `approval` node asks, and
the `tools` node returns `REJECTED` for such a call unless the user approved it.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Self
from urllib.parse import urlsplit
from uuid import UUID

from langchain_core.messages import AIMessage
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from app import graph_store, search, web
from app import write_file as files
from app.config import Settings
from app.db import Database, fetch_all, fetch_one

MAX_READ_PAGES = 10
WEB_RESULT_CHARS = 2000
WEB_PAGE_CHARS = 20000
SUMMARY_LIMIT = 200  # contracts.md § Run events: a tool_end summary is at most 200 chars
DETAIL_LIMIT = 500

NEEDS_APPROVAL = frozenset({"write_file"})  # always; fetch_url only for a URL no search returned
REJECTED = {"error": "rejected", "detail": "The user rejected this action."}


@dataclass(frozen=True)
class ToolContext:
    """What a tool may know about the call. All of it comes from the run, not from the model."""

    db: Database
    settings: Settings
    workspace_id: str
    thread_id: str
    run_id: str
    message_id: str
    tool_call_id: str


@dataclass(frozen=True)
class Call:
    """One tool call of an `AIMessage`. `args_error` is set when its arguments were not JSON."""

    id: str
    name: str
    args: dict[str, Any]
    args_error: str | None = None


def wrap(tag: str, text: str) -> str:
    """`<tag>text</tag>`, with any closing tag inside the text broken, so it cannot end early."""
    return f"<{tag}>{re.sub(f'</({tag})', r'</ \1', text, flags=re.IGNORECASE)}</{tag}>"


# --- arguments ------------------------------------------------------------------------------


class SearchDocumentsArgs(BaseModel):
    query: str = Field(min_length=1, max_length=1000, description="What to look for.")


class QueryGraphArgs(BaseModel):
    entity: str = Field(
        min_length=1,
        max_length=200,
        description="The name of a person, organization, project or other entity.",
    )


class ReadDocumentArgs(BaseModel):
    document_id: UUID = Field(description="The document's ID, from search_documents.")
    start_page: int = Field(ge=1, description="The first page to read.")
    end_page: int = Field(ge=1, description="The last page to read. At most 10 pages at once.")

    @model_validator(mode="after")
    def _page_range(self) -> Self:
        if self.end_page < self.start_page:
            raise ValueError("end_page must not be before start_page")
        if self.end_page - self.start_page + 1 > MAX_READ_PAGES:
            raise ValueError(f"at most {MAX_READ_PAGES} pages can be read at once")
        return self


class WebSearchArgs(BaseModel):
    query: str = Field(min_length=1, max_length=400, description="The web search query.")


class FetchUrlArgs(BaseModel):
    url: str = Field(
        max_length=2000, description="An http or https URL that web_search returned in this run."
    )

    @field_validator("url")
    @classmethod
    def _http_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("must be an http or https URL")
        return value  # unchanged: it is compared with search results as an exact string


class SaveArtifactArgs(BaseModel):
    title: str = Field(min_length=1, max_length=200, description="The artifact's title.")
    content: str = Field(max_length=200000, description="The artifact's text, in Markdown.")


class WriteFileArgs(BaseModel):
    path: str = Field(
        min_length=1,
        max_length=500,
        description="A relative path inside the output folder, such as notes/summary.md.",
    )
    content: str = Field(
        max_length=files.MAX_CONTENT_CHARS, description="The file's text. It is saved as UTF-8."
    )

    @field_validator("path")
    @classmethod
    def _relative_path(cls, value: str) -> str:
        return files.check_path(value)  # a refused path fails before anyone is asked to approve


# --- the tools ------------------------------------------------------------------------------


async def search_documents(ctx: ToolContext, args: SearchDocumentsArgs) -> dict[str, Any]:
    rows = await search.search(ctx.db, ctx.workspace_id, args.query)
    return {
        "results": [
            {
                "document_id": str(row["document_id"]),
                "filename": row["filename"],
                "page": row["page"],
                "text": wrap("document_text", row["text"]),
            }
            for row in rows
        ]
    }


async def query_graph(ctx: ToolContext, args: QueryGraphArgs) -> dict[str, Any]:
    found = await graph_store.graph(ctx.db, ctx.workspace_id, args.entity)
    names = {entity["id"]: entity["name"] for entity in found["entities"]}
    return {
        "relations": [
            {
                "source": names.get(relation["source_id"], ""),
                "type": relation["type"],
                "target": names.get(relation["target_id"], ""),
                "filename": relation["filename"],
                "page": relation["page"],
                "text": wrap("document_text", relation["text"]),
            }
            for relation in found["relations"]
        ]
    }


async def read_document(ctx: ToolContext, args: ReadDocumentArgs) -> dict[str, Any]:
    async with ctx.db.connection() as conn:
        document = await fetch_one(
            conn,
            "SELECT filename FROM documents"
            " WHERE id = %s AND workspace_id = %s AND status = 'ready'",
            (args.document_id, ctx.workspace_id),
        )
        if document is None:
            return {"error": "not_found"}
        pages = await fetch_all(
            conn,
            "SELECT page, text FROM document_pages"
            " WHERE document_id = %s AND page BETWEEN %s AND %s ORDER BY page",
            (args.document_id, args.start_page, args.end_page),
        )
    return {
        "filename": document["filename"],
        "pages": [
            {"page": page["page"], "text": wrap("document_text", page["text"])} for page in pages
        ],
    }


async def web_search(ctx: ToolContext, args: WebSearchArgs) -> dict[str, Any]:
    try:
        results = await web.search(ctx.settings, args.query)
    except web.WebUnavailable as error:
        return {"error": "web_unavailable", "detail": str(error)}
    return {
        "results": [
            {
                "title": result["title"],
                "url": result["url"],
                "text": wrap("web_text", result["content"][:WEB_RESULT_CHARS]),
            }
            for result in results
        ]
    }


async def fetch_url(ctx: ToolContext, args: FetchUrlArgs) -> dict[str, Any]:
    # An unknown URL gets here only if the user approved it (see `needs_approval`).
    try:
        text = await web.extract(ctx.settings, args.url)
    except web.WebUnavailable as error:
        return {"error": "web_unavailable", "detail": str(error)}
    if text is None:
        return {"error": "fetch_failed"}
    return {"url": args.url, "text": wrap("web_text", text[:WEB_PAGE_CHARS])}


async def _is_known_url(db: Database, run_id: str, url: str) -> bool:
    """Did a `web_search` earlier in this run return exactly this URL?"""
    async with db.connection() as conn:
        row = await fetch_one(
            conn,
            "SELECT 1 AS known FROM tool_calls WHERE run_id = %s AND name = 'web_search'"
            " AND jsonb_path_exists(result, '$.results[*] ? (@.url == $url)',"
            " jsonb_build_object('url', %s::text)) LIMIT 1",
            (run_id, url),
        )
    return row is not None


async def save_artifact(ctx: ToolContext, args: SaveArtifactArgs) -> dict[str, Any]:
    source_key = f"{ctx.run_id}:{ctx.message_id}:{ctx.tool_call_id}"
    async with ctx.db.connection() as conn:
        row = await fetch_one(
            conn,
            "INSERT INTO artifacts (workspace_id, thread_id, run_id, source_key, title, content)"
            " VALUES (%s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (source_key) DO UPDATE"
            " SET title = EXCLUDED.title, content = EXCLUDED.content RETURNING id",
            (ctx.workspace_id, ctx.thread_id, ctx.run_id, source_key, args.title, args.content),
        )
    assert row is not None  # INSERT ... RETURNING always returns its row
    return {"artifact_id": str(row["id"])}


async def write_file(ctx: ToolContext, args: WriteFileArgs) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(
            files.write_file, ctx.settings.write_dir, args.path, args.content, ctx.tool_call_id
        )
    except files.PathRejected as error:
        return {"error": "invalid_path", "detail": str(error)}
    except OSError as error:
        return {"error": "write_failed", "detail": error.strerror or "The file was not written."}


@dataclass
class Tool:
    name: str
    description: str
    args: type[BaseModel]
    run: Callable[[ToolContext, Any], Awaitable[dict[str, Any]]]
    web: bool = False  # offered only when TAVILY_API_KEY is set

    def schema(self) -> dict[str, Any]:
        """The OpenAI function definition the model is offered."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.args.model_json_schema(),
            },
        }


ALL_TOOLS = [
    Tool(
        "search_documents",
        "Search this workspace's documents by meaning and by keyword. Returns the 5 best"
        " passages, each with its document ID, filename and page.",
        SearchDocumentsArgs,
        search_documents,
    ),
    Tool(
        "query_graph",
        "Find relations within 2 hops of an entity in this workspace's knowledge graph, each"
        " with the passage it came from.",
        QueryGraphArgs,
        query_graph,
    ),
    Tool(
        "read_document",
        "Read pages of one document in this workspace, at most 10 pages at a time.",
        ReadDocumentArgs,
        read_document,
    ),
    Tool(
        "web_search",
        "Search the web for current or outside information. Returns up to 5 results, each with"
        " a title, URL and short extract.",
        WebSearchArgs,
        web_search,
        web=True,
    ),
    Tool(
        "fetch_url",
        "Read the main text of a web page that web_search returned in this run.",
        FetchUrlArgs,
        fetch_url,
        web=True,
    ),
    Tool(
        "save_artifact",
        "Save a draft, such as a summary, plan or letter, inside TaskMaster for the user.",
        SaveArtifactArgs,
        save_artifact,
    ),
    Tool(
        "write_file",
        "Write a text file in the user's output folder, replacing any file at that path. The"
        " user must approve each call. Use it only when the user asks for a file.",
        WriteFileArgs,
        write_file,
    ),
]
TOOLS_BY_NAME = {tool.name: tool for tool in ALL_TOOLS}


def tools_for(settings: Settings) -> list[Tool]:
    """The tools the model is offered. Without TAVILY_API_KEY, the web tools are left out."""
    return [tool for tool in ALL_TOOLS if not tool.web or settings.tavily_api_key]


# --- running a call -------------------------------------------------------------------------


def calls_of(message: AIMessage) -> list[Call]:
    """Every call of the message that has an ID, including calls whose arguments were not JSON."""
    calls = [
        Call(call["id"], call["name"], call["args"]) for call in message.tool_calls if call["id"]
    ]
    calls.extend(
        Call(call["id"], call["name"] or "", {}, "The arguments are not valid JSON.")
        for call in message.invalid_tool_calls
        if call["id"]
    )
    return calls


async def needs_approval(db: Database, offered: list[Tool], call: Call, run_id: str) -> bool:
    """Does this call need the user's approval before it runs?

    Only a call that would run can need it: its tool is offered and its arguments are valid. Any
    other call gets an error result without running, so there is nothing to approve. This only
    reads, so it gives the same answer when the `approval` node reruns after the interrupt.
    """
    if call.args_error is not None or call.name not in NEEDS_APPROVAL | {"fetch_url"}:
        return False
    tool = next((tool for tool in offered if tool.name == call.name), None)
    if tool is None:
        return False
    try:
        args = tool.args.model_validate(call.args)
    except ValidationError:
        return False
    if isinstance(args, FetchUrlArgs):
        return not await _is_known_url(db, run_id, args.url)
    return True


def _validation_detail(error: ValidationError) -> str:
    parts = [
        f"{'.'.join(str(part) for part in item['loc']) or 'arguments'}: {item['msg']}"
        for item in error.errors()
    ]
    return "; ".join(parts)[:DETAIL_LIMIT]


async def _run(ctx: ToolContext, call: Call, offered: list[Tool]) -> dict[str, Any]:
    if call.args_error is not None:
        return {"error": "invalid_arguments", "detail": call.args_error}
    tool = next((tool for tool in offered if tool.name == call.name), None)
    if tool is None:
        return {"error": "unknown_tool", "detail": f"There is no tool named {call.name!r}."}
    try:
        args = tool.args.model_validate(call.args)
    except ValidationError as error:
        return {"error": "invalid_arguments", "detail": _validation_detail(error)}
    return await tool.run(ctx, args)


_SAVED_RESULT = (
    "SELECT result FROM tool_calls WHERE run_id = %s AND message_id = %s AND tool_call_id = %s"
)


async def call_tool(ctx: ToolContext, call: Call, offered: list[Tool]) -> dict[str, Any]:
    """The call's result: the saved one if it ran before, else a new one, saved.

    The result returned is always the stored `jsonb` value, so a first run and a replay give the
    same JSON (Postgres orders an object's keys its own way).
    """
    key = (ctx.run_id, ctx.message_id, ctx.tool_call_id)
    async with ctx.db.connection() as conn:
        saved = await fetch_one(conn, _SAVED_RESULT, key)
    if saved is not None:
        return saved["result"]
    result = await _run(ctx, call, offered)
    async with ctx.db.connection() as conn:
        stored = await fetch_one(
            conn,
            "INSERT INTO tool_calls"
            " (workspace_id, run_id, message_id, tool_call_id, name, args, result)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING result",
            (ctx.workspace_id, *key, call.name, Jsonb(call.args), Jsonb(result)),
        )
        if stored is None:  # saved by someone else in the meantime: theirs wins
            stored = await fetch_one(conn, _SAVED_RESULT, key)
    assert stored is not None
    return stored["result"]


def _count(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def summarize(name: str, args: dict[str, Any], result: dict[str, Any]) -> str:
    """The `tool_end` summary: the tool's name and what it found, at most 200 characters."""
    if "error" in result:
        text = f"{name}: {result['error']}"
    elif name in ("search_documents", "web_search"):
        text = f"{name}: {_count(len(result.get('results', [])), 'result')}"
    elif name == "query_graph":
        text = f"{name}: {_count(len(result.get('relations', [])), 'relation')}"
    elif name == "read_document":
        text = f"{name}: {_count(len(result.get('pages', [])), 'page')}"
    elif name == "fetch_url":
        text = f"{name}: {urlsplit(str(result.get('url', ''))).hostname or ''}"
    elif name == "save_artifact":
        text = f'{name}: saved "{args.get("title", "")}"'
    elif name == "write_file":
        text = f"{name}: wrote {result.get('path', '')}"
    else:
        text = name
    return text[:SUMMARY_LIMIT]
