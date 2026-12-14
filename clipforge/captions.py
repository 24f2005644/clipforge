"""Stage: word timestamps → styled `.ass` captions → burned into `clips/<n>_final.mp4`.

Words are grouped into short chunks (2-4 words). Each chunk is shown as one line, and one
subtitle event per word re-draws the line with the spoken word highlighted, so the
highlight moves word by word. Captions are burned in last, onto the vertical clip when
one exists (after reframing), else onto the raw cut.
"""

import logging
import re
from pathlib import Path

import pysubs2

from clipforge import ffmpeg
from clipforge.config import Settings
from clipforge.models import ClipSpec, Word

log = logging.getLogger(__name__)

STYLE = "Caption"
# A chunk ends after a word with this punctuation (sentence end or clause break).
CHUNK_BREAK = re.compile(r"[.,!?;:…][\"')\]]*$")
MAX_GAP = 0.6  # seconds of silence that end a chunk
LINGER = 0.15  # keep a chunk on screen briefly after its last word
BRIDGE = 0.4  # if the next chunk starts within this, hold until it does (no flicker)


# --- Chunking --------------------------------------------------------------------------


def chunk_words(words: list[Word], *, max_words: int, max_chars: int) -> list[list[Word]]:
    """Group words into caption chunks of at most `max_words` words / `max_chars` chars.

    Chunks also break at punctuation and pauses, so a caption never straddles two
    sentences or a silence.
    """
    chunks: list[list[Word]] = []
    current: list[Word] = []
    for w in words:
        if current:
            text_len = sum(len(x.text) + 1 for x in current) + len(w.text)
            gap = w.start - current[-1].end
            if (
                len(current) >= max_words
                or text_len > max_chars
                or CHUNK_BREAK.search(current[-1].text)
                or gap > MAX_GAP
            ):
                chunks.append(current)
                current = []
        current.append(w)
    if current:
        chunks.append(current)
    return chunks


# --- ASS building ----------------------------------------------------------------------


def _ass_color(hex_rgb: str) -> pysubs2.Color:
    h = hex_rgb.lstrip("#")
    return pysubs2.Color(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 0)


def _ass_inline_color(hex_rgb: str) -> str:
    h = hex_rgb.lstrip("#")
    return f"&H{h[4:6]}{h[2:4]}{h[0:2]}&"  # ASS is BGR


def _clean(text: str, uppercase: bool) -> str:
    # Braces and backslashes are ASS override syntax; never let transcript text inject them.
    text = text.replace("\\", "/").replace("{", "(").replace("}", ")")
    return text.upper() if uppercase else text


def style_for(width: int, height: int, settings: Settings) -> pysubs2.SSAStyle:
    """Caption style scaled to the frame: bold, outlined, centred in the lower third."""
    size = round(min(width * 0.075, height * 0.06))
    return pysubs2.SSAStyle(
        fontname=settings.caption_font,
        fontsize=size,
        primarycolor=_ass_color(settings.caption_text_color),
        outlinecolor=pysubs2.Color(0, 0, 0, 0),
        backcolor=pysubs2.Color(0, 0, 0, 128),
        bold=True,
        borderstyle=1,
        outline=max(2, round(size * 0.09)),
        shadow=max(1, round(size * 0.04)),
        alignment=pysubs2.Alignment.BOTTOM_CENTER,
        marginl=round(width * 0.06),
        marginr=round(width * 0.06),
        marginv=round(height * 0.22),
    )


def max_chars_for(width: int, style: pysubs2.SSAStyle) -> int:
    """Rough characters-per-line that fit, assuming ~0.62 em per bold uppercase glyph."""
    usable = width - style.marginl - style.marginr
    return max(8, int(usable / (style.fontsize * 0.62)))


def build_ass(clip: ClipSpec, width: int, height: int, settings: Settings) -> pysubs2.SSAFile:
    subs = pysubs2.SSAFile()
    subs.info.update(
        {"PlayResX": str(width), "PlayResY": str(height), "WrapStyle": "0",
         "ScaledBorderAndShadow": "yes", "Title": clip.highlight.title}
    )  # fmt: skip
    style = style_for(width, height, settings)
    subs.styles = {STYLE: style}
    hl = _ass_inline_color(settings.caption_highlight_color)
    clip_len = clip.end - clip.start

    def rel_ms(t: float) -> int:
        return round(min(max(t - clip.start, 0.0), clip_len) * 1000)

    chunks = chunk_words(
        clip.words, max_words=settings.caption_max_words, max_chars=max_chars_for(width, style)
    )
    for ci, chunk in enumerate(chunks):
        texts = [_clean(w.text, settings.caption_uppercase) for w in chunk]
        nxt = chunks[ci + 1][0].start if ci + 1 < len(chunks) else None
        chunk_end = chunk[-1].end + LINGER
        if nxt is not None:
            chunk_end = nxt if nxt - chunk[-1].end <= BRIDGE else min(chunk_end, nxt)
        for wi, w in enumerate(chunk):
            start = chunk[0].start if wi == 0 else max(w.start, chunk[wi - 1].start)
            end = chunk[wi + 1].start if wi + 1 < len(chunk) else chunk_end
            s_ms, e_ms = rel_ms(start), rel_ms(end)
            if e_ms <= s_ms:
                continue
            line = " ".join(
                f"{{\\1c{hl}}}{t}{{\\r}}" if i == wi else t for i, t in enumerate(texts)
            )
            subs.events.append(pysubs2.SSAEvent(start=s_ms, end=e_ms, text=line, style=STYLE))
    return subs


# --- Stage entry point -----------------------------------------------------------------


def ass_path(job_dir: Path, index: int) -> Path:
    return job_dir / "clips" / f"{index:02d}.ass"


def final_path(job_dir: Path, index: int) -> Path:
    return job_dir / "clips" / f"{index:02d}_final.mp4"


def caption_clips(
    clips: list[ClipSpec], job_dir: Path, settings: Settings, *, force: bool = False
) -> list[ClipSpec]:
    """Write `<n>.ass` and burn it into `<n>_final.mp4` for each clip.

    A final clip is reused when its .ass is unchanged and it is newer than its input video.
    """
    out: list[ClipSpec] = []
    for clip in clips:
        src = clip.vertical_path or clip.raw_path
        if src is None or not src.exists():
            raise FileNotFoundError(f"clip {clip.index}: no video to caption ({src})")
        width, height = ffmpeg.video_size(src)
        ass_file, final = ass_path(job_dir, clip.index), final_path(job_dir, clip.index)
        content = build_ass(clip, width, height, settings).to_string("ass")

        unchanged = (
            ass_file.exists()
            and ass_file.read_text(encoding="utf-8") == content
            and final.exists()
            and final.stat().st_mtime >= src.stat().st_mtime
        )
        if unchanged and not force:
            log.info("captions: cached %s", final.name)
        else:
            ass_file.parent.mkdir(parents=True, exist_ok=True)
            ass_file.write_text(content, encoding="utf-8")
            log.info("captions: %s (%d words, %dx%d)", final.name, len(clip.words), width, height)
            ffmpeg.burn_subtitles(src, ass_file, final)
        out.append(clip.model_copy(update={"ass_path": ass_file, "final_path": final}))
    return out
