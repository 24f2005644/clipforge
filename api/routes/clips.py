"""Clip endpoints: inspect, download, trim (re-renders that clip only), delete."""

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from sqlmodel import Session

from api import storage
from api.db import get_session
from api.tables import Clip, ClipRead, ClipStatus, ClipUpdate, utcnow
from api.worker import Enqueue, get_enqueuer
from clipforge.config import get_settings

router = APIRouter(prefix="/clips", tags=["clips"])

SessionDep = Annotated[Session, Depends(get_session)]
EnqueueDep = Annotated[Enqueue, Depends(get_enqueuer)]

MIN_TRIM_LEN = 3.0
MAX_TRIM_LEN = 180.0


def _get(db: Session, clip_id: int) -> Clip:
    clip = db.get(Clip, clip_id)
    if clip is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "clip not found")
    return clip


def _queue_render(db: Session, enqueue: Enqueue, clip: Clip, start: float, end: float) -> ClipRead:
    if clip.status in (ClipStatus.queued, ClipStatus.rendering):
        raise HTTPException(status.HTTP_409_CONFLICT, "clip is already being re-rendered")
    clip.status, clip.error, clip.updated_at = ClipStatus.queued, None, utcnow()
    db.add(clip)
    db.commit()
    db.refresh(clip)
    enqueue("api.worker.rerender_clip", clip.id, start, end)
    db.refresh(clip)
    return ClipRead.of(clip)


@router.get("/{clip_id}", response_model=ClipRead)
def get_clip(clip_id: int, db: SessionDep) -> ClipRead:
    return ClipRead.of(_get(db, clip_id))


@router.get("/{clip_id}/file", response_class=FileResponse)
def download_clip(clip_id: int, db: SessionDep) -> FileResponse:
    """The rendered mp4 (vertical, captioned)."""
    clip = _get(db, clip_id)
    if clip.status != ClipStatus.ready or not clip.path:
        raise HTTPException(status.HTTP_409_CONFLICT, f"clip is {clip.status}")
    path = Path(clip.path).resolve()
    if not path.is_relative_to(get_settings().data_dir.resolve()) or not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "clip file missing")
    return FileResponse(
        path, media_type="video/mp4", filename=f"clip_{clip.job_id}_{clip.index:02d}.mp4"
    )


@router.patch("/{clip_id}", status_code=status.HTTP_202_ACCEPTED, response_model=ClipRead)
def trim_clip(clip_id: int, body: ClipUpdate, db: SessionDep, enqueue: EnqueueDep) -> ClipRead:
    """Change start and/or end (seconds in the source video) and re-render this clip only.

    The clip's start/end in responses update once the render finishes (`status: ready`).
    """
    clip = _get(db, clip_id)
    start = body.start if body.start is not None else clip.start
    end = body.end if body.end is not None else clip.end
    if end <= start:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "end must be after start")
    if not MIN_TRIM_LEN <= end - start <= MAX_TRIM_LEN:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"clip length must be {MIN_TRIM_LEN:g}-{MAX_TRIM_LEN:g}s, got {end - start:.1f}s",
        )
    return _queue_render(db, enqueue, clip, start, end)


@router.post("/{clip_id}/render", status_code=status.HTTP_202_ACCEPTED, response_model=ClipRead)
def rerender(clip_id: int, db: SessionDep, enqueue: EnqueueDep) -> ClipRead:
    """Re-render with the current start/end (e.g. after changing caption settings)."""
    clip = _get(db, clip_id)
    return _queue_render(db, enqueue, clip, clip.start, clip.end)


@router.delete("/{clip_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_clip(clip_id: int, db: SessionDep) -> None:
    """Delete one clip and its files. The rest of the job is kept."""
    clip = _get(db, clip_id)
    if clip.status in (ClipStatus.queued, ClipStatus.rendering):
        raise HTTPException(status.HTTP_409_CONFLICT, "clip is being re-rendered; try again soon")
    job_id, index = clip.job_id, clip.index
    db.delete(clip)
    db.commit()
    storage.remove_clip_files(job_id, index)
