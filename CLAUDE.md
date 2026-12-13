# CLAUDE.md — ClipForge

AI video clipping pipeline: long video → vertical captioned short clips. The full plan and phases are in PLAN.md. Work on **one phase at a time** and stop when that phase's "Done when" check passes.

## Commands
- Install: `uv sync`
- Tests: `uv run pytest -q` (skip slow: `-m "not slow"`)
- Lint/format: `uv run ruff check . --fix && uv run ruff format .`
- CLI: `uv run clipforge run <url|file> --n 8 --max-len 60`
- API: `uv run uvicorn api.main:app --reload`
- Worker: `uv run rq worker clipforge`
- Frontend: `cd web && npm run dev`

## Architecture rules
- `clipforge/` is a pure library: no FastAPI, DB or RQ imports in it.
- Each stage takes file paths/models in and writes outputs plus a cached JSON under `data/jobs/<job_id>/`. Skip a stage if its output already exists, unless `--force`.
- All ffmpeg/ffprobe calls go through `clipforge/ffmpeg.py`. Never call subprocess with `shell=True`; always pass arg lists.
- LLM output must be validated with Pydantic models from `models.py`. On a parse failure, retry once with the error message, then fail clearly.
- Pipeline order: cut → reframe → captions (captions are burned in last).
- Config comes only from `clipforge/config.py` (pydantic-settings, `.env`). No hardcoded keys or paths.

## Conventions
- Python 3.11+, type hints everywhere, `pathlib.Path` for paths.
- Small functions; docstrings only where the why isn't obvious.
- Use `logging` (not print) in the library; the CLI may use `rich` for output.
- Tests use `tests/fixtures/sample_30s.mp4` and mock the LLM. Never call the real API in tests.
- Default encode: `libx264 -preset veryfast -crf 23`, `aac 128k`, `yuv420p`, `+faststart`.

## Checking your work
- After changing a stage, run its tests, then run that stage on the fixture and inspect the output with `ffprobe` and an extracted frame (`ffmpeg -ss 1 -i out.mp4 -frames:v 1 frame.png`).
- See `.claude/skills/ffmpeg-recipes` and `.claude/skills/pipeline-debug`.

## Don't
- Don't start the next phase unasked.
- Don't add dependencies outside PLAN.md's stack without saying why.
- Don't commit anything in `data/`, `.env` or model weights.
