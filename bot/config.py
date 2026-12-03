from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    bot_token: str = Field(..., alias="BOT_TOKEN")
    cookies_file: Optional[str] = Field(default=None, alias="COOKIES_FILE")
    proxy_url: Optional[str] = Field(default=None, alias="PROXY_URL")
    yt_pot_provider_url: Optional[str] = Field(default=None, alias="YT_POT_PROVIDER_URL")
    local_bot_api_url: Optional[str] = Field(default=None, alias="LOCAL_BOT_API_URL")

    max_concurrency: int = Field(default=3, ge=1, le=20, alias="MAX_CONCURRENCY")
    rate_limit_seconds: float = Field(default=5.0, ge=0.0, alias="RATE_LIMIT_SECONDS")
    temp_dir: str = Field(default="downloads", alias="TEMP_DIR")
    ytdlp_auto_update_hours: int = Field(default=12, ge=1, alias="YTDLP_AUTO_UPDATE_HOURS")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    @field_validator("cookies_file", "proxy_url", "yt_pot_provider_url", "local_bot_api_url", mode="before")
    @classmethod
    def _empty_str_to_none(cls, value: object) -> Optional[str]:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped if stripped else None
        return value  # type: ignore[return-value]

    @property
    def max_upload_bytes(self) -> int:
        """50 MB for standard Telegram Bot API, 2000 MB when using local Bot API server."""
        limit_mb = 2000 if self.local_bot_api_url else 50
        return limit_mb * 1024 * 1024

    @property
    def resolved_cookies_path(self) -> Optional[Path]:
        if not self.cookies_file:
            return None
        path = Path(self.cookies_file)
        return path if path.is_file() and path.stat().st_size > 0 else None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
