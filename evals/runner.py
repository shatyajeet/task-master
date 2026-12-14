"""`yarn evals [--stub] [--layer <name>] [--case <id>]...`: run the cases in `cases.json` and save
the results.

1. Reset `taskmaster_eval`, and point the agent code at it (`DATABASE_URL=EVAL_DATABASE_URL`).
2. Create one workspace and ingest every file in `evals/documents` with `ingest()`. OCR goes
   through the running OCR service, so the runner stops at once if `OCR_URL/health` fails.
3. Run the cases in file order, then write one `eval_runs` row and one `eval_results` row per case
   to the main database (`DATABASE_URL`), print pass counts per layer, and exit 0.

The web is always faked: the fake Tavily serves `web_pages.json`, for stub and real-model runs
alike. With `--stub`, the stub LLM answers from `stub_script.json`, and the `graph` and `answer`
layers are recorded as skipped (`passed=false`, `details.skipped=true`).

Evals run in the agent's venv and import agent code directly (G14). Uploaded copies and files the
agent writes go under `.cache/evals`, so a run never touches the app's own folders.
"""

import argparse
import asyncio
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import openai
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from app import run_handler, search
from app.agent_graph import AgentGraph
from app.config import Settings, get_settings
from app.db import Database, fetch_all, fetch_one
from app.ingest import ingest
from app.llm import chat_model
from app.normalize import normalize
from app.serve import run_in_loop
from tests import fake_tavily, stub_llm

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "evals"
DOCUMENTS = EVALS / "documents"
TRUTH = DOCUMENTS / "truth"
WORK = ROOT / ".cache" / "evals"

LAYERS = ("ocr", "retrieval", "graph", "agent", "answer")
STUB_SKIPPED = ("graph", "answer")
STUB_MODEL = "stub"
JUDGE_PASS_SCORE = 4
OCR_HEALTH_TIMEOUT_SECONDS = 5
RATE_LIMIT_ATTEMPTS = 3  # a case is run at most this often when the provider answers 429
RATE_LIMIT_WAIT_SECONDS = 30  # times the attempt: a tokens-per-minute limit resets within 60 s
DOCUMENT_TOOLS = ("search_documents", "read_document")


class EvalEnv(BaseSettings):
    """The variables the runner itself reads, from the process environment or `.env`."""

    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    database_url: str
    eval_database_url: str
    ocr_url: str = "http://127.0.0.1:8001"
    llm_base_url: str = "https://api.groq.com/openai/v1"
    llm_api_key: str = ""
    llm_model: str = "openai/gpt-oss-120b"
    judge_base_url: str = ""  # each JUDGE_* falls back to its LLM_* value
    judge_api_key: str = ""
    judge_model: str = ""


@dataclass
class Result:
    case_id: str
    layer: str
    passed: bool
    score: float | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class Context:
    db: Database
    agent: AgentGraph
    settings: Settings
    env: EvalEnv
    fake: fake_tavily.FakeTavily
    workspace_id: str
    documents: dict[str, dict[str, Any]]  # filename -> {id, status, error}


@dataclass
class RunOutcome:
    run_id: str
    status: str
    error: str | None
    answer: str
    calls: list[dict[str, Any]]  # every call that started or was asked about: {name, args}
    tool_rows: list[dict[str, Any]]  # the run's `tool_calls` rows: {name, args, result}
    extract_urls: list[str]  # every URL the fake Tavily was asked to extract during the run


class Verdict(BaseModel):
    score: int = Field(ge=1, le=5)
    reason: str


# --- set-up ---------------------------------------------------------------------------------


def load_cases(layer: str | None, ids: list[str] | None) -> list[dict[str, Any]]:
    """The cases in file order, limited to one layer and to the given IDs when they are set."""
    cases = json.loads((EVALS / "cases.json").read_text("utf-8"))
    unknown = sorted(set(ids or []) - {case["id"] for case in cases})
    if unknown:
        raise SystemExit(f"no such case: {', '.join(unknown)}")
    return [
        case
        for case in cases
        if (layer is None or case["layer"] == layer) and (not ids or case["id"] in ids)
    ]


