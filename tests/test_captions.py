from pathlib import Path

import pysubs2
import pytest

from clipforge import captions, cut, ffmpeg
from clipforge.config import Settings
from clipforge.models import ClipSpec, Highlight, Transcript, Word


def W(start: float, end: float, text: str) -> Word:
    return Word(start=start, end=end, text=text)


def words_from(text: str, start: float = 0.0, step: float = 0.3, gap: float = 0.0) -> list[Word]:
    out, t = [], start
    for tok in text.split():
        out.append(W(t, t + step - 0.02, tok))
        t += step + gap
    return out


def make_clip(words: list[Word], start: float = 0.0, end: float | None = None) -> ClipSpec:
    end = end if end is not None else words[-1].end + 0.5
    h = Highlight(start=start, end=end, title="T", hook="h", score=50, reason="r")
    return ClipSpec(index=1, start=start, end=end, highlight=h, source=Path("x.mp4"), words=words)


# --- chunking ------------------------------------------------------------------------


def test_chunks_respect_max_words() -> None:
    chunks = captions.chunk_words(
        words_from("one two three four five six seven"), max_words=3, max_chars=99
    )
    assert [len(c) for c in chunks] == [3, 3, 1]


def test_chunks_break_at_punctuation_and_pauses() -> None:
    ws = [*words_from("Hello there. How are", step=0.3), W(5.0, 5.3, "you")]
    chunks = captions.chunk_words(ws, max_words=4, max_chars=99)
    assert [[w.text for w in c] for c in chunks] == [["Hello", "there."], ["How", "are"], ["you"]]


def test_chunks_respect_max_chars() -> None:
    chunks = captions.chunk_words(
        words_from("extraordinary unbelievable a"), max_words=4, max_chars=20
    )
    assert [len(c) for c in chunks] == [1, 2]


# --- ASS output ------------------------------------------------------------------------


def test_one_event_per_word_with_moving_highlight(settings: Settings) -> None:
    clip = make_clip(words_from("we are so back"))
    subs = captions.build_ass(clip, 1080, 1920, settings)
    assert len(subs.events) == 4
    hl = "{\\1c&H00E6FF&}"  # #FFE600 in ASS BGR
    assert subs.events[0].text == f"{hl}WE{{\\r}} ARE SO BACK"
    assert subs.events[2].text == f"WE ARE {hl}SO{{\\r}} BACK"
    # Events are contiguous: no flicker between words of a chunk.
    for a, b in zip(subs.events, subs.events[1:], strict=False):
        assert a.end == b.start


def test_times_are_relative_to_clip_start(settings: Settings) -> None:
    clip = make_clip(words_from("hello world", start=100.0), start=99.5, end=101.5)
    subs = captions.build_ass(clip, 1080, 1920, settings)
    assert subs.events[0].start == 500
    assert subs.events[-1].end <= 2000


def test_short_gap_between_chunks_is_bridged(settings: Settings) -> None:
    ws = [W(0, 0.5, "First."), W(0.8, 1.2, "Second.")]
    subs = captions.build_ass(make_clip(ws), 1080, 1920, settings)
    assert subs.events[0].end == subs.events[1].start == 800


def test_style_scales_with_frame_and_sits_in_lower_third(settings: Settings) -> None:
    v = captions.style_for(1080, 1920, settings)
    h = captions.style_for(1920, 1080, settings)
    assert v.bold and v.outline > 0
    assert v.alignment == pysubs2.Alignment.BOTTOM_CENTER
    assert 70 <= v.fontsize <= 100 and 50 <= h.fontsize <= 80
    assert 1920 * 0.15 < v.marginv < 1920 * 0.34


def test_override_characters_are_neutralised(settings: Settings) -> None:
    clip = make_clip([W(0, 0.5, "{\\b0}hack")])
    text = captions.build_ass(clip, 1080, 1920, settings).events[0].text
    assert "\\b0" not in text and "(/B0)HACK" in text


def test_ass_file_roundtrips(settings: Settings) -> None:
    content = captions.build_ass(make_clip(words_from("a b c")), 1080, 1920, settings).to_string(
        "ass"
    )
    parsed = pysubs2.SSAFile.from_string(content)
    assert parsed.info["PlayResX"] == "1080" and len(parsed.events) == 3


# --- burn-in -------------------------------------------------------------------------


def test_caption_clips_burns_and_caches(
    sample_video: Path, transcript_30s: Transcript, settings: Settings, tmp_path: Path
) -> None:
    h = Highlight(start=5, end=14.8, title="t", hook="h", score=50, reason="r")
    specs = cut.cut_clips(sample_video, [h], transcript_30s, tmp_path)
    out = captions.caption_clips(specs, tmp_path, settings)
    final = out[0].final_path
    assert final is not None and final.exists() and out[0].ass_path.exists()
    assert ffmpeg.video_size(final) == ffmpeg.video_size(specs[0].raw_path)
    assert ffmpeg.duration(final) == pytest.approx(ffmpeg.duration(specs[0].raw_path), abs=0.1)

    mtime = final.stat().st_mtime_ns
    captions.caption_clips(specs, tmp_path, settings)
    assert final.stat().st_mtime_ns == mtime  # cached

    changed = settings.model_copy(update={"caption_highlight_color": "#00FF00"})
    captions.caption_clips(specs, tmp_path, changed)
    assert final.stat().st_mtime_ns != mtime  # style change re-burns


def test_burn_works_with_spaces_in_paths(
    sample_video: Path, transcript_30s: Transcript, settings: Settings, tmp_path: Path
) -> None:
    job = tmp_path / "dir with spaces, and: colon"
    h = Highlight(start=0, end=9.8, title="t", hook="h", score=50, reason="r")
    specs = cut.cut_clips(sample_video, [h], transcript_30s, job)
    out = captions.caption_clips(specs, job, settings)
    assert out[0].final_path.exists()


def test_caption_clips_creates_output_folder(
    sample_video: Path, transcript_30s: Transcript, settings: Settings, tmp_path: Path
) -> None:
    h = Highlight(start=0, end=9.8, title="t", hook="h", score=50, reason="r")
    specs = cut.cut_clips(sample_video, [h], transcript_30s, tmp_path / "cut_job")
    out = captions.caption_clips(specs, tmp_path / "fresh_job", settings)
    assert out[0].final_path is not None and out[0].final_path.exists()
