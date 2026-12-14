import json
from pathlib import Path

import pytest

from clipforge import ffmpeg, pipeline
from clipforge import transcribe as tr
from clipforge.config import Settings
from clipforge.models import Transcript
from tests.conftest import FakeChat


@pytest.mark.slow
def test_full_run_on_fixture(
    sample_video: Path, settings: Settings, transcript_30s: Transcript, monkeypatch
) -> None:
    monkeypatch.setattr(tr, "_transcribe_groq", lambda video, job_dir, s: transcript_30s)
    reply = json.dumps({"highlights": [
        {"start": 0, "end": 9.8, "title": "A", "hook": "h", "score": 70, "reason": "r"},
        {"start": 15, "end": 29.8, "title": "B", "hook": "h", "score": 85, "reason": "r"},
    ]})  # fmt: skip
    stages: list[str] = []
    result = pipeline.run(
        str(sample_video),
        n=2,
        max_len=20,
        settings=settings,
        chat_client_factory=lambda: FakeChat(reply),
        progress_cb=lambda stage, frac: stages.append(stage),
    )
    assert [c.highlight.title for c in result.clips] == ["B", "A"]
    for c in result.clips:
        assert c.raw_path is not None
        assert ffmpeg.duration(c.raw_path) == pytest.approx(c.duration, abs=0.1)
    assert {"ingest", "transcribe", "highlights", "cut", "captions"} <= result.timings.keys()
    assert stages[0] == "ingest" and stages[-1] == "captions"
    for c in result.clips:
        assert c.final_path is not None and c.final_path.exists()
        assert c.ass_path is not None and c.ass_path.exists()
    for name in (
        "transcript.json",
        "highlights.json",
        "highlights_raw.json",
        "clips.json",
        "run.json",
    ):
        assert (result.job_dir / name).exists()
