"""RQ tasks: run the pipeline for a job, re-render a single clip.

Start a worker with `uv run rq worker clipforge` from the project root.
"""

import logging
from collections.abc import Callable
from typing import Any

from redis import Redis
from rq import Queue
from sqlmodel import Session, delete, select

from api import storage
from api.db import get_engine, init_db
from api.tables import Clip, ClipStatus, Job, JobStatus, utcnow
from clipforge import pipeline
from clipforge.config import get_settings

log = logging.getLogger(__name__)

Enqueue = Callable[..., str]


def get_queue() -> Queue:
    s = get_settings()
    return Queue(s.queue_name, connection=Redis.from_url(s.redis_url))


def enqueue(func: str, *args: Any) -> str:
    """Put `func` (dotted path) on the RQ queue; returns the RQ job id."""
    s = get_settings()
    job = get_queue().enqueue(func, *args, job_timeout=s.job_timeout, result_ttl=86400)
    return job.id


def get_enqueuer() -> Enqueue:
    """FastAPI dependency (overridden in tests to run tasks inline)."""
    return enqueue


def _update_job(job_id: str, **fields: Any) -> None:
    with Session(get_engine()) as db:
        job = db.get(Job, job_id)
        if job is None:
            return
        for k, v in fields.items():
            setattr(job, k, v)
        job.updated_at = utcnow()
        db.add(job)
        db.commit()


def run_job(job_id: str) -> None:
    init_db()
    with Session(get_engine()) as db:
        job = db.get(Job, job_id)
        if job is None:
            log.info("job %s was deleted before it started; skipping", job_id)
            return
        source, n, max_len = job.source, job.n, job.max_len

    _update_job(job_id, status=JobStatus.running, stage="starting", progress=0.0, error=None)

    def progress(stage: str, frac: float) -> None:
        _update_job(job_id, stage=stage, progress=round(frac, 3))

    try:
        result = pipeline.run(source, n=n, max_len=max_len, job_id=job_id, progress_cb=progress)
    except Exception as e:
        log.exception("job %s failed", job_id)
        _update_job(job_id, status=JobStatus.failed, error=f"{type(e).__name__}: {e}"[:2000])
        raise

    with Session(get_engine()) as db:
        if db.get(Job, job_id) is None:  # deleted (force) while running: drop what we made
            log.info("job %s was deleted while running; removing its files", job_id)
            storage.remove_job_files(job_id, source)
            return
        db.exec(delete(Clip).where(Clip.job_id == job_id))  # type: ignore[call-overload]
        for c in result.clips:
            h = c.highlight
            path = c.final_path or c.vertical_path or c.raw_path
            db.add(
                Clip(job_id=job_id, index=c.index, start=h.start, end=h.end, title=h.title,
                     hook=h.hook, reason=h.reason, score=h.score,
                     path=str(path) if path else None)
            )  # fmt: skip
        db.commit()
    _update_job(job_id, status=JobStatus.done, stage="done", progress=1.0)


def rerender_clip(clip_id: int, start: float, end: float) -> None:
    init_db()
    with Session(get_engine()) as db:
        clip = db.get(Clip, clip_id)
        if clip is None:
            log.info("clip %s was deleted before its re-render; skipping", clip_id)
            return
        clip.status, clip.error, clip.updated_at = ClipStatus.rendering, None, utcnow()
        db.add(clip)
        db.commit()
        job_id, index = clip.job_id, clip.index

    try:
        spec = pipeline.rerender_clip(get_settings().job_dir(job_id), index, start=start, end=end)
    except Exception as e:
        log.exception("re-render of clip %s failed", clip_id)
        with Session(get_engine()) as db:
            clip = db.get(Clip, clip_id)
            if clip is not None:
                clip.status, clip.error = ClipStatus.failed, f"{type(e).__name__}: {e}"[:2000]
                clip.updated_at = utcnow()
                db.add(clip)
                db.commit()
        raise

    with Session(get_engine()) as db:
        clip = db.get(Clip, clip_id)
        if clip is None:
            return
        path = spec.final_path or spec.vertical_path or spec.raw_path
        clip.start, clip.end = spec.highlight.start, spec.highlight.end
        clip.path = str(path) if path else None
        clip.status, clip.updated_at = ClipStatus.ready, utcnow()
        db.add(clip)
        db.commit()


def clips_for(db: Session, job_id: str) -> list[Clip]:
    return list(db.exec(select(Clip).where(Clip.job_id == job_id).order_by(Clip.index)))
