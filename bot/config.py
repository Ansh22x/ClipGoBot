from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
from typing import Optional
from urllib.parse import urlparse

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Application settings loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    bot_token: str = Field(..., alias="BOT_TOKEN")
    cookies_file: Optional[str] = Field(default=None, alias="COOKIES_FILE")
    proxy_url: Optional[str] = Field(default=None, alias="PROXY_URL")
    proxy_domains_raw: str = Field(
        default="pinterest.com,pin.it",
        alias="PROXY_DOMAINS",
    )
    yt_pot_provider_url: Optional[str] = Field(default=None, alias="YT_POT_PROVIDER_URL")
    tg_api_base_url: str = Field(
        default="https://api.telegram.org",
        validation_alias=AliasChoices("TG_API_BASE_URL", "LOCAL_BOT_API_URL"),
    )
    local_api_mode: bool = Field(default=False, alias="LOCAL_API_MODE")
    max_upload_mb: int = Field(default=50, ge=1, le=2000, alias="MAX_UPLOAD_MB")
    max_height: int = Field(default=720, ge=144, le=4320, alias="MAX_HEIGHT")
    use_aria2c: bool = Field(default=False, alias="USE_ARIA2C")
    shared_download_dir: bool = Field(default=False, alias="SHARED_DOWNLOAD_DIR")

    max_concurrency: int = Field(
        default=3,
        ge=1,
        le=20,
        validation_alias=AliasChoices("MAX_CONCURRENT_DOWNLOADS", "MAX_CONCURRENCY"),
    )
    rate_limit_seconds: float = Field(default=5.0, ge=0.0, alias="RATE_LIMIT_SECONDS")
    temp_dir: str = Field(
        default=str(BASE_DIR / "downloads"),
        validation_alias=AliasChoices("DOWNLOAD_DIR", "TEMP_DIR"),
    )
    ytdlp_auto_update_hours: int = Field(default=12, ge=1, alias="YTDLP_AUTO_UPDATE_HOURS")
    tiktok_impersonate: str = Field(default="chrome", alias="TIKTOK_IMPERSONATE")
    tiktok_fallback_api: Optional[str] = Field(default=None, alias="TIKTOK_FALLBACK_API")
    debug_save_pages: bool = Field(default=False, alias="DEBUG_SAVE_PAGES")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    admin_ids_raw: Optional[str] = Field(default=None, alias="ADMIN_IDS")

    @field_validator(
        "cookies_file",
        "proxy_url",
        "yt_pot_provider_url",
        "tiktok_fallback_api",
        "admin_ids_raw",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none(cls, value: object) -> Optional[str]:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped if stripped else None
        return value  # type: ignore[return-value]

    @field_validator("tg_api_base_url", mode="before")
    @classmethod
    def _default_api_url(cls, value: object) -> str:
        if isinstance(value, str) and value.strip():
            return value.strip().rstrip("/")
        return "https://api.telegram.org"

    @property
    def use_custom_api_server(self) -> bool:
        return self.local_api_mode or self.tg_api_base_url.rstrip("/") != "https://api.telegram.org"

    @property
    def admin_ids(self) -> list[int]:
        if not self.admin_ids_raw:
            return []
        ids: list[int] = []
        for part in self.admin_ids_raw.split(","):
            part = part.strip()
            if part.lstrip("-").isdigit():
                ids.append(int(part))
        return ids

    @property
    def proxy_domains(self) -> list[str]:
        return [d.strip().lower().lstrip(".") for d in self.proxy_domains_raw.split(",") if d.strip()]

    def proxy_for_url(self, url: str) -> Optional[str]:
        """Return PROXY_URL only if the URL's host matches PROXY_DOMAINS."""
        if not self.proxy_url:
            return None
        host = (urlparse(url).hostname or "").lower().strip(".")
        if not host:
            return None
        domains = self.proxy_domains
        for d in domains:
            if host == d or host.endswith(f".{d}"):
                return self.proxy_url
        if "pinterest.com" in domains and re.match(r"^(?:[a-z0-9-]+\.)*pinterest\.[a-z]{2,}(?:\.[a-z]{2,})?$", host):
            return self.proxy_url
        return None

    @property
    def max_upload_bytes(self) -> int:
        """Upload size limit in bytes (default 50 MB for official API, up to 2000 MB for local server)."""
        return self.max_upload_mb * 1024 * 1024

    @property
    def resolved_download_dir(self) -> Path:
        path = Path(self.temp_dir)
        if not path.is_absolute():
            path = BASE_DIR / path
        return path.resolve()

    @property
    def resolved_cookies_path(self) -> Optional[Path]:
        candidates: list[Path] = []
        if self.cookies_file:
            p = Path(self.cookies_file)
            candidates.append(p if p.is_absolute() else BASE_DIR / p)
        else:
            candidates.extend([BASE_DIR / "cookies.txt", BASE_DIR / "data" / "cookies.txt"])

        for path in candidates:
            if path.is_file() and path.stat().st_size > 0:
                return path.resolve()
        return None

    def cookies_for_platform(self, platform: str) -> Optional[Path]:
        """Prefer per-site cookies/<platform>.txt if present, else fall back to resolved_cookies_path."""
        per_site = BASE_DIR / "cookies" / f"{platform.lower()}.txt"
        if per_site.is_file() and per_site.stat().st_size > 0:
            return per_site.resolve()
        return self.resolved_cookies_path


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
