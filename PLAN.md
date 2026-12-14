# ClipForge — AI Video Clipping Pipeline (Build Plan)

Long video in → 5–10 vertical, captioned short clips out.
`yt-dlp → Whisper (Groq API or local faster-whisper) → LLM highlight picker (Groq or Claude) → ffmpeg cut → face-tracked 9:16 reframe → burned-in captions`, wrapped in a FastAPI + worker + Vue app.

---

## 1. Stack

| Layer | Choice | Why |
|---|---|---|
| Language / env | Python 3.11+, `uv` | Fast installs, lockfile |
| Download | `yt-dlp` | YouTube & most sites |
| Transcription | `TRANSCRIBE_MODE=groq` (default): Groq's OpenAI-compatible endpoint with `whisper-large-v3-turbo` (or `whisper-large-v3`). `TRANSCRIBE_MODE=local`: `faster-whisper` (`small` on CPU, `large-v3` on GPU) | Groq is far faster than CPU Whisper and free; local is the offline fallback. Both give word-level timestamps |
| Highlight picking | `LLM_PROVIDER=groq` (default): open model on Groq (`openai/gpt-oss-120b` or `llama-3.3-70b-versatile`) via the `openai` SDK. `LLM_PROVIDER=anthropic`: Claude via the `anthropic` SDK. JSON output validated by Pydantic either way | Free development on Groq; Claude picks slightly better hooks. A swappable provider is also a good design talking point |
| LLM / API clients | `openai` SDK (pointed at `https://api.groq.com/openai/v1`), `anthropic` SDK (optional) | Groq is OpenAI-compatible, so one SDK covers both chat and transcription |
| Video processing | `ffmpeg` (system binary) via `subprocess` | Cutting, cropping, burning subs |
| Reframing | `opencv-python` with the YuNet face detector (model downloaded once into `models/`) | Find speaker, compute 9:16 crop. Chosen over MediaPipe, whose native library needs system GL (`libGLESv2`); YuNet needs nothing extra and handles profile faces |
| Captions | `pysubs2` → `.ass` files | Word-by-word highlight styling |
| Config | `pydantic-settings` + `.env` | API keys, provider switches, model names, paths |
| CLI | `typer` | `clipforge run <url>` |
| API | FastAPI + Uvicorn | You know it already |
| Jobs | Redis + RQ | Simpler than Celery, enough here |
| DB | SQLModel + SQLite (Postgres later) | Jobs, clips, status |
| Frontend | Vue 3 + Vite + TypeScript + Pinia + Tailwind | Your stack |
| Infra | Docker + docker-compose (api, worker, redis, web) | One-command demo |
| Quality | `pytest`, `ruff`, `mypy` (optional) | Claude Code can run these to self-check |

---

## 2. File structure

```
clipforge/
├── CLAUDE.md                  # Instructions Claude Code reads every session
├── PLAN.md                    # This file
├── README.md                  # Demo GIF, setup, architecture diagram
├── pyproject.toml             # uv-managed deps
├── .env.example               # GROQ_API_KEY, LLM_PROVIDER, TRANSCRIBE_MODE, models, DATA_DIR
├── docker-compose.yml
├── Dockerfile                 # api + worker image (includes ffmpeg)
│
├── clipforge/                 # Core pipeline (pure Python, no web code)
│   ├── __init__.py
│   ├── config.py              # Settings via pydantic-settings
│   ├── models.py              # Pydantic: Word, Segment, Transcript, Highlight, ClipSpec
│   ├── ingest.py              # download(url) / accept local file → video path
│   ├── transcribe.py          # audio → Transcript (word timestamps), cached as JSON; groq or local backend
│   ├── llm.py                 # Provider-agnostic chat client (groq | anthropic) + 429 retry/backoff
│   ├── highlights.py          # transcript → chunks → LLM → list[Highlight]; merge, snap to sentences
│   ├── prompts/
│   │   └── highlights.md      # The LLM prompt (versioned, easy to tweak)
│   ├── cut.py                 # ffmpeg trim per Highlight
│   ├── reframe.py             # sample frames → face boxes → smoothed crop path → 9:16
│   ├── captions.py            # words → .ass with per-word highlight → burn in
│   ├── ffmpeg.py              # Thin, tested wrapper around ffmpeg/ffprobe calls (incl. audio extract/split)
│   ├── pipeline.py            # Orchestrates all steps, reports progress via callback
│   └── cli.py                 # typer: `clipforge run <url|file> --n 8 --max-len 60`
│
├── api/                       # FastAPI app
│   ├── main.py                # App factory, CORS, static file serving for clips
│   ├── db.py                  # SQLModel engine/session
│   ├── tables.py              # Job, Clip tables
│   ├── routes/
│   │   ├── jobs.py            # POST /jobs, GET /jobs/{id}, GET /jobs
│   │   └── clips.py           # GET /clips/{id}, PATCH (adjust start/end), POST re-render
│   └── worker.py              # RQ job: runs pipeline, updates Job.status/progress
│
├── web/                       # Vue frontend
│   ├── package.json
│   ├── vite.config.ts
│   └── src/
│       ├── main.ts
│       ├── api.ts             # fetch wrapper
│       ├── stores/jobs.ts     # Pinia store, polls job status
│       ├── views/
│       │   ├── HomeView.vue   # Paste URL / upload
│       │   └── JobView.vue    # Progress bar + clip grid
│       └── components/
│           ├── ClipCard.vue   # Preview, score, title, download
│           └── TrimEditor.vue # Nudge start/end, re-render
│
├── tests/
│   ├── fixtures/sample_30s.mp4    # Short test video (talking head, you own it)
│   ├── test_highlights.py         # Mock LLM, test parsing + boundary snapping
│   ├── test_captions.py           # .ass generation from fake words
│   ├── test_reframe.py            # Crop math + smoothing
│   └── test_pipeline_e2e.py       # Full run on fixture (marked slow)
│
└── .claude/
    ├── settings.json          # Allowed commands (uv, pytest, ffmpeg, ruff)
    └── skills/
        ├── ffmpeg-recipes/SKILL.md
        └── pipeline-debug/SKILL.md
```

