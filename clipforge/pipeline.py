"""Orchestrates the stages: ingest → transcribe → highlights → cut → reframe → captions.

Each stage caches its output in `data/jobs/<job_id>/`, so re-running a job only redoes
stages whose output is missing (or everything, with `force=True`).
"""

import json
import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from clipforge import captions, cut, ffmpeg, highlights, ingest, reframe, transcribe
from clipforge.config import Settings, get_settings
from clipforge.llm import ChatClient, get_chat_client
from clipforge.models import ClipSpec, Transcript

log = logging.getLogger(__name__)

# (stage name, fraction of the whole job complete 0..1)
ProgressCallback = Callable[[str, float], None]

# Rough share of total runtime per stage, for progress reporting.
_STAGES = [
    ("ingest", 0.1), ("transcribe", 0.2), ("highlights", 0.1), ("cut", 0.15),
    ("reframe", 0.3), ("captions", 0.15),
]  # fmt: skip


@dataclass
class PipelineResult:
    job_id: str
    job_dir: Path
    clips: list[ClipSpec]
    timings: dict[str, float] = field(default_factory=dict)


def run(
    source: str,
    *,
    n: int | None = None,
    max_len: float | None = None,
    force: bool = False,
    job_id: str | None = None,
    settings: Settings | None = None,
    progress_cb: ProgressCallback | None = None,
    chat_client_factory: Callable[[], ChatClient] | None = None,
) -> PipelineResult:
    settings = settings or get_settings()
    n = n or settings.num_clips
    max_len = max_len or settings.max_clip_len
    job_id = job_id or ingest.make_job_id(source)
    job_dir = settings.job_dir(job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    get_client = chat_client_factory or (lambda: get_chat_client(settings))
    timings: dict[str, float] = {}
    done = 0.0

    def report(stage: str, frac: float) -> None:
        if progress_cb:
            progress_cb(stage, frac)

    @contextmanager
    def stage(name: str) -> Iterator[None]:
        nonlocal done
        report(name, done)
        t0 = time.perf_counter()
        yield
        timings[name] = round(time.perf_counter() - t0, 2)
        log.info("stage %s finished in %.1fs", name, timings[name])
        done += dict(_STAGES)[name]
        report(name, min(done, 1.0))

    log.info("job %s: %s -> %s", job_id, source, job_dir)
    with stage("ingest"):
        video = ingest.ingest(source, job_dir, force=force)
    with stage("transcribe"):
        transcript = transcribe.transcribe(video, job_dir, settings, force=force)
    with stage("highlights"):
        picked = highlights.pick_highlights(
            transcript, job_dir, settings, get_client, n=n, max_len=max_len, force=force
        )
    with stage("cut"):
        clips = cut.cut_clips(
            video, picked, transcript, job_dir, padding=settings.cut_padding, force=force
        )
    if settings.reframe_enabled:
        with stage("reframe"):
            clips = reframe.reframe_clips(clips, job_dir, settings, force=force)
        cut.save_clips(job_dir, clips)
    # Captions go last, onto the vertical clip, so the crop never cuts them off.
    if settings.captions_enabled:
        with stage("captions"):
            clips = captions.caption_clips(clips, job_dir, settings, force=force)
        cut.save_clips(job_dir, clips)

    timings["total"] = round(sum(timings.values()), 2)
    (job_dir / "run.json").write_text(
        json.dumps(
            {"source": source, "n": n, "max_len": max_len, "video_duration": transcript.duration,
             "timings": timings},
            indent=2,
        ),
        encoding="utf-8",
    )  # fmt: skip
    log.info("job %s: %d clips in %.1fs", job_id, len(clips), timings["total"])
    return PipelineResult(job_id=job_id, job_dir=job_dir, clips=clips, timings=timings)


def rerender_clip(
    job_dir: Path,
    index: int,
    *,
    start: float,
    end: float,
    settings: Settings | None = None,
) -> ClipSpec:
    """Re-cut one clip with new source timestamps and redo reframe + captions for it only.

    Reuses the cached source video and transcript; other clips are untouched. The times are
    used as given (no sentence snapping): this is a manual trim.
    """
    settings = settings or get_settings()
    clips = cut.load_clips(job_dir)
    pos = next((i for i, c in enumerate(clips) if c.index == index), None)
    if pos is None:
        raise ValueError(f"clip {index} not found in {job_dir}")
    old = clips[pos]
    duration = ffmpeg.duration(old.source)
    if not (0 <= start < end <= duration):
        raise ValueError(f"invalid span {start:.2f}-{end:.2f} (source is {duration:.1f}s long)")
    transcript = Transcript.model_validate_json(
        (job_dir / transcribe.TRANSCRIPT_FILE).read_text(encoding="utf-8")
    )
    h = old.highlight.model_copy(update={"start": start, "end": end})
    t0 = time.perf_counter()
    spec = cut.cut_one(
        old.source, h, index, transcript, job_dir, padding=settings.cut_padding, total=duration
    )
    if settings.reframe_enabled:
        spec = reframe.reframe_clips([spec], job_dir, settings)[0]
    if settings.captions_enabled:
        spec = captions.caption_clips([spec], job_dir, settings)[0]
    clips[pos] = spec
    cut.save_clips(job_dir, clips)
    log.info(
        "re-rendered clip %d (%.2f-%.2f) in %.1fs", index, start, end, time.perf_counter() - t0
    )
    return spec
