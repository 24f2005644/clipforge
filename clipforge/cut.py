"""Stage 4: cut each Highlight out of the source video → `clips/<n>_raw.mp4` + `clips.json`."""

import json
import logging
from pathlib import Path

from clipforge import ffmpeg
from clipforge.models import ClipSpec, Highlight, Transcript, Word

log = logging.getLogger(__name__)

CLIPS_DIR = "clips"
CLIPS_FILE = "clips.json"


def raw_path(job_dir: Path, index: int) -> Path:
    return job_dir / CLIPS_DIR / f"{index:02d}_raw.mp4"


def padded_span(
    h: Highlight, words: list[Word], padding: float, total: float
) -> tuple[float, float]:
    """Pad the highlight by `padding`, but never into the neighbouring words.

    In fast speech the next word often starts right where a sentence ends, so blind padding
    leaks a stray "But" or "You" into the clip.
    """
    # Neighbours are found by word order, not time: Whisper timestamps can overlap
    # (the next word may "start" before the last word of the sentence ends).
    first = next((i for i, w in enumerate(words) if w.start >= h.start - 1e-3), len(words))
    last = max((i for i, w in enumerate(words) if w.end <= h.end + 1e-3), default=-1)
    prev_end = words[first - 1].end if first > 0 else 0.0
    next_start = words[last + 1].start if last + 1 < len(words) else total
    # Pad into silence only; if a neighbour overlaps the span, cut mid-overlap.
    if prev_end <= h.start:
        start = max(0.0, h.start - padding, prev_end)
    else:
        start = (prev_end + h.start) / 2
    if next_start >= h.end:
        end = min(total, h.end + padding, next_start)
    else:
        end = (next_start + h.end) / 2
    return start, end


def load_clips(job_dir: Path) -> list[ClipSpec]:
    path = job_dir / CLIPS_FILE
    if not path.exists():
        return []
    return [ClipSpec.model_validate(c) for c in json.loads(path.read_text(encoding="utf-8"))]


def cut_one(
    video: Path,
    h: Highlight,
    index: int,
    transcript: Transcript,
    job_dir: Path,
    *,
    padding: float = 0.15,
    previous: ClipSpec | None = None,
    force: bool = False,
    total: float | None = None,
) -> ClipSpec:
    """Cut a single highlight to `clips/<index>_raw.mp4` (reused if `previous` matches)."""
    total = total if total is not None else ffmpeg.duration(video)
    words = transcript.words
    start, end = padded_span(h, words, padding, total)
    dst = raw_path(job_dir, index)
    spec = ClipSpec(
        index=index,
        start=start,
        end=end,
        highlight=h,
        source=video,
        words=[w for w in words if w.start >= h.start - 1e-3 and w.end <= h.end + 1e-3],
        raw_path=dst,
    )
    reusable = (
        previous is not None
        and dst.exists()
        and abs(previous.start - start) < 1e-3
        and abs(previous.end - end) < 1e-3
        and previous.source == video
    )
    if reusable and not force:
        log.info("cut: cached %s", dst.name)
    else:
        log.info("cut: %s  %.2f-%.2f (%.1fs) %r", dst.name, start, end, end - start, h.title)
        ffmpeg.cut(video, dst, start, end)
    return spec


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
    previous = {c.index: c for c in load_clips(job_dir)}
    specs = [
        cut_one(video, h, index, transcript, job_dir, padding=padding,
                previous=previous.get(index), force=force, total=total)
        for index, h in enumerate(highlights, 1)
    ]  # fmt: skip

    # Remove every file (raw, captions, final...) belonging to clips that no longer exist.
    keep = {f"{s.index:02d}" for s in specs}
    for stale in (job_dir / CLIPS_DIR).iterdir():
        if stale.is_file() and stale.name[:2].isdigit() and stale.name[:2] not in keep:
            stale.unlink()
    save_clips(job_dir, specs)
    return specs


def save_clips(job_dir: Path, specs: list[ClipSpec]) -> None:
    (job_dir / CLIPS_FILE).write_text(
        json.dumps([s.model_dump(mode="json") for s in specs], indent=2), encoding="utf-8"
    )