Data layout at runtime (`DATA_DIR`, git-ignored):
```
data/jobs/<job_id>/source.mp4, transcript.json, highlights.json, clips/<n>_raw.mp4, <n>_vertical.mp4, <n>.ass, <n>_final.mp4
```
Caching each stage's output lets you re-run only later stages, which saves a lot of time while tuning.

---

## 3. Claude Code setup

**`CLAUDE.md`**: see the separate file. It holds the project rules, commands and conventions.

**Skills to create in `.claude/skills/`** (each a folder with a `SKILL.md`):

1. **`ffmpeg-recipes`**: tested commands for trim (`-ss` before `-i` + re-encode for frame accuracy), crop with a moving x (`sendcmd` or per-segment crops), burn `.ass` (`-vf ass=...`), and a standard encode (`libx264 -preset veryfast -crf 23 -c:a aac`). This stops Claude from inventing ffmpeg flags each time.
2. **`pipeline-debug`**: how to re-run a single stage on a cached job (`clipforge stage reframe <job_id>`), where artifacts live, and how to check a clip with `ffprobe` and by extracting a frame to PNG.

Optional: a slash command such as `.claude/commands/new-stage.md` ("add a pipeline stage with model, function, cache file, test, CLI flag").

**MCP / tools:** none are required. Install system `ffmpeg` and Redis (or just run Redis in Docker).

---

## 3a. Providers and Groq rate limits

The default setup runs on Groq's free tier: no money, but hard per-minute and per-day caps. Example (check the Groq console's limits page for your current numbers; Groq changes them often): `openai/gpt-oss-120b` is 30 RPM, 1K RPD, **8K TPM**, 200K TPD. A one-hour video's transcript is ~10–12K tokens, which already exceeds 8K TPM in a single request.

Design rules that follow from this:

