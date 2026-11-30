from __future__ import annotations

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from .env and environment variables."""

    gemini_api_key: str = ""
    data_dir: Path = Path("./data")
    app_host: str = "127.0.0.1"
    app_port: int = 8000

    # Ordered fallback list for free-tier resilience against 503/429 spikes
    gemini_models: list[str] = [
        "gemini-3.8-flash",
        "gemini-3-flash-preview",
        "gemini-3.5-flash-lite",
        "gemini-flash-lite-latest",
        "gemini-3.7-flash",
        "gemini-3.6-flash",
    ]

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "coach.db"

    @property
    def garmin_tokens_dir(self) -> Path:
        return self.data_dir / "garmin_tokens"


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)
settings.garmin_tokens_dir.mkdir(parents=True, exist_ok=True)
