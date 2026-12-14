"""Thin wrapper around the ffmpeg/ffprobe binaries.

Every ffmpeg/ffprobe call in the project goes through this module. Arguments are always
passed as lists (never `shell=True`).
"""

import json
import logging
import shutil
import subprocess
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# Project-wide default encode (see CLAUDE.md).
VIDEO_ENCODE_ARGS: list[str] = [
    "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
]  # fmt: skip
AUDIO_ENCODE_ARGS: list[str] = ["-c:a", "aac", "-b:a", "128k"]
FASTSTART_ARGS: list[str] = ["-movflags", "+faststart"]


class FFmpegError(RuntimeError):
    pass


def _binary(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise FFmpegError(f"{name} not found on PATH; install ffmpeg")
    return path


def run_ffmpeg(args: list[str], *, cwd: Path | None = None) -> None:
    """Run ffmpeg with `args` (without the binary name), raising FFmpegError on failure."""
    cmd = [_binary("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args]
    log.debug("ffmpeg: %s", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=cwd)
    if proc.returncode != 0:
        raise FFmpegError(f"ffmpeg failed ({proc.returncode}): {proc.stderr.strip()[-2000:]}")


def probe(path: Path) -> dict[str, Any]:
    cmd = [
        _binary("ffprobe"), "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]  # fmt: skip
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise FFmpegError(f"ffprobe failed on {path}: {proc.stderr.strip()}")
    return json.loads(proc.stdout)


def duration(path: Path) -> float:
    return float(probe(path)["format"]["duration"])


def has_audio(path: Path) -> bool:
    return any(s.get("codec_type") == "audio" for s in probe(path).get("streams", []))


def extract_audio(
    src: Path,
    dst: Path,
    *,
    bitrate: str = "32k",
    start: float | None = None,
    length: float | None = None,
) -> Path:
    """Extract compressed mono 16 kHz MP3 audio (small enough for transcription APIs)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    args: list[str] = []
    if start is not None:
        args += ["-ss", f"{start:.3f}"]
    args += ["-i", str(src)]
    if length is not None:
        args += ["-t", f"{length:.3f}"]
    args += ["-vn", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", bitrate, str(dst)]
    run_ffmpeg(args)
    return dst


def cut(src: Path, dst: Path, start: float, end: float) -> Path:
    """Frame-accurate trim: `-ss` before `-i` plus a full re-encode."""
    if end <= start:
        raise ValueError(f"cut end ({end}) must be after start ({start})")
    dst.parent.mkdir(parents=True, exist_ok=True)
    args = [
        "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{end - start:.3f}",
        "-map", "0:v:0", "-map", "0:a:0?",
        *VIDEO_ENCODE_ARGS, *AUDIO_ENCODE_ARGS, *FASTSTART_ARGS, str(dst),
    ]  # fmt: skip
    run_ffmpeg(args)
    return dst


def video_size(path: Path) -> tuple[int, int]:
    """(width, height) of the first video stream, accounting for rotation metadata."""
    stream = next(s for s in probe(path)["streams"] if s.get("codec_type") == "video")
    w, h = int(stream["width"]), int(stream["height"])
    rotation = 0
    for sd in stream.get("side_data_list", []):
        rotation = int(sd.get("rotation", rotation))
    return (h, w) if abs(rotation) % 180 == 90 else (w, h)


def burn_subtitles(src: Path, ass: Path, dst: Path) -> Path:
    """Render an .ass file onto the video; audio is stream-copied.

    ffmpeg runs inside the .ass file's folder and refers to it by bare name, which avoids
    filtergraph escaping of paths with spaces, colons or quotes.
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    if any(c in ass.name for c in "\\:'[],;="):
        raise ValueError(f"unsafe subtitle file name for the ass filter: {ass.name}")
    args = [
        "-i", str(src.resolve()), "-vf", f"ass={ass.name}",
        "-map", "0:v:0", "-map", "0:a:0?",
        *VIDEO_ENCODE_ARGS, "-c:a", "copy", *FASTSTART_ARGS, str(dst.resolve()),
    ]  # fmt: skip
    run_ffmpeg(args, cwd=ass.parent.resolve())
    return dst


def filter_video(src: Path, dst: Path, vf: str, *, cwd: Path | None = None) -> Path:
    """Re-encode `src` through the video filtergraph `vf`; audio is stream-copied.

    Pass `cwd` when `vf` refers to helper files (e.g. sendcmd scripts) by bare name.
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    args = [
        "-i", str(src.resolve()), "-vf", vf, "-map", "0:v:0", "-map", "0:a:0?",
        *VIDEO_ENCODE_ARGS, "-c:a", "copy", *FASTSTART_ARGS, str(dst.resolve()),
    ]  # fmt: skip
    run_ffmpeg(args, cwd=cwd.resolve() if cwd else None)
    return dst