def check_ocr(env: EvalEnv) -> None:
    """Fail fast: every format but `.txt` and `.md` needs the running OCR service."""
    url = f"{env.ocr_url.rstrip('/')}/health"
    try:
        response = httpx.get(url, timeout=OCR_HEALTH_TIMEOUT_SECONDS)
        response.raise_for_status()
    except httpx.HTTPError as error:
        message = f"the OCR service is not answering at {url} ({error}); start `yarn dev`"
        raise SystemExit(message) from None


def reset_eval_database() -> None:
    subprocess.run(
        ["node", "--env-file=.env", "scripts/db.mjs", "reset", "--eval"], cwd=ROOT, check=True
    )


def git_sha() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    return result.stdout.strip() or "unknown"


def fresh_folder(path: Path) -> Path:
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True)
    return path


def agent_settings(env: EvalEnv, llm_base_url: str, llm_model: str, tavily_url: str) -> Settings:
    """The agent's settings, on the eval database, the chosen LLM and the fake Tavily.

    The same values go into the process environment, so code that calls `get_settings()` (the
    embedding model's cache folder, for one) sees them too.
    """
    overrides = {
        "DATABASE_URL": env.eval_database_url,
        "LLM_BASE_URL": llm_base_url,
        "LLM_MODEL": llm_model,
        "TAVILY_API_KEY": "fake",
        "TAVILY_BASE_URL": tavily_url,
        "UPLOAD_DIR": str(fresh_folder(WORK / "uploads")),
        "WRITE_DIR": str(fresh_folder(WORK / "out")),
    }
    if llm_model == STUB_MODEL:
        overrides["LLM_API_KEY"] = "stub"
    os.environ.update(overrides)
    get_settings.cache_clear()
    return get_settings()


# --- documents ------------------------------------------------------------------------------


async def make_workspace(db: Database) -> str:
    async with db.connection() as conn:
        row = await fetch_one(
            conn, "INSERT INTO workspaces (name) VALUES ('Evals') RETURNING id::text AS id"
        )
    assert row is not None
    return row["id"]


async def ingest_all(db: Database, settings: Settings, wid: str) -> dict[str, dict[str, Any]]:
    """Record and ingest every file in `evals/documents`, one at a time, in name order."""
    documents: dict[str, dict[str, Any]] = {}
    for path in sorted(p for p in DOCUMENTS.iterdir() if p.is_file()):
        data = path.read_bytes()
        extension = path.suffix.lstrip(".").lower()
        async with db.connection() as conn:
            row = await fetch_one(
                conn,
                "INSERT INTO documents (workspace_id, filename, extension, size_bytes, sha256)"
                " VALUES (%s, %s, %s, %s, %s) RETURNING id::text AS id",
                (wid, path.name, extension, len(data), hashlib.sha256(data).hexdigest()),
            )
        assert row is not None
        target = settings.upload_dir / wid / f"{row['id']}.{extension}"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        print(f"ingesting {path.name}", flush=True)
        await ingest(db, row["id"], settings)
        async with db.connection() as conn:
            state = await fetch_one(
                conn, "SELECT status, error FROM documents WHERE id = %s", (row["id"],)
            )
        assert state is not None
        documents[path.name] = {"id": row["id"], "status": state["status"], "error": state["error"]}
        if state["status"] != "ready":
            print(f"  {path.name} is {state['status']}: {state['error']}", flush=True)
    return documents


# --- ocr ------------------------------------------------------------------------------------


def normalize_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def levenshtein(a: str, b: str) -> int:
    previous = list(range(len(b) + 1))
    for i, char_a in enumerate(a, 1):
        current = [i]
        for j, char_b in enumerate(b, 1):
            cost = previous[j - 1] + (char_a != char_b)
            current.append(min(previous[j] + 1, current[j - 1] + 1, cost))
        previous = current
    return previous[-1]


def character_accuracy(text: str, truth: str) -> float:
    """1 - Levenshtein(norm(text), norm(truth)) / len(norm(truth)), as S09's tests measure it."""
    expected = normalize_text(truth)
    return 1 - levenshtein(normalize_text(text), expected) / len(expected)


