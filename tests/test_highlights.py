import json
from pathlib import Path

import pytest

from clipforge import highlights as hl
from clipforge.config import Settings
from clipforge.models import Highlight, Transcript
from tests.conftest import FakeChat, make_transcript


def H(start: float, end: float, score: float = 50, title: str = "t") -> Highlight:
    return Highlight(start=start, end=end, title=title, hook="h", score=score, reason="r")


def reply(*items: tuple[float, float, float]) -> str:
    return json.dumps(
        {"highlights": [
            {"start": s, "end": e, "title": f"clip {s}", "hook": "h", "score": sc, "reason": "r"}
            for s, e, sc in items
        ]}
    )  # fmt: skip


# --- parsing -------------------------------------------------------------------------


def test_parse_object_list_and_fenced() -> None:
    obj = reply((1, 30, 80))
    assert hl.parse_highlights(obj)[0].start == 1
    bare = json.dumps(json.loads(obj)["highlights"])
    assert len(hl.parse_highlights(bare)) == 1
    assert len(hl.parse_highlights(f"```json\n{obj}\n```")) == 1


def test_ask_llm_retries_once_with_error() -> None:
    client = FakeChat("not json", reply((1, 30, 80)))
    out = hl.ask_llm(client, "sys", "transcript")
    assert len(out) == 1
    assert len(client.calls) == 2
    assert "previous reply was invalid" in client.calls[1][1]
    assert "not json" in client.calls[1][1]


def test_ask_llm_fails_clearly_after_second_bad_reply() -> None:
    client = FakeChat('{"highlights": [{"start": 1}]}', "still bad")
    with pytest.raises(hl.HighlightError, match="invalid highlights twice"):
        hl.ask_llm(client, "sys", "transcript")


# --- chunking ------------------------------------------------------------------------


def test_chunking_splits_long_transcripts_with_overlap() -> None:
    # 60 minutes, a sentence every 10s.
    t = make_transcript([(i * 10.0, i * 10.0 + 9, "word word.") for i in range(360)], 3600)
    chunks = hl.chunk_segments(t, chunk_seconds=720, overlap=30)
    assert len(chunks) == 6
    # Neighbouring chunks share the overlap region.
    assert chunks[1][0].start < chunks[0][-1].end
    covered = {s.start for c in chunks for s in c}
    assert covered == {s.start for s in t.segments}


def test_short_transcript_is_one_chunk(transcript_30s: Transcript) -> None:
    assert len(hl.chunk_segments(transcript_30s, 720, 30)) == 1


# --- snapping ------------------------------------------------------------------------


def test_sentences_split_on_punctuation(transcript_30s: Transcript) -> None:
    sents = hl.sentences_from(transcript_30s)
    assert len(sents) == 6
    assert sents[0].start == 0.0
    assert sents[1].start == 5.0


def test_snap_moves_to_sentence_boundaries(transcript_30s: Transcript) -> None:
    sents = hl.sentences_from(transcript_30s)
    out = hl.snap(H(5.7, 18.2), sents, min_len=8, max_len=20)
    assert out is not None
    assert out.start == 5.0
    assert out.end == pytest.approx(19.8, abs=0.05)


def test_snap_shrinks_too_long_and_extends_too_short(transcript_30s: Transcript) -> None:
    sents = hl.sentences_from(transcript_30s)
    long = hl.snap(H(0, 29.8), sents, min_len=8, max_len=12)
    assert long is not None and long.duration <= 12
    short = hl.snap(H(10, 14.8), sents, min_len=8, max_len=20)
    assert short is not None and short.duration >= 8 and short.start == 10.0


def test_snap_rejects_when_no_valid_span(transcript_30s: Transcript) -> None:
    sents = hl.sentences_from(transcript_30s)
    assert hl.snap(H(25, 29.8), sents, min_len=8, max_len=20) is None  # last sentence only


# --- selection -----------------------------------------------------------------------


def test_select_drops_overlaps_keeping_higher_score(transcript_30s: Transcript) -> None:
    cands = [H(0, 9.8, score=60), H(5, 14.8, score=90), H(20, 29.8, score=70)]
    out = hl.select(cands, transcript_30s, n=5, min_len=8, max_len=20)
    assert [h.score for h in out] == [90, 70]


def test_select_limits_to_n(transcript_30s: Transcript) -> None:
    cands = [H(0, 9.8, 60), H(10, 19.8, 90), H(20, 29.8, 70)]
    assert len(hl.select(cands, transcript_30s, n=2, min_len=8, max_len=20)) == 2


# --- stage entry point / caching ------------------------------------------------------


def test_pick_highlights_caches_llm_candidates(
    transcript_30s: Transcript, settings: Settings, tmp_path: Path
) -> None:
    client = FakeChat(reply((0, 9.8, 60), (10, 19.8, 90)))
    out = hl.pick_highlights(transcript_30s, tmp_path, settings, lambda: client, n=2, max_len=20)
    assert [h.score for h in out] == [90, 60]
    assert (tmp_path / hl.RAW_FILE).exists() and (tmp_path / hl.HIGHLIGHTS_FILE).exists()

    def no_llm() -> FakeChat:
        raise AssertionError("LLM should not be called when cached")

    again = hl.pick_highlights(transcript_30s, tmp_path, settings, no_llm, n=2, max_len=20)
    assert again == out


def test_pick_highlights_reasks_when_params_change(
    transcript_30s: Transcript, settings: Settings, tmp_path: Path
) -> None:
    hl.pick_highlights(
        transcript_30s, tmp_path, settings, lambda: FakeChat(reply((0, 9.8, 60))), n=2, max_len=20
    )
    client = FakeChat(reply((10, 19.8, 90)))
    out = hl.pick_highlights(transcript_30s, tmp_path, settings, lambda: client, n=3, max_len=20)
    assert len(client.calls) == 1
    assert out[0].score == 90


def test_pick_highlights_fails_when_nothing_usable(
    transcript_30s: Transcript, settings: Settings, tmp_path: Path
) -> None:
    client = FakeChat(reply((25, 29.8, 60)))
    with pytest.raises(hl.HighlightError, match="no usable highlights"):
        hl.pick_highlights(transcript_30s, tmp_path, settings, lambda: client, n=2, max_len=20)
