"""Stage 2: video → Transcript with word timestamps, cached as `transcript.json`.

Two backends, chosen by `TRANSCRIBE_MODE`:
- `groq`: Whisper on Groq's OpenAI-compatible endpoint. Audio is compressed to mono MP3 and
  split into parts if it is over the upload limit; part offsets are added back to timestamps.
- `local`: faster-whisper on this machine (optional extra).
"""

import logging
import math
from pathlib import Path
from typing import Any

from clipforge import ffmpeg
from clipforge.config import Settings
from clipforge.llm import ConfigError, groq_openai_client, openai_retryable, with_retry
from clipforge.models import Segment, Transcript, Word

log = logging.getLogger(__name__)

TRANSCRIPT_FILE = "transcript.json"


def transcribe(
    video: Path, job_dir: Path, settings: Settings, *, force: bool = False
) -> Transcript:
    out = job_dir / TRANSCRIPT_FILE
    if out.exists() and not force:
        log.info("transcribe: cached %s", out)
        return Transcript.model_validate_json(out.read_text(encoding="utf-8"))

    if settings.transcribe_mode == "groq":
        transcript = _transcribe_groq(video, job_dir, settings)
    else:
        transcript = _transcribe_local(video, job_dir, settings)

    out.write_text(transcript.model_dump_json(indent=2), encoding="utf-8")
    log.info(
        "transcribe: %d segments, %d words -> %s",
        len(transcript.segments), len(transcript.words), out,
    )  # fmt: skip
    return transcript


# --- Audio preparation ------------------------------------------------------


def prepare_audio_parts(video: Path, job_dir: Path, settings: Settings) -> list[tuple[float, Path]]:
    """Return `(offset_seconds, audio_path)` parts, each under `audio_max_mb`."""
    if not ffmpeg.has_audio(video):
        raise ValueError(f"{video} has no audio stream to transcribe")
    audio_dir = job_dir / "audio"
    total = ffmpeg.duration(video)
    full = ffmpeg.extract_audio(video, audio_dir / "audio.mp3", bitrate=settings.audio_bitrate)
    size_mb = full.stat().st_size / 1_000_000
    if size_mb <= settings.audio_max_mb:
        return [(0.0, full)]

    n_parts = math.ceil(size_mb / (settings.audio_max_mb * 0.9))  # 10% headroom
    part_len = total / n_parts
    log.info("transcribe: audio is %.1f MB, splitting into %d parts", size_mb, n_parts)
    parts = []
    for i in range(n_parts):
        start = i * part_len
        dst = audio_dir / f"part_{i:02d}.mp3"
        ffmpeg.extract_audio(
            video, dst, bitrate=settings.audio_bitrate, start=start, length=part_len
        )
        parts.append((start, dst))
    return parts


# --- Groq backend ---------------------------------------------------------------


def _transcribe_groq(video: Path, job_dir: Path, settings: Settings) -> Transcript:
    client = groq_openai_client(settings)
    responses: list[tuple[float, dict[str, Any]]] = []
    for offset, path in prepare_audio_parts(video, job_dir, settings):

        def call(path: Path = path) -> Any:
            with path.open("rb") as f:
                return client.audio.transcriptions.create(
                    model=settings.groq_whisper_model,
                    file=f,
                    response_format="verbose_json",
                    timestamp_granularities=["word", "segment"],
                    temperature=0.0,
                )

        log.info("transcribe: sending %s (offset %.1fs) to Groq", path.name, offset)
        resp = with_retry(
            openai_retryable(call),
            max_retries=settings.llm_max_retries,
            backoff_base=settings.llm_backoff_base,
            backoff_max=settings.llm_backoff_max,
            what=f"groq transcription ({settings.groq_whisper_model})",
        )
        data = resp.model_dump() if hasattr(resp, "model_dump") else dict(resp)
        responses.append((offset, data))
    return build_transcript(responses, duration=ffmpeg.duration(video))


def build_transcript(parts: list[tuple[float, dict[str, Any]]], duration: float) -> Transcript:
    """Merge verbose_json responses (one per audio part) into a single Transcript.

    The API returns words and segments as separate flat lists; each word is attached to the
    last segment that starts at or before it.
    """
    segments: list[Segment] = []
    language: str | None = None
    for offset, data in parts:
        language = language or data.get("language")
        segs = data.get("segments") or []
        words = data.get("words") or []
        part_segments: list[Segment] = []
        for s in segs:
            start = offset + float(s["start"])
            end = max(start, offset + float(s["end"]))
            part_segments.append(Segment(start=start, end=end, text=str(s["text"]).strip()))
        if not part_segments and words:
            # Some responses omit segments; fall back to one segment per part.
            text = " ".join(str(w["word"]).strip() for w in words)
            first, last = float(words[0]["start"]), float(words[-1]["end"])
            part_segments = [Segment(start=offset + first, end=offset + last, text=text)]

        i = 0
        for w in words:
            ws = offset + float(w["start"])
            we = max(ws, offset + float(w["end"]))
            text = str(w["word"]).strip()
            if not text:
                continue
            while i + 1 < len(part_segments) and part_segments[i + 1].start <= ws:
                i += 1
            if part_segments:
                part_segments[i].words.append(Word(start=ws, end=we, text=text))
        segments.extend(part_segments)

    segments = [s for s in segments if s.text]
    return Transcript(language=language, duration=duration, segments=segments)


# --- Local backend ----------------------------------------------------------------


def _transcribe_local(video: Path, job_dir: Path, settings: Settings) -> Transcript:
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise ConfigError("TRANSCRIBE_MODE=local needs: uv sync --extra local") from e

    audio = ffmpeg.extract_audio(video, job_dir / "audio" / "audio.mp3", bitrate="64k")
    compute_type = "int8" if settings.whisper_device == "cpu" else "default"
    model = WhisperModel(
        settings.whisper_model, device=settings.whisper_device, compute_type=compute_type
    )
    log.info("transcribe: running faster-whisper %s locally", settings.whisper_model)
    seg_iter, info = model.transcribe(str(audio), word_timestamps=True, vad_filter=True)
    segments = [
        Segment(
            start=s.start,
            end=max(s.start, s.end),
            text=s.text.strip(),
            words=[
                Word(
                    start=w.start,
                    end=max(w.start, w.end),
                    text=w.word.strip(),
                    probability=w.probability,
                )
                for w in (s.words or [])
                if w.word.strip()
            ],
        )
        for s in seg_iter
    ]
    return Transcript(language=info.language, duration=ffmpeg.duration(video), segments=segments)
