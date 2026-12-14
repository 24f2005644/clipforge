"""Stage 3: transcript → LLM → ranked, sentence-snapped, non-overlapping Highlights.

Long transcripts are split into overlapping windows so each request fits the provider's
tokens-per-minute budget; candidates from all windows are merged afterwards.

Outputs in the job dir:
- `highlights_raw.json`: every candidate the LLM returned (the expensive part; reused when
  the request parameters are unchanged).
- `highlights.json`: the final list after snapping, length filtering and de-duplication.
"""

import json
import logging
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from string import Template
from typing import Any

from pydantic import ValidationError

from clipforge.config import Settings
from clipforge.llm import ChatClient
from clipforge.models import Highlight, HighlightList, Segment, Transcript

log = logging.getLogger(__name__)

RAW_FILE = "highlights_raw.json"
HIGHLIGHTS_FILE = "highlights.json"
PROMPT_PATH = Path(__file__).parent / "prompts" / "highlights.md"
SENTENCE_END = re.compile(r"[.!?…][\"')\]]*$")
PAUSE_SECONDS = 0.8


class HighlightError(RuntimeError):
    pass


@dataclass(frozen=True)
class Sentence:
    start: float
    end: float


# --- Chunking -------------------------------------------------------------------


def chunk_segments(
    transcript: Transcript, chunk_seconds: float, overlap: float
) -> list[list[Segment]]:
    """Split segments into `chunk_seconds` windows, each overlapping the last by `overlap`."""
    segs = transcript.segments
    if not segs:
        return []
    step = max(chunk_seconds - overlap, 1.0)
    last = segs[-1].start
    chunks: list[list[Segment]] = []
    t = segs[0].start
    while True:
        window = [s for s in segs if t <= s.start < t + chunk_seconds]
        if window:
            chunks.append(window)
        if t + chunk_seconds > last:
            break
        t += step
    return chunks


def format_chunk(segments: list[Segment]) -> str:
    return "\n".join(f"[{s.start:.1f}-{s.end:.1f}] {s.text}" for s in segments)


# --- LLM call + parsing ------------------------------------------------------------


def parse_highlights(raw: str) -> list[Highlight]:
    """Parse the LLM reply. Accepts `{"highlights": [...]}` or a bare list, optionally fenced."""
    text = raw.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    data: Any = json.loads(text)
    if isinstance(data, list):
        data = {"highlights": data}
    return HighlightList.model_validate(data).highlights


def ask_llm(client: ChatClient, system: str, user: str) -> list[Highlight]:
    """One LLM call; on a parse/validation failure, retry once with the error, then fail."""
    raw = client.complete(system, user)
    try:
        return parse_highlights(raw)
    except (json.JSONDecodeError, ValidationError) as e:
        log.warning("highlights: invalid LLM reply (%s); retrying once", _short(e))
        retry_user = (
            f"{user}\n\n---\nYour previous reply was invalid.\n"
            f"Previous reply:\n{raw[:4000]}\n\nError:\n{_short(e)}\n\n"
            "Reply again with ONLY the corrected JSON object."
        )
        raw2 = client.complete(system, retry_user)
        try:
            return parse_highlights(raw2)
        except (json.JSONDecodeError, ValidationError) as e2:
            raise HighlightError(
                f"LLM returned invalid highlights twice: {_short(e2)}\nReply: {raw2[:500]}"
            ) from e2


def _short(e: Exception) -> str:
    return str(e).strip()[:1500]


def build_prompt(n: int, min_len: float, max_len: float, chunk: list[Segment]) -> str:
    return Template(PROMPT_PATH.read_text(encoding="utf-8")).substitute(
        n=n,
        min_len=f"{min_len:g}",
        max_len=f"{max_len:g}",
        chunk_start=f"{chunk[0].start:.1f}",
        chunk_end=f"{chunk[-1].end:.1f}",
    )


def collect_candidates(
    transcript: Transcript,
    client: ChatClient,
    *,
    n: int,
    min_len: float,
    max_len: float,
    chunk_seconds: float,
    overlap: float,
) -> list[Highlight]:
    chunks = chunk_segments(transcript, chunk_seconds, overlap)
    if not chunks:
        raise HighlightError("transcript is empty; nothing to pick highlights from")
    # Over-ask: some candidates get dropped by snapping, length limits and de-duplication.
    per_chunk = max(3, math.ceil(2 * n / len(chunks)))
    candidates: list[Highlight] = []
    for i, chunk in enumerate(chunks, 1):
        log.info(
            "highlights: chunk %d/%d (%.0fs-%.0fs), asking for %d",
            i, len(chunks), chunk[0].start, chunk[-1].end, per_chunk,
        )  # fmt: skip
        system = build_prompt(per_chunk, min_len, max_len, chunk)
        found = ask_llm(client, system, format_chunk(chunk))
        log.info("highlights: chunk %d returned %d candidates", i, len(found))
        candidates.extend(found)
    return candidates


