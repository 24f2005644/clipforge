"""Pydantic data models shared by every pipeline stage."""

from pathlib import Path
from typing import Self

from pydantic import BaseModel, Field, model_validator


class _TimeSpan(BaseModel):
    start: float = Field(ge=0, description="Start time in seconds")
    end: float = Field(ge=0, description="End time in seconds")

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        if self.end < self.start:
            raise ValueError(f"end ({self.end}) must be >= start ({self.start})")
        return self

    @property
    def duration(self) -> float:
        return self.end - self.start


class Word(_TimeSpan):
    text: str
    probability: float | None = Field(default=None, ge=0, le=1)


class Segment(_TimeSpan):
    text: str
    words: list[Word] = Field(default_factory=list)


class Transcript(BaseModel):
    language: str | None = None
    duration: float = Field(ge=0)
    segments: list[Segment] = Field(default_factory=list)

    @property
    def words(self) -> list[Word]:
        return [w for seg in self.segments for w in seg.words]

    @property
    def text(self) -> str:
        return " ".join(seg.text.strip() for seg in self.segments)


class Highlight(_TimeSpan):
    """One candidate clip as returned by the LLM."""

    title: str = Field(min_length=1)
    hook: str
    score: float = Field(ge=0, le=100)
    reason: str


class HighlightList(BaseModel):
    """Wrapper so the LLM's JSON array can be validated in one call."""

    highlights: list[Highlight]


class ClipSpec(_TimeSpan):
    """A highlight resolved to concrete files for rendering."""

    index: int = Field(ge=0)
    highlight: Highlight
    source: Path
    words: list[Word] = Field(default_factory=list)
    raw_path: Path | None = None
    vertical_path: Path | None = None
    ass_path: Path | None = None
    final_path: Path | None = None
