# One image for both the API and the RQ worker (the compose file picks the command).
FROM python:3.12-slim

# ffmpeg for all video work; DejaVu for the default caption font.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/app/data \
    MODELS_DIR=/app/models \
    DATABASE_URL=sqlite:////app/data/clipforge.db

WORKDIR /app

# Dependencies first, so code changes don't reinstall them.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY clipforge ./clipforge
COPY api ./api
RUN uv sync --frozen --no-dev

# Bake the face model into the image (checksum-verified), so containers never download it.
RUN python -c "from pathlib import Path; from clipforge.reframe import ensure_face_model; ensure_face_model(Path('/app/models'))"

RUN useradd --create-home --uid 1000 clipforge \
    && mkdir -p /app/data \
    && chown -R clipforge /app/data
USER clipforge

EXPOSE 8000
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000", "--root-path", "/api"]
