from __future__ import annotations

from datetime import date, datetime
from unittest.mock import AsyncMock, patch

import pytest

from app.engine.rules import RuleEngine
from app.services.market_data import (
    BREADTH_CACHE_KEY,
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
            "app.services.market_data.fetch_intraday_minute_bars",
            new=AsyncMock(return_value=None),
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
            "app.services.market_data.fetch_intraday_minute_bars",
            new=AsyncMock(return_value=None),
        ),
    ):
        snap = await svc.refresh_market_snapshot()
    assert snap.broken_rate == 13.7
    assert not [c for c in shared.set_calls if c[0] == POOLS_CACHE_KEY]


def _indices_payload_no_breadth() -> dict:
    payload = _indices_payload()
    for key in ("up_count", "down_count", "flat_count"):
        payload.pop(key)
    return payload


@pytest.mark.asyncio
async def test_after_close_live_breadth_written_to_redis() -> None:
    """取到涨跌家数就写 Redis：收盘后 TTL 12 小时，键按交易日分."""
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
            "app.services.market_data.fetch_intraday_minute_bars",
            new=AsyncMock(return_value=None),
        ),
    ):
        snap = await svc.refresh_market_snapshot()
    assert snap.up_count == 4604
    assert snap.down_count == 522
    assert (f"{BREADTH_CACHE_KEY}:2026-11-30", 43200) in shared.set_calls
    assert shared.store[f"{BREADTH_CACHE_KEY}:2026-11-30"]["up_count"] == 4604


@pytest.mark.asyncio
async def test_breadth_falls_back_to_redis_cache_when_live_missing() -> None:
    """东财没给宽度、选股宝也取不到时，用当日 Redis 缓存值兜底，情绪温度不归零."""
    svc = MarketDataService(RuleEngine())
    svc._pools_cache = _pools_payload()
    svc._pools_cache_date = date(2026, 11, 30)
    shared = _FakeSharedCache(
        seed={f"{BREADTH_CACHE_KEY}:2026-11-30": {"up_count": 4604, "down_count": 522, "flat_count": 100}}
    )
    svc.shared_chart_cache = shared
    with (
        patch("app.services.market_data.datetime", _FixedDatetime),
        patch(
            "app.services.market_data.fetch_eastmoney_indices_and_breadth",
            new=AsyncMock(return_value=_indices_payload_no_breadth()),
        ),
        patch(
            "app.services.market_data.fetch_market_breadth_xuangubao",
            new=AsyncMock(return_value=None),
        ),
        patch(
            "app.services.market_data.fetch_live_pools_bundle",
            new=AsyncMock(side_effect=AssertionError("pools must come from cache")),
        ),
        patch(
            "app.services.market_data.fetch_intraday_minute_bars",
            new=AsyncMock(return_value=None),
        ),
    ):
        snap = await svc.refresh_market_snapshot()
    assert snap.up_count == 4604
    assert snap.down_count == 522
    assert snap.flat_count == 100
    assert snap.emotion_temp is not None


@pytest.mark.asyncio
async def test_breadth_stays_none_without_live_or_cache() -> None:
    """实时和缓存都没有宽度时仍为 None，不崩."""
    svc = MarketDataService(RuleEngine())
    svc._pools_cache = _pools_payload()
    svc._pools_cache_date = date(2026, 11, 30)
    shared = _FakeSharedCache()
    svc.shared_chart_cache = shared
    with (
        patch("app.services.market_data.datetime", _FixedDatetime),
        patch(
            "app.services.market_data.fetch_eastmoney_indices_and_breadth",
            new=AsyncMock(return_value=_indices_payload_no_breadth()),
        ),
        patch(
            "app.services.market_data.fetch_market_breadth_xuangubao",
            new=AsyncMock(return_value=None),
        ),
        patch(
            "app.services.market_data.fetch_live_pools_bundle",
            new=AsyncMock(side_effect=AssertionError("pools must come from cache")),
        ),
        patch(
            "app.services.market_data.fetch_intraday_minute_bars",
            new=AsyncMock(return_value=None),
        ),
    ):
        snap = await svc.refresh_market_snapshot()
    assert snap.up_count is None
    assert snap.down_count is None
    assert snap.emotion_temp is None


def _incomplete_pools_payload() -> dict:
    payload = _pools_payload()
    payload["limit_down_count"] = None
    return payload