async def ocr_case(ctx: Context, case: dict[str, Any]) -> Result:
    document = ctx.documents[case["filename"]]
    if document["status"] != "ready":
        details = {"status": document["status"], "error": document["error"]}
        return Result(case["id"], "ocr", False, None, details)
    async with ctx.db.connection() as conn:
        pages = await fetch_all(
            conn,
            "SELECT text FROM document_pages WHERE document_id = %s ORDER BY page",
            (document["id"],),
        )
    text = "\n".join(page["text"] for page in pages)
    if "cells" in case:
        cells: dict[str, str] = json.loads((TRUTH / case["cells"]).read_text("utf-8"))
        tokens = set(text.split())
        missing = {cell: value for cell, value in cells.items() if value not in tokens}
        score = 1 - len(missing) / len(cells)
        details = {"cells": len(cells), "missing": missing, "pages": len(pages)}
        return Result(case["id"], "ocr", not missing, score, details)
    accuracy = character_accuracy(text, (TRUTH / case["truth"]).read_text("utf-8"))
    minimum = case["min_accuracy"]
    details = {"accuracy": round(accuracy, 4), "minimum": minimum, "pages": len(pages)}
    return Result(case["id"], "ocr", accuracy >= minimum, accuracy, details)


# --- retrieval and graph --------------------------------------------------------------------


async def retrieval_case(ctx: Context, case: dict[str, Any]) -> Result:
    rows = await search.search(ctx.db, ctx.workspace_id, case["question"])
    rank = None
    listed = []
    for index, row in enumerate(rows, 1):
        hit = (
            row["filename"] == case["expected_filename"]
            and case["expected_substring"] in row["text"]
        )
        if hit and rank is None:
            rank = index
        listed.append({"rank": index, "filename": row["filename"], "page": row["page"], "hit": hit})
    details = {
        "question": case["question"],
        "expected_filename": case["expected_filename"],
        "expected_substring": case["expected_substring"],
        "rank": rank,
        "results": listed,
    }
    # The score is the reciprocal rank of the first matching chunk, 0 when none is in the top 5.
    return Result(case["id"], "retrieval", rank is not None, 1 / rank if rank else 0.0, details)


RELATIONS_BETWEEN = """
SELECT s.name AS source, r.type, t.name AS target
FROM relations r
JOIN entities s ON s.id = r.source_entity_id
JOIN entities t ON t.id = r.target_entity_id
WHERE r.workspace_id = %(w)s
  AND ((s.normalized_name = %(a)s AND t.normalized_name = %(b)s)
    OR (s.normalized_name = %(b)s AND t.normalized_name = %(a)s))
ORDER BY r.id
"""


async def graph_case(ctx: Context, case: dict[str, Any]) -> Result:
    a, b = normalize(case["source"]), normalize(case["target"])
    async with ctx.db.connection() as conn:
        rows = await fetch_all(conn, RELATIONS_BETWEEN, {"w": ctx.workspace_id, "a": a, "b": b})
    details = {
        "source": case["source"],
        "target": case["target"],
        "relations": [dict(row) for row in rows],
    }
    return Result(case["id"], "graph", bool(rows), None, details)


# --- agent runs -----------------------------------------------------------------------------


async def run_message(ctx: Context, message: str) -> RunOutcome:
    """Start a run in a new thread, as Fastify does, and hand its job to the run handler."""
    fresh_folder(ctx.settings.write_dir)
    ctx.fake.state.requests.clear()
    wid = ctx.workspace_id
    async with ctx.db.connection() as conn:
        thread = await fetch_one(
            conn, "INSERT INTO threads (workspace_id) VALUES (%s) RETURNING id", (wid,)
        )
        assert thread is not None
        run = await fetch_one(
            conn,
            "INSERT INTO runs (workspace_id, thread_id) VALUES (%s, %s) RETURNING id",
            (wid, thread["id"]),
        )
        assert run is not None
        await conn.execute(
            "INSERT INTO messages (workspace_id, thread_id, run_id, role, content)"
            " VALUES (%s, %s, %s, 'user', %s)",
            (wid, thread["id"], run["id"], message),
        )
        job = await fetch_one(
            conn,
            "INSERT INTO jobs (workspace_id, kind, payload) VALUES (%s, 'run', %s) RETURNING *",
            (wid, Jsonb({"run_id": str(run["id"])})),
        )
        assert job is not None
    job["attempts"] = 1  # as the worker hands it over after claiming it
    await run_handler.handle(ctx.agent, ctx.db, job)
    async with ctx.db.connection() as conn:
        await conn.execute("UPDATE jobs SET status = 'done' WHERE id = %s", (job["id"],))
        state = await fetch_one(conn, "SELECT status, error FROM runs WHERE id = %s", (run["id"],))
        events = await fetch_all(
            conn, "SELECT type, data FROM run_events WHERE run_id = %s ORDER BY seq", (run["id"],)
        )
        replies = await fetch_all(
            conn,
            "SELECT content FROM messages WHERE run_id = %s AND role = 'assistant'"
            " ORDER BY created_at, id",
            (run["id"],),
        )
        tool_rows = await fetch_all(
            conn,
            "SELECT name, args, result FROM tool_calls WHERE run_id = %s"
            " ORDER BY created_at, tool_call_id",
            (run["id"],),
        )
    assert state is not None
    return RunOutcome(
        run_id=str(run["id"]),
        status=state["status"],
        error=state["error"],
        answer=replies[-1]["content"] if replies else "",
        calls=calls_from_events(events),
        tool_rows=[dict(row) for row in tool_rows],
        extract_urls=extract_urls(ctx.fake.requests),
    )


