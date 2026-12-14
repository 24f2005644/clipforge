from pathlib import Path

import pytest

from clipforge import ffmpeg
from clipforge.config import Settings
from clipforge.models import Segment, Transcript, Word

FIXTURE = Path(__file__).parent / "fixtures" / "sample_30s.mp4"


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The real fixture if present, else a synthetic 30s test pattern with a tone."""
    if FIXTURE.exists():
        return FIXTURE
    out = tmp_path_factory.mktemp("fixture") / "synthetic_30s.mp4"
    ffmpeg.run_ffmpeg([
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=30",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=30",
        "-shortest", *ffmpeg.VIDEO_ENCODE_ARGS, *ffmpeg.AUDIO_ENCODE_ARGS, str(out),
    ])  # fmt: skip
    return out


def make_transcript(sentences: list[tuple[float, float, str]], duration: float) -> Transcript:
    """One segment per sentence, words spread evenly across it."""
    segments = []
    for start, end, text in sentences:
        tokens = text.split()
        step = (end - start) / len(tokens)
        words = [
            Word(start=start + i * step, end=start + (i + 1) * step - 0.01, text=t)
            for i, t in enumerate(tokens)
        ]
        segments.append(Segment(start=start, end=end, text=text, words=words))
    return Transcript(language="en", duration=duration, segments=segments)


@pytest.fixture
def transcript_30s() -> Transcript:
    # Six 5-second sentences.
    return make_transcript(
        [(i * 5.0, i * 5.0 + 4.8, f"This is sentence number {i} here.") for i in range(6)],
        duration=30.0,
    )


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        data_dir=tmp_path / "data",
        groq_api_key=None,
        min_clip_len=8,
        max_clip_len=20,
        chunk_minutes=12,
    )


class FakeChat:
    """ChatClient stand-in returning canned replies in order."""

    model = "fake"

    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        return self.replies.pop(0)
