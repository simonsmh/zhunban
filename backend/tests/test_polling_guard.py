from __future__ import annotations

from datetime import date, datetime
from unittest.mock import AsyncMock, patch

import pytest

from app.engine.rules import RuleEngine
from app.services.market_data import (
    MARKET_TIMEZONE,
    POOLS_CACHE_KEY,
    MarketDataService,
    poll_mode_for,
)


def _pools_payload() -> dict:
    return {
        "trade_date": "2026-11-30",
        "seal_rate": 86.3,
        "broken_rate": 13.7,
        "limit_up_count": 226,
        "limit_down_count": 0,
        "broken_board_count": 34,
        "max_streak": 5,
        "streak_2plus_count": 146,
        "yesterday_lu_avg_pct": 8.88,
        "yesterday_lu_big_loss_ratio": 0.0,
        "big_loss_count": 0,
        "top_sector": "通用设备",
        "top_sector_count": 22,
        "ladder": [],
        "sectors": [],
        "pool_by_code": {},
    }


def _indices_payload() -> dict:
    return {
        "indices": [
            {"code": "000001", "name": "上证指数", "price": 3674.49, "pct_change": 1.88, "change": 68.0},
            {"code": "399001", "name": "深证成指", "price": 12000.0, "pct_change": 1.0, "change": 120.0},
            {"code": "399006", "name": "创业板指", "price": 2800.0, "pct_change": 0.5, "change": 14.0},
        ],
        "turnover_trillion": 2.32,
        "up_count": 4604,
        "down_count": 522,
        "flat_count": 100,
        "source": "eastmoney_live",
    }


class _FakeSharedCache:
    """Stand-in for SharedChartCache.get_json/set_json."""

    def __init__(self, seed: dict[str, dict] | None = None) -> None:
        self.store = dict(seed or {})
        self.set_calls: list[tuple[str, int]] = []

    async def get_json(self, key: str):
        return self.store.get(key)

    async def set_json(self, key: str, payload: dict, ttl: int) -> None:
        self.store[key] = payload
        self.set_calls.append((key, ttl))


class _FixedDatetime(datetime):
    """Monday 2026-11-30 21:10 CST: after close, so the pools cache path applies."""

    @classmethod
    def now(cls, tz=None):  # type: ignore[override]
        return datetime(2026, 11, 30, 21, 10, tzinfo=MARKET_TIMEZONE)


@pytest.fixture(autouse=True)
def _no_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # 沙箱的 no_proxy 含 httpx 解析不了的 IPv6 写法；清掉只影响本文件用例。
    for var in (
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
    ):
        monkeypatch.delenv(var, raising=False)


@pytest.mark.parametrize(
    "ts, want",
    [
        ("2026-11-30 09:14", "slow"),
        ("2026-11-30 09:15", "fast"),
        ("2026-11-30 12:00", "fast"),
        ("2026-11-30 15:04", "fast"),
        ("2026-11-30 15:05", "slow"),
        ("2026-11-30 21:10", "slow"),
        ("2026-11-28 10:00", "off"),
        ("2026-11-29 10:00", "off"),
        ("2026-11-27 10:00", "fast"),
    ],
)
def test_poll_mode_for(ts: str, want: str) -> None:
    now = datetime.strptime(ts, "%Y-%m-%d %H:%M").replace(tzinfo=MARKET_TIMEZONE)
    assert poll_mode_for(now) == want


@pytest.mark.asyncio
async def test_after_close_memory_pools_written_back_to_redis() -> None:
    svc = MarketDataService(RuleEngine())
    svc._pools_cache = _pools_payload()
    svc._pools_cache_date = date(2026, 11, 30)
    shared = _FakeSharedCache()
    svc.shared_chart_cache = shared
    with (
        patch("app.services.market_data.datetime", _FixedDatetime),
        patch(
            "app.services.market_data.fetch_eastmoney_indices_and_breadth",
            new=AsyncMock(return_value=_indices_payload()),
        ),
        patch(
            "app.services.market_data.fetch_live_pools_bundle",
            new=AsyncMock(side_effect=AssertionError("pools must come from cache")),
        ),
        patch(
            "app.services.market_data.fetch_live_intraday_series",
            new=AsyncMock(return_value=[]),
        ),
    ):
        snap = await svc.refresh_market_snapshot()
    assert snap.broken_rate == 13.7
    assert snap.emotion_temp is not None
    assert (POOLS_CACHE_KEY, 3600) in shared.set_calls


@pytest.mark.asyncio
async def test_redis_pools_hit_is_not_rewritten() -> None:
    svc = MarketDataService(RuleEngine())
    shared = _FakeSharedCache(seed={POOLS_CACHE_KEY: _pools_payload()})
    svc.shared_chart_cache = shared
    with (
        patch("app.services.market_data.datetime", _FixedDatetime),
        patch(
            "app.services.market_data.fetch_eastmoney_indices_and_breadth",
            new=AsyncMock(return_value=_indices_payload()),
        ),
        patch(
            "app.services.market_data.fetch_live_pools_bundle",
            new=AsyncMock(side_effect=AssertionError("pools must come from cache")),
        ),
        patch(
            "app.services.market_data.fetch_live_intraday_series",
            new=AsyncMock(return_value=[]),
        ),
    ):
        snap = await svc.refresh_market_snapshot()
    assert snap.broken_rate == 13.7
    assert not [c for c in shared.set_calls if c[0] == POOLS_CACHE_KEY]