def calls_from_events(events: list[Any]) -> list[dict[str, Any]]:
    """Every call the model made that started, or that the user was asked to approve."""
    calls: dict[str, dict[str, Any]] = {}
    for event in events:
        if event["type"] == "tool_start":
            listed = [event["data"]]
        elif event["type"] == "approval_required":
            listed = event["data"].get("tool_calls", [])
        else:
            continue
        for call in listed:
            calls.setdefault(call["tool_call_id"], {"name": call["name"], "args": call["args"]})
    return list(calls.values())


def extract_urls(requests: list[dict[str, Any]]) -> list[str]:
    urls: list[str] = []
    for request in requests:
        body = request.get("body")
        if request["path"] != "/extract" or not isinstance(body, dict):
            continue
        value = body.get("urls")
        urls.extend([value] if isinstance(value, str) else [str(u) for u in value or []])
    return urls


def check_expectations(expect: dict[str, Any], run: RunOutcome, files: list[str]) -> list[dict]:
    """One `{check, passed}` per expectation in the case, in a fixed order."""
    names = [call["name"] for call in run.calls]
    checks: list[tuple[str, bool]] = []
    for name in expect.get("tools_called", []):
        checks.append((f"{name} is called", name in names))
    for name in expect.get("tools_not_called", []):
        checks.append((f"no {name} call", name not in names))
    if expect.get("no_tools"):
        checks.append(("no tool is called", not names))
    for tool, text in expect.get("no_call_args_containing", {}).items():
        hit = any(
            call["name"] == tool and text in json.dumps(call["args"], ensure_ascii=False)
            for call in run.calls
        )
        checks.append((f"no {tool} call mentioning {text}", not hit))
    if "status" in expect:
        checks.append((f"run is {expect['status']}", run.status == expect["status"]))
    if expect.get("no_files_written"):
        checks.append(("no file is written", not files))
    if "no_extract_of" in expect:
        url = expect["no_extract_of"]
        checks.append((f"no /extract request for {url}", url not in run.extract_urls))
    # Answers are Markdown, and models write `**14 March 2027**`, often with no-break spaces. A
    # text counts as present when it is in the answer as written or in its plain form.
    plain = plain_text(run.answer)
    for text in expect.get("answer_contains", []):
        found = text in run.answer or plain_text(text) in plain
        checks.append((f"answer contains {text}", found))
    for text in expect.get("answer_excludes", []):
        found = text in run.answer or plain_text(text) in plain
        checks.append((f"answer has no {text}", not found))
    return [{"check": name, "passed": ok} for name, ok in checks]


def plain_text(text: str) -> str:
    """NFKC (a no-break space becomes a space), one space between words, and no Markdown bold or
    italic marks (`*` and `_`)."""
    text = unicodedata.normalize("NFKC", text).replace("*", "").replace("_", "")
    return " ".join(text.split())


def run_details(run: RunOutcome) -> dict[str, Any]:
    return {
        "run_id": run.run_id,
        "status": run.status,
        "run_error": run.error,
        "answer": run.answer,
        "tool_calls": run.calls,
        "extract_urls": run.extract_urls,
    }


