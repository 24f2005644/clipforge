"""Job endpoints: create from a URL or an upload, list, inspect, delete."""

from datetime import UTC, timedelta
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from sqlmodel import Session, delete, select

from api import storage
from api.db import get_session
from api.tables import (
    CleanupRequest,
    CleanupResult,
    Clip,
    ClipRead,
    ClipStatus,
    Job,
    JobCreate,
    JobRead,
    JobStatus,
    utcnow,
)
from api.worker import Enqueue, clips_for, get_enqueuer
from clipforge.config import get_settings

router = APIRouter(prefix="/jobs", tags=["jobs"])

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}

SessionDep = Annotated[Session, Depends(get_session)]
EnqueueDep = Annotated[Enqueue, Depends(get_enqueuer)]


FINISHED = (JobStatus.done, JobStatus.failed)


def _read(db: Session, job: Job, *, with_clips: bool = True, with_size: bool = False) -> JobRead:
    clips = [ClipRead.of(c) for c in clips_for(db, job.id)] if with_clips else []
    size = storage.job_size(job.id, job.source) if with_size else None
    return JobRead(**job.model_dump(), clips=clips, size_bytes=size)


def _rendering(db: Session, job_id: str) -> bool:
    return any(c.status in (ClipStatus.queued, ClipStatus.rendering) for c in clips_for(db, job_id))


def _delete(db: Session, job: Job) -> int:
    db.exec(delete(Clip).where(Clip.job_id == job.id))  # type: ignore[call-overload]
    db.delete(job)
    db.commit()
    return storage.remove_job_files(job.id, job.source)


def _create(
    db: Session, enqueue: Enqueue, source: str, n: int | None, max_len: float | None
) -> JobRead:
    s = get_settings()
    job = Job(source=source, n=n or s.num_clips, max_len=max_len or s.max_clip_len)
    db.add(job)
    db.commit()
    db.refresh(job)
    enqueue("api.worker.run_job", job.id)
    return _read(db, job)


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=JobRead)
def create_job(body: JobCreate, db: SessionDep, enqueue: EnqueueDep) -> JobRead:
    """Queue a pipeline run for a video URL. Poll `GET /jobs/{id}` for progress."""
    return _create(db, enqueue, body.source, body.n, body.max_len)


@router.post("/upload", status_code=status.HTTP_202_ACCEPTED, response_model=JobRead)
def upload_job(
    db: SessionDep,
    enqueue: EnqueueDep,
    file: Annotated[UploadFile, File(description="Video file (mp4, mov, mkv, webm, m4v, avi).")],
    n: Annotated[int | None, Form(ge=1, le=20)] = None,
    max_len: Annotated[float | None, Form(ge=20, le=180)] = None,
) -> JobRead:
    """Upload a video file and queue a pipeline run for it."""
    s = get_settings()
    ext = Path(file.filename or "").suffix.lower()
    if ext not in VIDEO_EXTENSIONS:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, f"unsupported file type {ext!r}"
        )
    uploads = s.data_dir / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    dst = uploads / f"{uuid4().hex}{ext}"  # never trust the client's file name
    limit = s.upload_max_mb * 1_000_000
    written = 0
    with dst.open("wb") as out:
        while chunk := file.file.read(1024 * 1024):
            written += len(chunk)
            if written > limit:
                out.close()
                dst.unlink(missing_ok=True)
                raise HTTPException(
                    status.HTTP_413_CONTENT_TOO_LARGE, f"file exceeds {s.upload_max_mb} MB"
                )
            out.write(chunk)
    if written == 0:
        dst.unlink(missing_ok=True)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "empty file")
    return _create(db, enqueue, str(dst), n, max_len)


@router.get("", response_model=list[JobRead])
def list_jobs(
    db: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[JobRead]:
    """Newest first, with disk usage. Clips are omitted here; fetch a job to get them."""
    jobs = db.exec(
        select(Job).order_by(Job.created_at.desc()).offset(offset).limit(limit)  # type: ignore[attr-defined]
    )
    return [_read(db, j, with_clips=False, with_size=True) for j in jobs]


@router.get("/{job_id}", response_model=JobRead)
def get_job(job_id: str, db: SessionDep) -> JobRead:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found")
    return _read(db, job)


@router.delete("/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_job(
    job_id: str,
    db: SessionDep,
    force: Annotated[bool, Query(description="Also delete a queued or running job.")] = False,
) -> None:
    """Delete a job, its clips and all of its files (including an uploaded video)."""
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found")
    if not force:
        if job.status not in FINISHED:
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"job is {job.status}; pass force=true to delete it"
            )
        if _rendering(db, job.id):
            raise HTTPException(
                status.HTTP_409_CONFLICT, "a clip is re-rendering; pass force=true to delete it"
            )
    _delete(db, job)


@router.post("/cleanup", response_model=CleanupResult)
def cleanup_jobs(body: CleanupRequest, db: SessionDep) -> CleanupResult:
    """Delete every finished or failed job older than `older_than_days` (running jobs are kept).

    Also removes leftovers of that age: job folders with no job here (CLI runs) and uploads
    no job uses.
    """
    cutoff = utcnow() - timedelta(days=body.older_than_days)
    old = [
        j
        for j in db.exec(select(Job).where(Job.status.in_(FINISHED)))  # type: ignore[attr-defined]
        if (j.created_at if j.created_at.tzinfo else j.created_at.replace(tzinfo=UTC)) <= cutoff
        and not _rendering(db, j.id)
    ]
    freed = sum(_delete(db, j) for j in old)

    remaining = list(db.exec(select(Job)))
    leftovers = storage.orphans(
        {j.id for j in remaining}, {j.source for j in remaining}, body.older_than_days * 86400
    )
    freed += sum(storage.remove_path(p) for p in leftovers)
    return CleanupResult(deleted_jobs=len(old), deleted_leftovers=len(leftovers), freed_bytes=freed)
