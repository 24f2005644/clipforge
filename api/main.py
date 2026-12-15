"""FastAPI app: `uv run uvicorn api.main:app --reload`, then open http://localhost:8000/docs."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from redis import Redis
from sqlalchemy import text
from sqlmodel import Session, select

from api import storage
from api.db import get_engine, init_db
from api.routes import clips, jobs
from api.tables import Job, StorageRead
from clipforge import __version__
from clipforge.config import get_settings


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    init_db()
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="ClipForge API",
        version=__version__,
        description="Long video in → vertical, captioned short clips out.",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=get_settings().cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(jobs.router)
    app.include_router(clips.router)

    @app.get("/health", tags=["meta"])
    def health() -> dict[str, str]:
        """Database and Redis connectivity."""
        result = {"db": "ok", "redis": "ok"}
        try:
            with Session(get_engine()) as db:
                db.exec(text("SELECT 1"))  # type: ignore[call-overload]
        except Exception as e:
            result["db"] = f"error: {e}"
        try:
            Redis.from_url(get_settings().redis_url, socket_timeout=2).ping()
        except Exception as e:
            result["redis"] = f"error: {e}"
        return result

    @app.get("/storage", tags=["meta"], response_model=StorageRead)
    def storage_usage() -> StorageRead:
        """Disk used by job folders and uploaded videos."""
        with Session(get_engine()) as db:
            jobs = list(db.exec(select(Job)))
        leftovers = storage.orphans({j.id for j in jobs}, {j.source for j in jobs})
        return StorageRead(
            job_count=len(jobs),
            leftover_bytes=sum(storage.dir_size(p) for p in leftovers),
            **storage.usage(),
        )

    return app


app = create_app()