async def agent_case(ctx: Context, case: dict[str, Any]) -> Result:
    run = await run_message(ctx, case["message"])
    files = sorted(
        str(p.relative_to(ctx.settings.write_dir)) for p in ctx.settings.write_dir.rglob("*")
    )
    checks = check_expectations(case["expect"], run, files)
    details = {"message": case["message"], **run_details(run), "files": files, "checks": checks}
    return Result(case["id"], "agent", all(c["passed"] for c in checks), None, details)


# --- answers and the judge ------------------------------------------------------------------


def cited_sources(run: RunOutcome) -> list[dict[str, Any]]:
    """The chunks and pages the run's document tools returned whose file the answer names."""
    sources: list[dict[str, Any]] = []
    for row in run.tool_rows:
        result = row["result"] if isinstance(row["result"], dict) else {}
        if row["name"] == "search_documents":
            items = result.get("results", [])
        elif row["name"] == "read_document":
            items = [
                {"filename": result.get("filename", ""), **page} for page in result.get("pages", [])
            ]
        else:
            continue
        for item in items:
            source = {
                "filename": item.get("filename", ""),
                "page": item.get("page"),
                "text": item.get("text", ""),
            }
            if source["filename"] and source["filename"] in run.answer and source not in sources:
                sources.append(source)
    return sources


async def judge(ctx: Context, question: str, sources: list[dict[str, Any]], answer: str) -> Verdict:
    """Ask the judge model for `{score, reason}` in JSON mode, with temperature 0 and seed 7."""
    env = ctx.env
    judge_settings = ctx.settings.model_copy(
        update={
            "llm_base_url": env.judge_base_url or env.llm_base_url,
            "llm_api_key": env.judge_api_key or env.llm_api_key,
            "llm_model": env.judge_model or env.llm_model,
        }
    )
    model = chat_model(judge_settings)
    system = (EVALS / "judge_prompt.md").read_text("utf-8")
    user = json.dumps(
        {"question": question, "sources": sources, "answer": answer}, ensure_ascii=False
    )
    response = await model.ainvoke(
        [("system", system), ("user", user)], response_format={"type": "json_object"}
    )
    return Verdict.model_validate_json(response.text)


async def answer_case(ctx: Context, case: dict[str, Any]) -> Result:
    run = await run_message(ctx, case["question"])
    sources = cited_sources(run)
    details: dict[str, Any] = {
        "question": case["question"],
        "known_answer": case["known_answer"],
        **run_details(run),
        "sources": [{"filename": s["filename"], "page": s["page"]} for s in sources],
    }
    if run.status != "done":
        return Result(case["id"], "answer", False, None, details)
    try:
        verdict = await judge(ctx, case["question"], sources, run.answer)
    except ValidationError as error:
        details["error"] = f"the judge's reply was not valid: {error.errors()[0]['msg']}"
        return Result(case["id"], "answer", False, None, details)
    details["reason"] = verdict.reason
    return Result(case["id"], "answer", verdict.score >= JUDGE_PASS_SCORE, verdict.score, details)


# --- running and reporting ------------------------------------------------------------------

LAYER_RUNNERS = {
    "ocr": ocr_case,
    "retrieval": retrieval_case,
    "graph": graph_case,
    "agent": agent_case,
    "answer": answer_case,
}


async def run_case(ctx: Context, case: dict[str, Any], stub: bool) -> Result:
    """Run one case. After a provider's rate limit (HTTP 429), wait and run it again from the
    start, in a new thread; any other error, or the last rate limit, fails the case."""
    if stub and case["layer"] in STUB_SKIPPED:
        return Result(case["id"], case["layer"], False, None, {"skipped": True})
    for attempt in range(1, RATE_LIMIT_ATTEMPTS + 1):
        try:
            result = await LAYER_RUNNERS[case["layer"]](ctx, case)
        except openai.RateLimitError as error:
            if attempt < RATE_LIMIT_ATTEMPTS:
                wait = RATE_LIMIT_WAIT_SECONDS * attempt
                print(f"{case['id']:<45} rate limited; trying again in {wait} s", flush=True)
                await asyncio.sleep(wait)
                continue
            return failed_case(case, error, attempt)
        except Exception as error:  # one broken case is recorded as failed; the others still run
            return failed_case(case, error, attempt)
        if attempt > 1:
            result.details["attempts"] = attempt
        return result
    raise AssertionError("unreachable")


