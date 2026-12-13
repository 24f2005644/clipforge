import pytest
from pydantic import ValidationError

from clipforge.models import Highlight, HighlightList, Segment, Transcript, Word


def test_transcript_flattens_words() -> None:
    seg = Segment(
        start=0,
        end=1.0,
        text="hello world",
        words=[Word(start=0, end=0.4, text="hello"), Word(start=0.5, end=1.0, text="world")],
    )
    t = Transcript(language="en", duration=1.0, segments=[seg])
    assert [w.text for w in t.words] == ["hello", "world"]
    assert t.text == "hello world"


def test_timespan_rejects_end_before_start() -> None:
    with pytest.raises(ValidationError):
        Word(start=2.0, end=1.0, text="x")


def test_highlight_list_parses_llm_json() -> None:
    raw = (
        '{"highlights": [{"start": 10, "end": 40.5, "title": "T", "hook": "H",'
        ' "score": 87, "reason": "R"}]}'
    )
    hl = HighlightList.model_validate_json(raw).highlights[0]
    assert hl.duration == pytest.approx(30.5)


def test_highlight_score_bounds() -> None:
    with pytest.raises(ValidationError):
        Highlight(start=0, end=30, title="T", hook="H", score=150, reason="R")
