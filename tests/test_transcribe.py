from pathlib import Path

from clipforge import transcribe as tr
from clipforge.config import Settings


def test_build_transcript_attaches_words_to_segments() -> None:
    data = {
        "language": "en",
        "segments": [
            {"start": 0.0, "end": 2.0, "text": " Hello there."},
            {"start": 2.0, "end": 4.0, "text": " General Kenobi."},
        ],
        "words": [
            {"word": "Hello", "start": 0.0, "end": 0.5},
            {"word": "there.", "start": 0.6, "end": 1.9},
            {"word": "General", "start": 2.1, "end": 2.8},
            {"word": "Kenobi.", "start": 2.9, "end": 3.9},
        ],
    }
    t = tr.build_transcript([(0.0, data)], duration=4.0)
    assert [s.text for s in t.segments] == ["Hello there.", "General Kenobi."]
    assert [w.text for w in t.segments[1].words] == ["General", "Kenobi."]
    assert t.language == "en"


def test_build_transcript_offsets_split_parts() -> None:
    part = {
        "segments": [{"start": 0.0, "end": 1.0, "text": "Hi."}],
        "words": [{"word": "Hi.", "start": 0.1, "end": 0.9}],
    }
    t = tr.build_transcript([(0.0, part), (600.0, part)], duration=601.0)
    assert [s.start for s in t.segments] == [0.0, 600.0]
    assert t.words[1].start == 600.1


def test_build_transcript_without_segments_falls_back() -> None:
    data = {"words": [{"word": "a", "start": 1, "end": 2}, {"word": "b.", "start": 2, "end": 3}]}
    t = tr.build_transcript([(0.0, data)], duration=3)
    assert len(t.segments) == 1 and t.segments[0].text == "a b." and len(t.words) == 2


def test_audio_is_compressed_and_split_when_too_big(
    sample_video: Path, settings: Settings, tmp_path: Path
) -> None:
    whole = tr.prepare_audio_parts(sample_video, tmp_path, settings)
    assert len(whole) == 1 and whole[0][1].suffix == ".mp3"

    small = settings.model_copy(update={"audio_max_mb": 0.05})  # 30s at 32k ~ 120 KB
    parts = tr.prepare_audio_parts(sample_video, tmp_path / "split", small)
    assert len(parts) >= 3
    assert parts[0][0] == 0.0 and parts[1][0] > 0
    assert all(p.stat().st_size / 1e6 <= 0.05 for _, p in parts)


def test_transcript_is_cached(
    sample_video: Path, settings: Settings, tmp_path: Path, monkeypatch
) -> None:
    calls = {"n": 0}

    def fake_groq(video, job_dir, s):
        calls["n"] += 1
        return tr.build_transcript([(0.0, {"words": [{"word": "x.", "start": 0, "end": 1}]})], 30)

    monkeypatch.setattr(tr, "_transcribe_groq", fake_groq)
    a = tr.transcribe(sample_video, tmp_path, settings)
    b = tr.transcribe(sample_video, tmp_path, settings)
    assert a == b and calls["n"] == 1
    tr.transcribe(sample_video, tmp_path, settings, force=True)
    assert calls["n"] == 2
