"""The agent service. The lifespan opens the database and starts the job worker lanes."""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import ingest  # noqa: F401  (importing it registers the `ingest` job handler)
from app.config import PORT, get_settings
from app.db import Database
from app.security import SecurityMiddleware
from app.worker import Worker


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    db = Database(settings.database_url)
    await db.open()
    worker = Worker(db, settings)
    await worker.start()
    app.state.db = db
    try:
        yield
    finally:
        await worker.stop()
        await db.close()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="TaskMaster agent", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    app.add_middleware(SecurityMiddleware, port=PORT, token=settings.internal_token)
    return app


app = create_app()
