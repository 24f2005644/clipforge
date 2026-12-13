# ClipForge

AI video clipping pipeline: long video in → vertical, captioned short clips out.

See [PLAN.md](PLAN.md) for the architecture and build phases.

## Setup

```bash
uv sync
cp .env.example .env   # then add your ANTHROPIC_API_KEY
uv run clipforge --help
uv run pytest -q
```
