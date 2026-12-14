"""Stage 4: cut each Highlight out of the source video → `clips/<n>_raw.mp4` + `clips.json`."""

import json
import logging
from pathlib import Path

from clipforge import ffmpeg
from clipforge.models import ClipSpec, Highlight, Transcript

log = logging.getLogger(__name__)

CLIPS_DIR = "clips"
CLIPS_FILE = "clips.json"


def raw_path(job_dir: Path, index: int) -> Path:
    return job_dir / CLIPS_DIR / f"{index:02d}_raw.mp4"


def _load_previous(job_dir: Path) -> dict[int, ClipSpec]:
    path = job_dir / CLIPS_FILE
    if not path.exists():
        return {}
    specs = [ClipSpec.model_validate(c) for c in json.loads(path.read_text(encoding="utf-8"))]
    return {c.index: c for c in specs}


def cut_clips(
    video: Path,
    highlights: list[Highlight],
    transcript: Transcript,
    job_dir: Path,
    *,
    padding: float = 0.15,
    force: bool = False,
) -> list[ClipSpec]:
    """Cut one raw clip per highlight (padded slightly; Whisper timestamps drift).

    A clip is re-used only if a previous run cut the exact same span to the same file.
    Word timestamps in each ClipSpec stay absolute (relative to the source video).
    """
    total = ffmpeg.duration(video)
    previous = _load_previous(job_dir)
    specs: list[ClipSpec] = []
    for index, h in enumerate(highlights, 1):
        start = max(0.0, h.start - padding)
        end = min(total, h.end + padding)
        dst = raw_path(job_dir, index)
        spec = ClipSpec(
            index=index,
            start=start,
            end=end,
            highlight=h,
            source=video,
            words=[w for w in transcript.words if w.start >= start and w.end <= end],
            raw_path=dst,
        )
        prev = previous.get(index)
        reusable = (
            prev is not None
            and dst.exists()
            and abs(prev.start - start) < 1e-3
            and abs(prev.end - end) < 1e-3
            and prev.source == video
        )
        if reusable and not force:
            log.info("cut: cached %s", dst.name)
        else:
            log.info("cut: %s  %.2f-%.2f (%.1fs) %r", dst.name, start, end, end - start, h.title)
            ffmpeg.cut(video, dst, start, end)
        specs.append(spec)

    keep = {s.raw_path for s in specs}
    for stale in (job_dir / CLIPS_DIR).glob("*_raw.mp4"):
        if stale not in keep:
            stale.unlink()
    (job_dir / CLIPS_FILE).write_text(
        json.dumps([s.model_dump(mode="json") for s in specs], indent=2), encoding="utf-8"
    )
    return specs
