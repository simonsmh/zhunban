from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def _read_fuyao_key() -> str:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    path = base / "hithink-finance" / "credentials.env"
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "HITHINK_FINANCE_API_KEY":
                return value.strip()
    except (OSError, UnicodeError):
        pass
    return ""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "准板 · 长短期策略工作台"
    environment: str = "development"
    database_url: str = Field(default="sqlite+aiosqlite:///./zhunban.db", repr=False)
    redis_url: str = Field(default="", repr=False)

    # Web Push (VAPID)
    vapid_public_key: str = ""
    vapid_private_key: str = Field(default="", repr=False)
    vapid_subject: str = "mailto:alerts@zhunban.local"

    # Only SHA-256 digests of high-entropy access tokens belong in this JSON.
    strategy_access: SecretStr = SecretStr("[]")
    auction_audit_token_sha256: SecretStr = SecretStr("")
    external_push_enabled: bool = False
    webhook_hosts: str = ""
    allow_public_market: bool = True

    # CORS
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Polling intervals (seconds)
    market_poll_seconds: int = 5
    watchlist_poll_seconds: int = 2
    news_poll_seconds: int = 30

    # Account defaults
    default_account_capital: float = 200000.0
    enable_live_upstream: bool = True
    data_products_shadow: bool = False  # Compare already-produced public data in memory.
    hithink_finance_api_key: SecretStr = Field(default_factory=_read_fuyao_key)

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
