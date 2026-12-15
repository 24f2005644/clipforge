"""Disk usage and file removal for jobs and clips (everything stays inside DATA_DIR)."""

import logging
import shutil
import time
from pathlib import Path

from clipforge.config import get_settings

log = logging.getLogger(__name__)


def dir_size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    if not path.is_dir():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _inside(path: Path, root: Path) -> bool:
    return path.resolve().is_relative_to(root.resolve())


def upload_path(source: str) -> Path | None:
    """The uploaded file behind a job's source, if it was an upload (URLs have none)."""
    uploads = get_settings().data_dir / "uploads"
    path = Path(source)
    if source.startswith(("http://", "https://")) or not _inside(path, uploads):
        return None
    return path


def job_size(job_id: str, source: str) -> int:
    upload = upload_path(source)
    return dir_size(get_settings().job_dir(job_id)) + (dir_size(upload) if upload else 0)


def remove_job_files(job_id: str, source: str) -> int:
    """Delete the job folder and its uploaded video; returns bytes freed."""
    s = get_settings()
    freed = job_size(job_id, source)
    job_dir = s.job_dir(job_id)
    if job_dir.is_dir() and job_dir.resolve().parent == s.jobs_dir.resolve():
        shutil.rmtree(job_dir, ignore_errors=True)
    upload = upload_path(source)
    if upload is not None:
        upload.unlink(missing_ok=True)
    log.info("removed files of job %s (%d bytes)", job_id, freed)
    return freed


def remove_clip_files(job_id: str, index: int) -> int:
    """Delete every file of one clip (`clips/<nn>_*`, `<nn>.ass`); returns bytes freed."""
    clips_dir = get_settings().job_dir(job_id) / "clips"
    if not clips_dir.is_dir():
        return 0
    prefix = f"{index:02d}"
    freed = 0
    for p in clips_dir.iterdir():
        if p.is_file() and (p.stem == prefix or p.stem.startswith(prefix + "_")):
            freed += p.stat().st_size
            p.unlink(missing_ok=True)
    return freed


def _last_modified(path: Path) -> float:
    if path.is_file():
        return path.stat().st_mtime
    return max((p.stat().st_mtime for p in path.rglob("*")), default=path.stat().st_mtime)


# An upload is written before its job row exists: never treat a fresh one as leftover.
MIN_ORPHAN_AGE_S = 3600


def orphans(job_ids: set[str], sources: set[str], older_than_s: float | None = None) -> list[Path]:
    """Job folders with no job in the database (e.g. CLI runs) and uploads no job uses.

    With `older_than_s`, only those untouched for at least that long (and at least an hour).
    """
    s = get_settings()
    used = {p.resolve() for src in sources if (p := upload_path(src)) is not None}
    found = [d for d in s.jobs_dir.glob("*") if d.is_dir() and d.name not in job_ids]
    found += [f for f in (s.data_dir / "uploads").glob("*") if f.resolve() not in used]
    if older_than_s is None:
        return found
    cutoff = time.time() - max(older_than_s, MIN_ORPHAN_AGE_S)
    return [p for p in found if _last_modified(p) <= cutoff]


def remove_path(path: Path) -> int:
    freed = dir_size(path)
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)
    log.info("removed leftover %s (%d bytes)", path, freed)
    return freed


def usage() -> dict[str, int]:
    s = get_settings()
    jobs = dir_size(s.jobs_dir)
    uploads = dir_size(s.data_dir / "uploads")
    return {"jobs_bytes": jobs, "uploads_bytes": uploads, "total_bytes": jobs + uploads}