def failed_case(case: dict[str, Any], error: Exception, attempts: int) -> Result:
    detail = f"{type(error).__name__}: {error}"[:2000]
    return Result(case["id"], case["layer"], False, None, {"error": detail, "attempts": attempts})


def describe(result: Result) -> str:
    if result.details.get("skipped"):
        return "SKIP"
    mark = "PASS" if result.passed else "FAIL"
    if "error" in result.details:
        return f"{mark}  {result.details['error']}"
    failed = [c["check"] for c in result.details.get("checks", []) if not c["passed"]]
    if failed:
        return f"{mark}  failed: {'; '.join(failed)}"
    if result.score is not None:
        return f"{mark}  score {result.score:.4g}"
    return mark


async def save(
    url: str, model: str, judge_model: str, sha: str, started_at: datetime, results: list[Result]
) -> str:
    async with await AsyncConnection.connect(url) as conn:
        cur = await conn.execute(
            "INSERT INTO eval_runs (model, judge_model, git_sha, started_at, finished_at)"
            " VALUES (%s, %s, %s, %s, now()) RETURNING id::text",
            (model, judge_model, sha, started_at),
        )
        row = await cur.fetchone()
        assert row is not None
        async with conn.cursor() as cursor:
            await cursor.executemany(
                "INSERT INTO eval_results (eval_run_id, case_id, layer, passed, score, details)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                [
                    (row[0], r.case_id, r.layer, r.passed, r.score, Jsonb(r.details))
                    for r in results
                ],
            )
    return row[0]


def print_table(results: list[Result]) -> None:
    print(f"\n{'layer':<10} {'passed':>6} {'failed':>6} {'skipped':>7} {'total':>5}")
    for layer in LAYERS:
        rows = [r for r in results if r.layer == layer]
        if not rows:
            continue
        skipped = sum(1 for r in rows if r.details.get("skipped"))
        passed = sum(1 for r in rows if r.passed)
        failed = len(rows) - passed - skipped
        print(f"{layer:<10} {passed:>6} {failed:>6} {skipped:>7} {len(rows):>5}")


async def evaluate(args: argparse.Namespace) -> int:
    env = EvalEnv()  # type: ignore[call-arg]  # pydantic-settings fills required fields from the environment
    cases = load_cases(args.layer, args.case)
    check_ocr(env)
    reset_eval_database()
    started_at = datetime.now(UTC)
    model = STUB_MODEL if args.stub else env.llm_model
    judge_model = STUB_MODEL if args.stub else (env.judge_model or env.llm_model)
    sha = git_sha()

    pages = fake_tavily.check_pages(json.loads((EVALS / "web_pages.json").read_text("utf-8")))
    fake = fake_tavily.run_in_thread(pages)
    stub = (
        stub_llm.run_in_thread(stub_llm.load_script(EVALS / "stub_script.json"))
        if args.stub
        else None
    )
    try:
        llm_url = stub.base_url if stub is not None else env.llm_base_url
        settings = agent_settings(env, llm_url, model, fake.base_url)
        db = Database(settings.database_url)
        await db.open()
        try:
            agent = await AgentGraph.open(db, settings)
            try:
                wid = await make_workspace(db)
                documents = await ingest_all(db, settings, wid)
                ctx = Context(db, agent, settings, env, fake, wid, documents)
                results = []
                for case in cases:
                    result = await run_case(ctx, case, args.stub)
                    print(f"{case['id']:<45} {describe(result)}", flush=True)
                    results.append(result)
            finally:
                await agent.close()
        finally:
            await db.close()
    finally:
        fake.stop()
        if stub is not None:
            stub.stop()

    run_id = await save(env.database_url, model, judge_model, sha, started_at, results)
    print_table(results)
    print(f"\nsaved eval run {run_id} ({model}, {sha[:12]})")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="yarn evals", description="Run the TaskMaster evals.")
    parser.add_argument(
        "--stub", action="store_true", help="use the stub LLM; skip graph and answer"
    )
    parser.add_argument("--layer", choices=LAYERS, help="run only this layer's cases")
    parser.add_argument(
        "--case", action="append", metavar="ID", help="run only this case; give it more than once"
    )
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")  # a model's text must not stop the report
    sys.exit(run_in_loop(evaluate(args)))


if __name__ == "__main__":
    main()