- **Swappable providers.** `config.py` has `LLM_PROVIDER` (`groq` | `anthropic`) and `TRANSCRIBE_MODE` (`groq` | `local`). Pipeline code calls `llm.py` / `transcribe.py` and never imports a provider SDK directly.
- **Chunk long transcripts.** Split into 10–15 minute windows (with ~30s overlap so a highlight on a boundary isn't lost), pick highlights per chunk, then merge: send each chunk with its real (absolute) timestamps so no offsetting is needed, drop overlapping/duplicate picks keeping the higher score, and take the top N.
- **Handle 429s.** On a rate-limit response, wait for the `retry-after` header (fall back to exponential backoff with jitter), retry a bounded number of times, then fail clearly. Log every wait.
- **Compress audio before Whisper.** Extract mono, low-bitrate audio (e.g. 16 kHz mono MP3 or Opus) with ffmpeg; the endpoint has a file-size limit (~25 MB on the free tier). If it's still too large, split into parts, transcribe each, and add each part's start offset to its word/segment timestamps.
- **Make limits config, not constants.** Chunk length, max retries and audio bitrate live in `config.py`.
- Tests mock both the LLM and the transcription client; never call Groq or Anthropic in tests.

---

## 4. Build phases

Give Claude Code one phase at a time, and finish each one with green tests and a manual check before starting the next.

### Phase 0 — Scaffold (½ day)
- `uv init`, deps, ruff/pytest config, `config.py`, `models.py`, `.env.example`, `CLAUDE.md`.
- ✅ Done when `uv run pytest` passes (empty) and `uv run clipforge --help` works.

### Phase 1 — Core CLI: ingest → transcribe → highlights → cut (1–2 days)
- Update `config.py` / `.env.example` for Groq: `GROQ_API_KEY`, `LLM_PROVIDER`, `LLM_MODEL`, `TRANSCRIBE_MODE`, `GROQ_WHISPER_MODEL`, chunk/retry settings. Add the `openai` dependency (`anthropic` and `faster-whisper` only needed for the non-default backends).
- `ingest.py`, `transcribe.py` (groq + local backends; compress/split audio; cache transcript.json), `llm.py` (provider switch + 429 retry), `highlights.py` + `prompts/highlights.md` (chunk → pick → merge), `cut.py`, `pipeline.py`, `cli.py`.
- The LLM returns JSON: `[{start, end, title, hook, score, reason}]`. Validate it with Pydantic, reject clips outside 20–75s, snap to sentence boundaries, and drop overlaps.
- ✅ Done when `clipforge run <youtube-url>` produces 5–10 horizontal mp4 clips that start and end cleanly.

### Phase 2 — Captions (1 day)
- `captions.py`: group words into 2–4-word chunks and highlight the active word (ASS `\k` tags or per-word events). Use a bold sans font, centred lower third, with an outline.
- ✅ Done when the captions sync with the speech and are readable on a phone.

### Phase 3 — Reframe to 9:16 (2–3 days, the hardest part)
- Sample ~5 fps, detect faces with YuNet (OpenCV), take the largest/most central face, smooth the x-centre (moving average + dead-zone so it doesn't jitter), and clamp to frame bounds.
- Start simple: **one static crop per clip** (median face x). Then upgrade to a smoothed moving crop.
- Fallback: no face → centre crop, or blurred-background letterbox.
- Pipeline order: cut → reframe → burn captions (captions go last, so they aren't cropped).
- ✅ Done when the speaker stays in frame on a 2-person podcast clip without jitter.

### Phase 4 — API + worker (1–2 days)
- SQLModel `Job(id, source, status, progress, error)`, `Clip(id, job_id, start, end, title, score, path)`.
- `POST /jobs` enqueues an RQ job, and the worker calls `pipeline.run(progress_cb=...)`.
- `PATCH /clips/{id}` with new start/end → re-render that clip only (reuses the cached transcript).
- ✅ Done when the jobs can be driven entirely through `/docs` (Swagger).

### Phase 5 — Vue frontend (2 days)
- Home: URL input + file upload. Job page: progress bar (poll every 2s) and a clip grid with `<video>` previews, score, title and a download button. Trim editor: ±0.5s nudges + re-render.
- ✅ Done when a non-technical friend can use it.

### Phase 6 — Ship it (1 day)
- docker-compose (api, worker, redis, web), README with a demo GIF + architecture diagram, and a short Loom/YouTube demo.
- Optional: deploy the API on a GPU-less VPS. With `TRANSCRIBE_MODE=groq` no GPU is needed at all; `local` with Whisper `small` is the offline fallback.

**Total: ~2 weeks part-time.**

---

## 5. Knowledge you'll need (learn as you go)

- **ffmpeg basics**: seeking, filters (`crop`, `scale`, `ass`), re-encode vs stream copy.
- **Whisper word timestamps**, and why they drift slightly (pad cuts by ~0.15s).
- **Prompting for structured output**: JSON schema in the prompt, Pydantic validation, retry on a bad parse. Open models are less reliable at JSON than Claude, so the retry path matters.
- **API rate limits**: RPM/TPM/RPD caps, `retry-after`, exponential backoff, and chunking work to fit a token budget.
- **Signal smoothing**: moving average / exponential smoothing for the crop path.
- **Background jobs**: why long tasks don't belong in request handlers, plus job status/progress patterns.
- **ASS subtitle format**: styles, `\k` karaoke tags.

---

## 6. Rules to keep it portfolio-quality

- Every stage is a pure function: input file(s) → output file(s) + a cached JSON. That makes it easy to test, easy to re-run, and easy to explain in interviews.
- Keep web code out of `clipforge/`. The core is a library, and the API and CLI are thin layers on top of it.
- Log each stage's duration, and put a "60-min video → clips in X min" number in the README.
- Use only videos you own or have permission to use in demos and tests.

---

## 7. First prompt to give Claude Code

> Read PLAN.md and CLAUDE.md. Do Phase 0 only: scaffold the project with uv, create config.py and models.py with the Pydantic models listed, set up pytest and ruff, and a typer CLI stub. Run the tests and `clipforge --help` to confirm. Don't start Phase 1.
