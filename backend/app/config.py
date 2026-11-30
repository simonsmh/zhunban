from __future__ import annotations

from functools import lru_cache
from typing import List

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "短线台 · A股短线打板监控系统"
    environment: str = "development"
    database_url: str = "sqlite+aiosqlite:///./zhunban.db"

    # Web Push (VAPID)
    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = "mailto:alerts@zhunban.local"

    # CORS
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Polling intervals (seconds)
    market_poll_seconds: int = 5
    watchlist_poll_seconds: int = 2
    news_poll_seconds: int = 60

    # Account defaults
    default_account_capital: float = 200000.0
    enable_live_upstream: bool = True

    @property
    def async_database_url(self) -> str:
        url = self.database_url.strip()
        if url.startswith("postgres://"):
            return url.replace("postgres://", "postgresql+asyncpg://", 1)
        if url.startswith("postgresql://") and "+asyncpg" not in url:
            return url.replace("postgresql://", "postgresql+asyncpg://", 1)
        return url

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