# --- Post-processing ----------------------------------------------------------------


def sentences_from(transcript: Transcript) -> list[Sentence]:
    """Group words into sentences, breaking on end punctuation or a long pause."""
    words = transcript.words
    sentences: list[Sentence] = []
    if not words:
        return [Sentence(s.start, s.end) for s in transcript.segments]
    start = words[0].start
    for i, w in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else None
        if nxt is None or SENTENCE_END.search(w.text) or nxt.start - w.end >= PAUSE_SECONDS:
            sentences.append(Sentence(start, w.end))
            if nxt is not None:
                start = nxt.start
    return sentences


def snap(
    h: Highlight, sentences: list[Sentence], min_len: float, max_len: float
) -> Highlight | None:
    """Move start/end to the nearest sentence boundaries, then fit [min_len, max_len].

    Returns None if no sentence-aligned span of a valid length exists near the pick.
    """
    if not sentences:
        return h if min_len <= h.duration <= max_len else None
    si = min(range(len(sentences)), key=lambda i: abs(sentences[i].start - h.start))
    ends = range(si, len(sentences))
    ei = min(ends, key=lambda i: abs(sentences[i].end - h.end))

    def length(a: int, b: int) -> float:
        return sentences[b].end - sentences[a].start

    while ei > si and length(si, ei) > max_len:
        ei -= 1
    while ei + 1 < len(sentences) and length(si, ei) < min_len and length(si, ei + 1) <= max_len:
        ei += 1
    if not (min_len <= length(si, ei) <= max_len):
        return None
    return h.model_copy(update={"start": sentences[si].start, "end": sentences[ei].end})


def overlaps(a: Highlight, b: Highlight) -> bool:
    return a.start < b.end and b.start < a.end


def select(
    candidates: list[Highlight],
    transcript: Transcript,
    *,
    n: int,
    min_len: float,
    max_len: float,
) -> list[Highlight]:
    """Snap, length-filter, drop overlaps (keeping the higher score) and take the top n."""
    sentences = sentences_from(transcript)
    snapped: list[Highlight] = []
    for c in candidates:
        c = c.model_copy(
            update={"start": max(0.0, c.start), "end": min(transcript.duration, c.end)}
        )
        if c.end <= c.start:
            continue
        s = snap(c, sentences, min_len, max_len)
        if s is None:
            log.debug("highlights: dropped %r (%.1f-%.1f): no valid span", c.title, c.start, c.end)
            continue
        snapped.append(s)

    chosen: list[Highlight] = []
    for h in sorted(snapped, key=lambda h: h.score, reverse=True):
        if not any(overlaps(h, k) for k in chosen):
            chosen.append(h)
        if len(chosen) == n:
            break
    return chosen


# --- Stage entry point ----------------------------------------------------------------


def pick_highlights(
    transcript: Transcript,
    job_dir: Path,
    settings: Settings,
    get_client: Callable[[], ChatClient],
    *,
    n: int,
    max_len: float,
    force: bool = False,
) -> list[Highlight]:
    min_len = settings.min_clip_len
    if max_len < min_len:
        raise ValueError(f"max_len ({max_len}) must be >= min clip length ({min_len})")
    params = {
        "provider": settings.llm_provider,
        "model": settings.resolved_llm_model,
        "n": n,
        "min_len": min_len,
        "max_len": max_len,
        "chunk_seconds": settings.chunk_minutes * 60,
        "overlap": settings.chunk_overlap_seconds,
        "prompt": PROMPT_PATH.read_text(encoding="utf-8"),
    }

    raw_path = job_dir / RAW_FILE
    candidates: list[Highlight] | None = None
    if raw_path.exists() and not force:
        cached = json.loads(raw_path.read_text(encoding="utf-8"))
        if cached.get("params") == params:
            log.info("highlights: cached candidates %s", raw_path)
            candidates = HighlightList.model_validate(cached).highlights
        else:
            log.info("highlights: parameters changed, re-asking the LLM")

    if candidates is None:
        candidates = collect_candidates(
            transcript,
            get_client(),
            n=n,
            min_len=min_len,
            max_len=max_len,
            chunk_seconds=params["chunk_seconds"],
            overlap=params["overlap"],
        )
        raw_path.write_text(
            json.dumps(
                {"params": params, "highlights": [c.model_dump() for c in candidates]}, indent=2
            ),
            encoding="utf-8",
        )

    chosen = select(candidates, transcript, n=n, min_len=min_len, max_len=max_len)
    (job_dir / HIGHLIGHTS_FILE).write_text(
        HighlightList(highlights=chosen).model_dump_json(indent=2), encoding="utf-8"
    )
    log.info("highlights: %d candidates -> %d clips", len(candidates), len(chosen))
    if not chosen:
        raise HighlightError(
            "no usable highlights found (all candidates were invalid or too short/long)"
        )
    return chosen
