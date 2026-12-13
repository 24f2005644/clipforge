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

    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = "claude-sonnet-5-5"

    whisper_model: str = "small"
    whisper_device: Literal["cpu", "cuda", "auto"] = "cpu"

    data_dir: Path = Path("data")

    # Clip selection defaults (overridable from the CLI).
    num_clips: int = Field(default=8, ge=1, le=20)
    min_clip_len: float = Field(default=20.0, gt=0)
    max_clip_len: float = Field(default=60.0, gt=0)

    @property
    def jobs_dir(self) -> Path:
        return self.data_dir / "jobs"

    def job_dir(self, job_id: str) -> Path:
        return self.jobs_dir / job_id


@lru_cache
def get_settings() -> Settings:
    return Settings()
