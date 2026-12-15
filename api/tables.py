"""Database tables and API schemas for jobs and clips."""

from datetime import UTC, datetime
from enum import StrEnum
from uuid import uuid4

from pydantic import model_validator
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(UTC)


class JobStatus(StrEnum):
    queued = "queued"
    running = "running"
    done = "done"
    failed = "failed"


class ClipStatus(StrEnum):
    ready = "ready"
    queued = "queued"
    rendering = "rendering"
    failed = "failed"


# --- Tables ------------------------------------------------------------------------------


class Job(SQLModel, table=True):
    id: str = Field(default_factory=lambda: uuid4().hex[:12], primary_key=True)
    source: str
    n: int
    max_len: float
    status: JobStatus = JobStatus.queued
    stage: str | None = None
    progress: float = 0.0
    error: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Clip(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    job_id: str = Field(foreign_key="job.id", index=True)
    index: int
    start: float  # seconds in the source video
    end: float
    title: str
    hook: str
    reason: str
    score: float
    path: str | None = None  # final mp4 on disk
    status: ClipStatus = ClipStatus.ready
    error: str | None = None
    updated_at: datetime = Field(default_factory=utcnow)


# --- Request / response schemas ---------------------------------------------------------


class JobCreate(SQLModel):
    source: str = Field(description="Video URL (http/https), e.g. a YouTube link.")
    n: int | None = Field(default=None, ge=1, le=20, description="Number of clips.")
    max_len: float | None = Field(default=None, ge=20, le=180, description="Max clip seconds.")

    @model_validator(mode="after")
    def _url_only(self) -> "JobCreate":
        # Server-side paths are not accepted here: local files go through /jobs/upload.
        if not self.source.startswith(("http://", "https://")):
            raise ValueError("source must be an http(s) URL; upload files via /jobs/upload")
        return self


class ClipRead(SQLModel):
    id: int
    job_id: str
    index: int
    start: float
    end: float
    duration: float
    title: str
    hook: str
    reason: str
    score: float
    status: ClipStatus
    error: str | None
    file_url: str | None
    updated_at: datetime

    @classmethod
    def of(cls, c: Clip) -> "ClipRead":
        ready = c.status == ClipStatus.ready and c.path is not None
        return cls(
            **c.model_dump(exclude={"path", "start", "end"}),
            start=round(c.start, 3),
            end=round(c.end, 3),
            duration=round(c.end - c.start, 2),
            file_url=f"/clips/{c.id}/file" if ready else None,
        )


class JobRead(SQLModel):
    id: str
    source: str
    n: int
    max_len: float
    status: JobStatus
    stage: str | None
    progress: float
    error: str | None
    created_at: datetime
    updated_at: datetime
    size_bytes: int | None = Field(default=None, description="Disk used by this job.")
    clips: list[ClipRead] = []


class ClipUpdate(SQLModel):
    start: float | None = Field(default=None, ge=0, description="New start (source seconds).")
    end: float | None = Field(default=None, gt=0, description="New end (source seconds).")


class CleanupRequest(SQLModel):
    older_than_days: float = Field(
        default=7, ge=0, description="Delete finished or failed jobs older than this."
    )


class CleanupResult(SQLModel):
    deleted_jobs: int
    deleted_leftovers: int = Field(description="Untracked job folders and unused uploads.")
    freed_bytes: int


class StorageRead(SQLModel):
    job_count: int
    jobs_bytes: int
    uploads_bytes: int
    total_bytes: int
    leftover_bytes: int = Field(description="Job folders with no job (CLI runs), unused uploads.")
