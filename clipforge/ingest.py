"""Stage 1: get the source video into the job directory (download a URL or copy a local file)."""

import hashlib
import json
import logging
import shutil
from pathlib import Path

log = logging.getLogger(__name__)

SOURCE_META = "source.json"
# Prefer mp4/m4a so the merge doesn't need a re-encode; cap at 1080p (output is 1080x1920).
YTDLP_FORMAT = (
    "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/bv*[height<=1080]+ba/b"
)


def is_url(source: str) -> bool:
    return source.startswith(("http://", "https://"))


def make_job_id(source: str) -> str:
    """Deterministic id, so re-running the same source reuses its cached stages."""
    if is_url(source):
        key = source.strip()
    else:
        path = Path(source).resolve()
        stat = path.stat()
        key = f"{path}|{stat.st_size}|{int(stat.st_mtime)}"
    return hashlib.sha1(key.encode()).hexdigest()[:12]


def find_source(job_dir: Path) -> Path | None:
    for p in sorted(job_dir.glob("source.*")):
        if p.name != SOURCE_META and not p.name.endswith((".part", ".ytdl")):
            return p
    return None


def ingest(source: str, job_dir: Path, *, force: bool = False) -> Path:
    """Return the path of the job's source video, fetching it if needed."""
    job_dir.mkdir(parents=True, exist_ok=True)
    existing = find_source(job_dir)
    if existing and not force:
        log.info("ingest: cached %s", existing)
        return existing
    if existing:
        existing.unlink()

    if is_url(source):
        dst, meta = _download(source, job_dir)
    else:
        src = Path(source)
        if not src.is_file():
            raise FileNotFoundError(f"source video not found: {src}")
        dst = job_dir / f"source{src.suffix.lower() or '.mp4'}"
        shutil.copy2(src, dst)
        meta = {"source": str(src.resolve()), "title": src.stem}

    (job_dir / SOURCE_META).write_text(json.dumps(meta, indent=2), encoding="utf-8")
    log.info("ingest: wrote %s", dst)
    return dst


def _download(url: str, job_dir: Path) -> tuple[Path, dict[str, object]]:
    from yt_dlp import YoutubeDL  # heavy import; only needed for URLs

    opts = {
        "format": YTDLP_FORMAT,
        "merge_output_format": "mp4",
        "outtmpl": str(job_dir / "source.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
    }
    with YoutubeDL(opts) as ydl:  # type: ignore[arg-type]
        info = ydl.extract_info(url, download=True)
    dst = find_source(job_dir)
    if dst is None:
        raise RuntimeError(f"yt-dlp finished but no source file in {job_dir}")
    meta = {
        "source": url,
        "title": info.get("title"),
        "duration": info.get("duration"),
        "uploader": info.get("uploader"),
    }
    return dst, meta
