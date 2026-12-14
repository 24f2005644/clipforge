# ClipForge

AI video clipping pipeline: long video in → vertical, captioned short clips out.

See [PLAN.md](PLAN.md) for the architecture and build phases.

## Setup

Needs `ffmpeg` on PATH and a free [Groq](https://console.groq.com) API key.

```bash
uv sync                       # add --extra anthropic / --extra local for other backends
cp .env.example .env          # then set GROQ_API_KEY
uv run clipforge run <youtube-url|video-file> --n 8 --max-len 60
uv run pytest -q
```

Output goes to `data/jobs/<job_id>/` (`transcript.json`, `highlights.json`, `clips/NN_raw.mp4`).
Re-running the same source reuses cached stages; pass `--force` to redo them.

## API + worker

Needs Redis on `localhost:6379` (or set `REDIS_URL`).

```bash
uv run rq worker clipforge                 # terminal 1: runs pipeline jobs
uv run uvicorn api.main:app --reload       # terminal 2: then open http://localhost:8000/docs
```

| Endpoint | What it does |
|---|---|
| `POST /jobs` | Queue a job for a video URL (`source`, optional `n`, `max_len`) |
| `POST /jobs/upload` | Upload a video file and queue a job |
| `GET /jobs`, `GET /jobs/{id}` | Job status, stage, progress (0-1) and its clips |
| `GET /clips/{id}/file` | Download the rendered vertical mp4 |
| `PATCH /clips/{id}` | Trim (`start`/`end` in source seconds); re-renders only that clip |
| `POST /clips/{id}/render` | Re-render a clip with current settings |
| `GET /health` | Database and Redis connectivity |

Jobs and clips are stored in SQLite (`DATABASE_URL`, default `data/clipforge.db`).

## Web app

Vue 3 + Vite + TypeScript + Pinia + Tailwind, in `web/`. Needs Node 20+.

```bash
cd web
npm install
cp .env.example .env.local     # set API_URL if the API isn't on http://localhost:8000
npm run dev                    # http://localhost:5173
```

The dev server forwards `/api/*` to the FastAPI server, so no CORS setup is needed.
Paste a link or upload a file, watch the progress bar, then play, download or trim each clip
(±0.5s nudges; only that clip is re-rendered). `npm run build` type-checks and builds to `web/dist/`.

## Providers

| Setting | Values | Default |
|---|---|---|
| `LLM_PROVIDER` | `groq`, `anthropic` | `groq` (`openai/gpt-oss-120b`) |
| `TRANSCRIBE_MODE` | `groq`, `local` (faster-whisper) | `groq` (`whisper-large-v3-turbo`) |

Groq's free tier is rate-limited per minute and per day. ClipForge chunks long transcripts,
compresses/splits audio before upload, and waits on `retry-after` when it gets a 429.