@pytest.mark.asyncio
async def test_incomplete_pools_not_cached_after_close() -> None:
    """收盘后拉到缺跌停家数的池子：本轮快照如实为 None，但不进进程内缓存、
    不写 Redis，下轮重试拉到完整的就恢复——坏值不能被冻住."""
    svc = MarketDataService(RuleEngine())
    shared = _FakeSharedCache()
    svc.shared_chart_cache = shared
    pools_mock = AsyncMock(side_effect=[_incomplete_pools_payload(), _pools_payload()])
    with (
        patch("app.services.market_data.datetime", _FixedDatetime),
        patch(
            "app.services.market_data.fetch_eastmoney_indices_and_breadth",
            new=AsyncMock(return_value=_indices_payload()),
        ),
        patch("app.services.market_data.fetch_live_pools_bundle", new=pools_mock),
        patch(
            "app.services.market_data.fetch_intraday_minute_bars",
            new=AsyncMock(return_value=None),
        ),
    ):
        snap_bad = await svc.refresh_market_snapshot()
        assert snap_bad.limit_down_count is None
        assert snap_bad.emotion_temp is None
        assert svc._pools_cache is None
        assert not [c for c in shared.set_calls if c[0] == POOLS_CACHE_KEY]

        snap_good = await svc.refresh_market_snapshot()
    assert snap_good.limit_down_count == 0
    assert snap_good.emotion_temp is not None
    assert svc._pools_cache is not None
    assert (POOLS_CACHE_KEY, 3600) in shared.set_calls


@pytest.mark.asyncio
async def test_incomplete_redis_pools_treated_as_miss() -> None:
    """Redis 里是不完整的池子（坏键）：视为 miss，现拉完整的覆盖写回."""
    svc = MarketDataService(RuleEngine())
    shared = _FakeSharedCache(seed={POOLS_CACHE_KEY: _incomplete_pools_payload()})
    svc.shared_chart_cache = shared
    pools_mock = AsyncMock(return_value=_pools_payload())
    with (
        patch("app.services.market_data.datetime", _FixedDatetime),
        patch(
            "app.services.market_data.fetch_eastmoney_indices_and_breadth",
            new=AsyncMock(return_value=_indices_payload()),
        ),
        patch("app.services.market_data.fetch_live_pools_bundle", new=pools_mock),
        patch(
            "app.services.market_data.fetch_intraday_minute_bars",
            new=AsyncMock(return_value=None),
        ),
    ):
        snap = await svc.refresh_market_snapshot()
    assert pools_mock.call_count == 1
    assert snap.limit_down_count == 0
    assert snap.emotion_temp is not None
    assert shared.store[POOLS_CACHE_KEY]["limit_down_count"] == 0


@pytest.mark.asyncio
async def test_warmup_runs_after_shared_cache_assigned(monkeypatch: pytest.MonkeyPatch) -> None:
    """启动预热必须在 Redis 缓存挂好之后跑，否则读不到 Redis 里的池子、也写不进宽度."""
    import asyncio

    import app.main as main_mod

    order: list[str] = []
    warmup_started = asyncio.Event()
    complete_warmup = asyncio.Event()

    class _FakeCache:
        def __init__(self, url: str) -> None:
            order.append("cache_assigned")

        async def close(self) -> None:
            return None

    class _FakeService:
        scenario = "live_feed"
        shared_chart_cache = None

        async def refresh_market_snapshot(self):
            order.append("warmup")
            assert self.shared_chart_cache is not None, "warmup ran before cache was assigned"
            warmup_started.set()
            await complete_warmup.wait()

        async def refresh_live_orderbooks(self, codes):
            return {}

    class _FakeScalars:
        def all(self):
            return []

    class _FakeResult:
        def scalars(self):
            return _FakeScalars()

    class _FakeSession:
        async def execute(self, stmt):
            return _FakeResult()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class _FakeSessionLocal:
        def __call__(self):
            return _FakeSession()

    class _FakeScheduler:
        def add_job(self, *args, **kwargs):
            return None

        def start(self):
            return None

        def shutdown(self, wait=False):
            return None

    class _FakeSettings:
        redis_url = "redis://localhost:6379/0"
        market_poll_seconds = 5
        watchlist_poll_seconds = 2
        news_poll_seconds = 60

    fake_push = type("P", (), {"start": lambda self: None, "stop": AsyncMock()})()
    monkeypatch.setattr(main_mod, "get_settings", lambda: _FakeSettings())
    monkeypatch.setattr(main_mod, "init_db", AsyncMock())
    monkeypatch.setattr(main_mod, "seed_demo_data_if_empty", AsyncMock())
    monkeypatch.setattr(main_mod, "push_service", fake_push)
    monkeypatch.setattr(main_mod, "market_service", _FakeService())
    monkeypatch.setattr(main_mod, "SharedChartCache", _FakeCache)
    monkeypatch.setattr(main_mod, "AsyncIOScheduler", _FakeScheduler)
    monkeypatch.setattr(main_mod, "AsyncSessionLocal", _FakeSessionLocal())

    async with main_mod.lifespan(object()):
        await asyncio.wait_for(warmup_started.wait(), timeout=1)
        assert order == ["cache_assigned", "warmup"]
        # A stalled upstream does not delay application readiness or shutdown.
        assert not complete_warmup.is_set()
