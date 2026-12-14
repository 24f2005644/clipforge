"""Job endpoints: create from a URL or an upload, list, inspect."""

from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from sqlmodel import Session, select

from api.db import get_session
from api.tables import ClipRead, Job, JobCreate, JobRead
from api.worker import Enqueue, clips_for, get_enqueuer
from clipforge.config import get_settings

router = APIRouter(prefix="/jobs", tags=["jobs"])

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}

SessionDep = Annotated[Session, Depends(get_session)]
EnqueueDep = Annotated[Enqueue, Depends(get_enqueuer)]


def _read(db: Session, job: Job, *, with_clips: bool = True) -> JobRead:
    clips = [ClipRead.of(c) for c in clips_for(db, job.id)] if with_clips else []
    return JobRead(**job.model_dump(), clips=clips)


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
    """Newest first. Clips are omitted here; fetch a job to get them."""
    jobs = db.exec(
        select(Job).order_by(Job.created_at.desc()).offset(offset).limit(limit)  # type: ignore[attr-defined]
    )
    return [_read(db, j, with_clips=False) for j in jobs]


@router.get("/{job_id}", response_model=JobRead)
def get_job(job_id: str, db: SessionDep) -> JobRead:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found")
    return _read(db, job)
