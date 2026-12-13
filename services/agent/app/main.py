"""The agent service. The lifespan opens the database and starts the job worker lanes."""

from contextlib import asynccontextmanager
from typing import Annotated, Any
from uuid import UUID

from fastapi import FastAPI, Request
from pydantic import BaseModel, StringConstraints

from app import (
    graph_store,
    ingest,  # noqa: F401  (importing it registers the `ingest` job handler)
    run_handler,
    search,
)
from app.agent_graph import AgentGraph
from app.config import PORT, get_settings
from app.db import Database
from app.security import SecurityMiddleware
from app.worker import Worker


class SearchRequest(BaseModel):
    workspace_id: UUID
    query: Annotated[str, StringConstraints(min_length=1, max_length=1000)]


class GraphRequest(BaseModel):
    workspace_id: UUID
    entity: Annotated[str, StringConstraints(min_length=1, max_length=200)]


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    db = Database(settings.database_url)
    await db.open()
    agent = await AgentGraph.open(db, settings)  # runs the checkpointer's setup()
    run_handler.register(agent)
    worker = Worker(db, settings)
    await worker.start()
    app.state.db = db
    try:
        yield
    finally:
        await worker.stop()
        await agent.close()
        await db.close()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="TaskMaster agent", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/search")
    async def search_route(body: SearchRequest, request: Request) -> dict[str, list[Any]]:
        results = await search.search(request.app.state.db, body.workspace_id, body.query)
        return {"results": results}

    @app.post("/graph")
    async def graph_route(body: GraphRequest, request: Request) -> dict[str, list[Any]]:
        return await graph_store.graph(request.app.state.db, body.workspace_id, body.entity)

    app.add_middleware(SecurityMiddleware, port=PORT, token=settings.internal_token)
    return app


app = create_app()
