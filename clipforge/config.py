"""Application settings, loaded from the environment and `.env`.

This is the only place configuration is read; everything else imports `get_settings()`.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- Providers ---------------------------------------------------------
    llm_provider: Literal["groq", "anthropic"] = "groq"
    transcribe_mode: Literal["groq", "local"] = "groq"

    groq_api_key: SecretStr | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_whisper_model: str = "whisper-large-v3-turbo"

    anthropic_api_key: SecretStr | None = None

    # Model used for highlight picking. Empty -> provider default.
    llm_model: str = ""
    llm_temperature: float = Field(default=0.3, ge=0, le=2)
    llm_max_tokens: int = Field(default=4096, gt=0)

    # --- Rate-limit handling (Groq free tier) ------------------------------
    llm_max_retries: int = Field(default=5, ge=0)
    llm_backoff_base: float = Field(default=2.0, gt=0, description="Seconds; doubles each retry")
    llm_backoff_max: float = Field(default=90.0, gt=0)

    # Transcript chunking for highlight picking.
    chunk_minutes: float = Field(default=12.0, gt=0)
    chunk_overlap_seconds: float = Field(default=30.0, ge=0)

    # Audio sent to the transcription API.
    audio_bitrate: str = "32k"
    audio_max_mb: float = Field(default=24.0, gt=0, description="Split audio above this size")

    # --- Local transcription ------------------------------------------------
    whisper_model: str = "small"
    whisper_device: Literal["cpu", "cuda", "auto"] = "cpu"

    # --- Paths ---------------------------------------------------------------
    data_dir: Path = Path("data")
    models_dir: Path = Path("models")  # downloaded model files (git-ignored)

    # --- Clip selection defaults (overridable from the CLI) -----------------
    num_clips: int = Field(default=8, ge=1, le=20)
    min_clip_len: float = Field(default=20.0, gt=0)
    max_clip_len: float = Field(default=60.0, gt=0)
    # Pad cuts because Whisper word timestamps drift slightly.
    cut_padding: float = Field(default=0.15, ge=0)

    # --- Captions -------------------------------------------------------------
    captions_enabled: bool = True
    caption_font: str = "DejaVu Sans"  # any fontconfig family; bold is applied
    caption_max_words: int = Field(default=4, ge=1, le=8)
    caption_uppercase: bool = True
    caption_text_color: str = Field(default="#FFFFFF", pattern=r"^#[0-9A-Fa-f]{6}$")
    caption_highlight_color: str = Field(default="#FFE600", pattern=r"^#[0-9A-Fa-f]{6}$")

    # --- Reframe to 9:16 ------------------------------------------------------
    reframe_enabled: bool = True
    output_width: int = Field(default=1080, gt=0)
    output_height: int = Field(default=1920, gt=0)
    reframe_sample_fps: float = Field(default=5.0, gt=0)
    reframe_min_face_confidence: float = Field(default=0.6, ge=0, le=1)
    # Visual-change score above which (and well above its neighbours) a frame is a camera cut.
    # Measured on podcast footage: cuts score 0.15-1.0, motion within a shot stays < 0.05.
    reframe_cut_threshold: float = Field(default=0.10, gt=0)
    # As fractions of the crop width:
    reframe_static_spread: float = Field(default=0.2, ge=0)  # face moves less -> static crop
    reframe_deadzone: float = Field(default=0.12, ge=0)  # ignore head movement within this
    reframe_max_speed: float = Field(default=0.6, gt=0)  # max pan per second
    reframe_smoothing: float = Field(default=0.25, gt=0, le=1)  # easing per sample
    # Clip with no faces at all: centre crop, or the whole frame over a blurred background.
    reframe_fallback: Literal["center", "blur"] = "center"

    # --- API / worker (used by api/, never imported by the library itself) ------
    database_url: str = "sqlite:///data/clipforge.db"
    redis_url: str = "redis://localhost:6379/0"
    queue_name: str = "clipforge"
    job_timeout: str = "2h"  # RQ timeout for one pipeline run
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    upload_max_mb: int = Field(default=2048, gt=0)

    @property
    def resolved_llm_model(self) -> str:
        if self.llm_model:
            return self.llm_model
        return {"groq": "openai/gpt-oss-120b", "anthropic": "claude-sonnet-5-5"}[self.llm_provider]

    @property
    def jobs_dir(self) -> Path:
        return self.data_dir / "jobs"

    def job_dir(self, job_id: str) -> Path:
        return self.jobs_dir / job_id


@lru_cache
def get_settings() -> Settings:
    return Settings()
