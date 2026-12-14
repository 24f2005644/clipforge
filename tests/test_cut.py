from pathlib import Path

import pytest

from clipforge import cut, ffmpeg
from clipforge.models import Highlight, Transcript


def H(start: float, end: float) -> Highlight:
    return Highlight(start=start, end=end, title="t", hook="h", score=50, reason="r")


def test_cut_produces_accurate_clips_and_caches(
    sample_video: Path, transcript_30s: Transcript, tmp_path: Path
) -> None:
    specs = cut.cut_clips(sample_video, [H(5, 14.8), H(20, 29.8)], transcript_30s, tmp_path)
    assert [s.index for s in specs] == [1, 2]
    first = specs[0]
    assert first.raw_path is not None and first.raw_path.exists()
    assert ffmpeg.duration(first.raw_path) == pytest.approx(first.end - first.start, abs=0.1)
    assert first.start == pytest.approx(4.85) and first.end == pytest.approx(14.95)
    assert specs[1].end == pytest.approx(min(29.95, ffmpeg.duration(sample_video)))
    assert all(first.start <= w.start and w.end <= first.end for w in first.words)
    info = ffmpeg.probe(first.raw_path)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert v["codec_name"] == "h264" and v["pix_fmt"] == "yuv420p"

    mtime = first.raw_path.stat().st_mtime_ns
    again = cut.cut_clips(sample_video, [H(5, 14.8)], transcript_30s, tmp_path)
    assert first.raw_path.stat().st_mtime_ns == mtime  # reused
    assert not cut.raw_path(tmp_path, 2).exists()  # stale clip removed
    assert len(again) == 1

    cut.cut_clips(sample_video, [H(10, 19.8)], transcript_30s, tmp_path)  # new span
    assert first.raw_path.stat().st_mtime_ns != mtime
