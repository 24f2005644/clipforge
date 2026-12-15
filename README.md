# ClipForge

**Long video in → 5–10 vertical, captioned short clips out.**

Paste a YouTube link or upload a podcast. ClipForge transcribes it, has an LLM pick the most
self-contained, hook-first moments, cuts them on sentence boundaries, follows the speaker's face
into a 9:16 frame, and burns in word-by-word captions.

<!-- Demo: record one of YOUR OWN videos going through the app, then:
     ffmpeg -i demo.mp4 -vf "fps=12,scale=480:-1:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse" docs/demo.gif
     and replace this comment with: ![ClipForge demo](docs/demo.gif) -->

> **22-minute podcast → 5 finished vertical clips in 3.3 minutes**, CPU only (Windows PC, WSL)
> (transcribe 22s · pick highlights 36s · cut 22s · reframe 64s · captions 39s; download time excluded).

## Features

- **Any source**: YouTube and most video sites (yt-dlp), or upload a file.
- **Fast transcription**: Whisper Large V3 Turbo on Groq (free tier), or faster-whisper locally.
- **LLM highlight picking**: an open model on Groq (`gpt-oss-120b`) or Claude, chosen with one
  setting. Output is validated with Pydantic, with one retry on bad JSON.
- **Clean cuts**: clips snap to sentence boundaries, are 20–60s long and never overlap; cut
  padding stops at the neighbouring words.
- **Face-tracked 9:16 reframe**: camera-cut detection, per-shot speaker choice, a static crop when
  the speaker is still and a dead-zone + eased + speed-capped pan when they move (no jitter).
- **Captions**: 2–4 word chunks, the spoken word highlighted, bold outlined lower-third text.
- **Web app**: progress bar, clip grid best-first, download, and ±0.5s trim that re-renders just
  that clip.
- **Built for free-tier limits**: transcripts are chunked to fit tokens-per-minute caps, 429s wait
  for `retry-after`, audio is compressed and split before upload, and every stage is cached.

## Architecture

```mermaid
flowchart LR
    subgraph Browser
        UI[Vue 3 app]
    end
    subgraph Docker Compose
        NGX[nginx<br/>static files + /api proxy]
        API[FastAPI]
        RQ[(Redis)]
        W[RQ worker]
        DB[(SQLite)]
        FS[(data volume<br/>videos, clips, cache)]
    end
    GROQ[Groq API<br/>Whisper + LLM]

    UI --> NGX --> API
    API -- enqueue --> RQ --> W
    API <--> DB
    W --> DB
    W <--> FS
    API -- serve clips --> FS
    W --> GROQ
```

The worker runs the pipeline in `clipforge/`, a pure Python library with no web code that the
CLI also uses:

```mermaid
flowchart LR
    A[ingest<br/>yt-dlp / upload] --> B[transcribe<br/>Whisper, word timestamps]
    B --> C[highlights<br/>chunk → LLM → validate<br/>snap · filter · de-dup]
    C --> D[cut<br/>ffmpeg, frame-accurate]
    D --> E[reframe<br/>cuts · YuNet faces · crop path]
    E --> F[captions<br/>.ass word highlight → burn in]
```

Each stage writes its output and a JSON cache under `data/jobs/<job_id>/`, so re-running only
redoes what changed. Trimming a clip in the UI re-runs cut → reframe → captions for that clip
alone, reusing the cached transcript.

## Quick start (Docker)

```bash
cp .env.example .env          # set GROQ_API_KEY (free at https://console.groq.com)
docker compose up --build     # first build takes a few minutes
```

Open **http://localhost:8080**. The API docs are at http://localhost:8080/api/docs.
Set `WEB_PORT` in `.env` to use a different port.

## Local development

Needs Python 3.11+, [uv](https://docs.astral.sh/uv/), ffmpeg, Redis and Node 20+.

```bash
uv sync
cp .env.example .env                        # set GROQ_API_KEY

# CLI only
uv run clipforge run <youtube-url|video-file> --n 8 --max-len 60

# API + worker + web app in one command (Ctrl+C stops all of it)
./run.sh                                    # http://localhost:5173

# ...or the same in three terminals
uv run rq worker clipforge
uv run uvicorn api.main:app --reload        # http://localhost:8000/docs
cd web && npm install && npm run dev        # http://localhost:5173
```

If the API isn't on port 8000, put `API_URL=http://localhost:<port>` in `web/.env.local`.

### API

| Endpoint | What it does |
|---|---|
| `POST /jobs` | Queue a job for a video URL (`source`, optional `n`, `max_len`) |
| `POST /jobs/upload` | Upload a video file and queue a job |
| `GET /jobs`, `GET /jobs/{id}` | Job status, stage, progress (0–1) and its clips |
| `GET /clips/{id}/file` | Download the rendered vertical mp4 |
| `PATCH /clips/{id}` | Trim (`start`/`end` in source seconds); re-renders only that clip |
| `POST /clips/{id}/render` | Re-render a clip with current settings |
| `DELETE /jobs/{id}` | Delete a job, its clips and files (`?force=true` if still running) |
| `DELETE /clips/{id}` | Delete one clip and its files |
| `POST /jobs/cleanup` | Delete finished jobs older than `older_than_days`, plus leftover CLI folders and unused uploads of that age |
| `GET /storage` | Disk used by jobs, uploads and leftovers |
| `GET /health` | Database and Redis connectivity |

### Configuration

All settings live in `clipforge/config.py` and can be set in `.env`. The main ones:

| Setting | Values | Default |
|---|---|---|
| `LLM_PROVIDER` | `groq`, `anthropic` | `groq` (`openai/gpt-oss-120b`) |
| `TRANSCRIBE_MODE` | `groq`, `local` (faster-whisper) | `groq` (`whisper-large-v3-turbo`) |
| `NUM_CLIPS`, `MAX_CLIP_LEN` | clip count / max seconds | `8`, `60` |
| `CAPTION_FONT`, `CAPTION_HIGHLIGHT_COLOR` | caption style | `DejaVu Sans`, `#FFE600` |
| `REFRAME_FALLBACK` | `center`, `blur` (clips with no faces) | `center` |

Use `uv sync --extra anthropic` or `--extra local` for the non-default backends.

### Tests

```bash
uv run pytest -q              # ~1 min; the LLM and Groq are always mocked
uv run ruff check . && uv run ruff format --check .
cd web && npm run build       # type-check + build
```

CI runs all three on every push.

## Design notes

- **Provider-agnostic**: pipeline code calls `llm.py` / `transcribe.py`, never an SDK directly.
  Groq is OpenAI-compatible, so one SDK covers both chat and transcription.
- **Rate limits are a design input**: Groq's free tier allows 8K tokens per minute, less than one
  long transcript. Highlights are picked per 12-minute window (30s overlap) and merged.
- **Face detection**: OpenCV's YuNet instead of MediaPipe. MediaPipe's native library needs
  system GL (`libGLESv2`); YuNet needs nothing extra, handles profile faces, and takes ~6 ms per frame.
- **Captions go last**, onto the vertical clip, so cropping never cuts them off.

## Limitations

- English only for now (Whisper auto-detects; mixed-language audio transcribes poorly).
- In a wide two-person shot the crop follows the larger or more central face, not necessarily
  whoever is speaking (active-speaker detection would fix this).
- One worker processes jobs one at a time; each API job gets its own folder, so the same video
  submitted twice is downloaded and transcribed twice.

Use only videos you own or have permission to use.
