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

## Providers

| Setting | Values | Default |
|---|---|---|
| `LLM_PROVIDER` | `groq`, `anthropic` | `groq` (`openai/gpt-oss-120b`) |
| `TRANSCRIBE_MODE` | `groq`, `local` (faster-whisper) | `groq` (`whisper-large-v3-turbo`) |

Groq's free tier is rate-limited per minute and per day. ClipForge chunks long transcripts,
compresses/splits audio before upload, and waits on `retry-after` when it gets a 429.
