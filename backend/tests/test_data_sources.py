from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI, HTTPException
import httpx
import pytest

from app.api import routes
from app.api.schemas import PositionCreate
from app.config import Settings
from app.engine.rules import RuleEngine
from app.services import adapters, fuyao, market_data
from app.services.data_sources import (
    Clock, Observation, PinnedEdition, Provider, ProviderQuota, SHANGHAI, Status, closed_session, recent_event,
)
from app.services.market_breadth import BreadthSample, CACHE_KEY, LiveBreadth, choose

NOW = datetime(2026, 12, 17, 10, 4, 15, tzinfo=SHANGHAI)


def aggregate(stamp=NOW, **more):
    return {"up_count": 3400, "down_count": 1800, "flat_count": 0,
            "observed_at": stamp.isoformat(), "newest_at": stamp.isoformat(), **more}


def row(code, stamp=NOW, **more):
    return {"f12": code, "f124": int(stamp.timestamp()), "f104": 1300, "f105": 850, "f106": 0,
            "f2": 100.25, **more}


@pytest.mark.parametrize(("rows", "want"), [
    ([row("000001", f104=0, f106="-"), row("399001")], Status.FRESH),
    ([row("000001")], Status.INVALID),
    ([row("000001"), row("399001", f104=0, f105=0, f106=0)], Status.INVALID),
    ([row("000001"), row("399001", f104="-")], Status.INVALID),
    ([row("000001"), row("399001", f124="-")], Status.UNVERIFIED),
    ([row("000001"), row("399001", NOW - timedelta(days=1))], Status.INVALID),
    ([row("000001"), row("399001", NOW + timedelta(seconds=2))], Status.INVALID),
])
@pytest.mark.asyncio
async def test_eastmoney_requires_two_independent_timed_market_rows(rows, want):
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"data": {"diff": rows}})
    )) as client:
        raw, status = await adapters.fetch_eastmoney_breadth(client)
        sample, final = BreadthSample.aggregate(raw, Provider.EASTMONEY, NOW) if status == Status.FRESH else (None, status)
    assert final == want
    if final == Status.FRESH:
        assert sample.flat is None and sample.up == 1300  # one numeric zero, missing flat isn't zero
        assert sample.scope == "sh_sz"


@pytest.mark.parametrize(("stamp", "status"), [
    (NOW, Status.FRESH), (NOW - timedelta(seconds=91), Status.STALE),
    (NOW - timedelta(days=1), Status.WRONG_SESSION),
    (NOW + timedelta(seconds=1), Status.INVALID),
])
def test_width_remains_one_dated_sample(stamp, status):
    source, actual = BreadthSample.aggregate(aggregate(stamp, up_count=0), Provider.XUANGUBAO, NOW)
    assert actual == status
    if status == Status.FRESH:
        assert source.up == 0 and source.flat == 0
        assert source.scope == "provider_a"
        risk, display = choose(NOW.date(), NOW, source, None)
        assert risk is display is source
        assert source.live_status(NOW + timedelta(seconds=91), NOW.date()) == Status.STALE
    assert BreadthSample.cached({"up_count": 3400, "down_count": 1800}) is None


@pytest.mark.asyncio
async def test_fallback_single_flight_quota_and_no_legacy_cache_promotions():
    shared = SimpleNamespace(get_json=AsyncMock(return_value={"up_count": 9999, "down_count": 1}),
                             set_json=AsyncMock())
    east = AsyncMock(return_value=(None, Status.THROTTLED))
    xgb = AsyncMock(return_value=(aggregate(up_count=0, flat_count=None), Status.FRESH))
    feed = LiveBreadth()
    import asyncio
    loaders = {Provider.EASTMONEY: east, Provider.XUANGUBAO: xgb}
    await asyncio.gather(*(feed.refresh(NOW, shared, loaders, received_clock=lambda: NOW) for _ in range(12)))
    east.assert_awaited_once()
    xgb.assert_awaited_once()
    shared.get_json.assert_awaited_once_with(f"{CACHE_KEY}:{NOW.date()}")
    assert shared.set_json.await_count == 1
    assert feed.latest.up == 0 and feed.latest.flat is None
    assert feed.health(NOW.date())["eastmoney"]["status"] == "throttled"
    assert feed.health(NOW.date())["xuangubao"]["status"] == "fresh"


@pytest.mark.asyncio
async def test_fresh_redis_value_can_cover_outage_but_same_bytes_expire():
    point, _ = BreadthSample.aggregate(aggregate(), Provider.EASTMONEY, NOW)
    shared = SimpleNamespace(get_json=AsyncMock(return_value=point.stored()), set_json=AsyncMock())
    feed = LiveBreadth()
    loads = {p: AsyncMock(return_value=(None, Status.UNAVAILABLE)) for p in (Provider.EASTMONEY, Provider.XUANGUBAO)}
    await feed.refresh(NOW, shared, loads, received_clock=lambda: NOW)
    assert choose(NOW.date(), NOW, feed.latest, None) == (point, point)
    assert choose(NOW.date(), NOW + timedelta(seconds=91), feed.latest, None) == (None, point)
    shared.set_json.assert_not_awaited()


def snapshot(*, observed=NOW, broken=10.0, input_=None):
    return market_data.MarketOverviewSnapshot(
        trade_date=NOW.date().isoformat(), updated_at="10:04:15", observed_at=observed.isoformat(),
        freshness_tag="盘中实时", data_source="fuyao_index", data_source_label="扶摇指数",
        is_snapshot_delayed=False, scenario="live_feed", broken_rate=broken, limit_down_count=0,
        seal_rate=90.0, max_streak=4, streak_2plus_count=14, yesterday_lu_avg_pct=2.5, big_loss_count=0,
        yesterday_lu_sample={"day": "2026-12-16", "total": 2, "required": 2, "received": 2,
                             "oldest": observed.isoformat()},
        yesterday_lu_big_loss_ratio=0, up_count=3400, down_count=1800, flat_count=0,
        breadth_input=input_, emotion_temp=62.0,
    )


@pytest.mark.asyncio
async def test_actual_anonymous_overview_and_risk_share_expiring_observation(monkeypatch):
    clock = NOW

    class At(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock

    monkeypatch.setattr(routes, "datetime", At)
    market = market_data.MarketDataService(routes.rule_engine)
    sample, _ = BreadthSample.aggregate(aggregate(), Provider.EASTMONEY, NOW)
    market.latest_snapshot = snapshot(input_=sample.stored())
    market.breadth.latest = sample
    monkeypatch.setattr(routes, "market_service", market)
    monkeypatch.setattr(routes.breadth, "point", None)
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[routes.get_db] = lambda: None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/market/overview")
        active = response.json()
        assert response.headers["cache-control"] == "private, no-store"
        assert response.headers.get("set-cookie") is None
        assert not active["private_account"] and "account" not in active and "breadth_input" not in active
        assert active["entry_status"] == "open" and active["risk"]["total_pos_cap"] > 0
        assert active["breadth_summary"]["status"] == "fresh"
        clock = NOW + timedelta(seconds=91)
        market.latest_snapshot = snapshot(observed=clock, input_=sample.stored())
        expired = (await client.get("/api/market/overview")).json()
        assert expired["entry_status"] == "data_missing" and not expired["risk"]["risk_p0_veto"]
        assert expired["risk"]["total_pos_cap"] == expired["risk"]["single_pos_cap"] == 0
        assert expired["emotion_temp"] is expired["up_count"] is None
        assert expired["breadth_summary"]["status"] == "stale"
        assert expired["breadth_summary"]["observed_at"] == active["breadth_summary"]["observed_at"]


def test_real_p0_survives_lost_width_and_never_sends_false_clearance():
    rules = RuleEngine()
    veto = market_data.evaluate_snapshot_risk(rules, snapshot(broken=35.5), NOW)
    assert market_data.entry_status(veto) == "p0_veto"
    assert rules.check_p0_transition_signal(veto, "source", "10:04:15").signal_type == "P0_TRIGGERED"
    unknown = market_data.evaluate_snapshot_risk(rules, snapshot(), NOW)
    assert unknown.total_pos_cap == 0 and not unknown.risk_p0_veto
    assert rules.check_p0_transition_signal(unknown, "source", "10:04:15") is None
    assert rules.last_p0_veto
    usable, _ = BreadthSample.aggregate(aggregate(), Provider.EASTMONEY, NOW)
    clear = market_data.evaluate_snapshot_risk(rules, snapshot(input_=usable.stored()), NOW)
    assert rules.check_p0_transition_signal(clear, "source", "10:04:15").signal_type == "P0_CLEARED"


@pytest.mark.asyncio
async def test_worker_to_public_overview_uses_timed_aggregate_despite_orderbook_breaker(monkeypatch):
    class At(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(market_data, "datetime", At)
    worker = market_data.MarketDataService(routes.rule_engine)
    monkeypatch.setattr(worker._fuyao, "index_snapshot", AsyncMock(return_value={
        "source": "fuyao_index", "indices": [
            {"code": "000001", "name": "上证", "price": 3000, "pct_change": 0.5, "change": 15},
        ],
    }))
    worker.em_breaker.open_until = float("inf")
    pools = dict(broken_rate=10, limit_down_count=1, limit_up_count=25, seal_rate=90, max_streak=5,
                 streak_2plus_count=12, yesterday_lu_avg_pct=3, yesterday_lu_big_loss_ratio=0,
                 yesterday_lu_sample=snapshot().yesterday_lu_sample, big_loss_count=1,
                 source="eastmoney_pools", trade_date=NOW.date().isoformat())
    monkeypatch.setattr(worker, "_snapshot_pools", AsyncMock(return_value=(pools, False)))
    monkeypatch.setattr(market_data, "fetch_intraday_minute_bars", AsyncMock(return_value=None))
    handler = Mock(return_value=httpx.Response(200, json={"data": {"diff": [row("000001"), row("399001")]}}))
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(market_data.httpx, "AsyncClient", lambda **_: client)
    worker_snap = await worker.refresh_market_snapshot()
    assert worker_snap.risk["total_pos_cap"] > 0 and worker_snap.up_count == 2600
    assert worker_snap.breadth_input["observed_at"] == NOW.isoformat()
    monkeypatch.setattr(routes, "market_service", worker)
    page = routes.public_overview(NOW)
    assert page["up_count"] == 2600 and page["breadth_summary"]["status"] == "fresh"
    assert page["risk"] == worker_snap.risk
    handler.assert_called_once()


def test_confirmed_census_is_a_review_snapshot_never_an_entry_input():
    raw = {"source": "同花顺扶摇", "date": NOW.date().isoformat(), "captured_at": NOW.isoformat(),
           "close": False, "checked": [], "markets": {"all": {
               "up": 3500, "down": 1400, "flat": 80, "unknown": 20, "total": 5000,
           }}}
    point = BreadthSample.census(raw)
    assert point and choose(NOW.date(), NOW, None, point) == (None, point)
    closed = NOW.replace(hour=15, minute=45)
    archive = BreadthSample.census({**raw, "close": True, "captured_at": closed.isoformat(),
                                   "checked": ["600000.SH", "600001.SH", "000001.SZ",
                                               "000002.SZ", "920001.BJ", "920002.BJ"]})
    assert archive and archive.live_status(closed, NOW.date()) == Status.CLOSED
    assert choose(NOW.date(), closed, None, archive) == (None, archive)


@pytest.mark.asyncio
async def test_unknown_market_is_not_an_entry_but_explicit_fill_is_audited(monkeypatch):
    class At(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(routes, "datetime", At)
    monkeypatch.setattr(routes, "market_service", SimpleNamespace(latest_snapshot=snapshot()))
    monkeypatch.setattr(routes, "_get_used_position_pct", AsyncMock(return_value=0))
    monkeypatch.setattr(routes, "_get_analytics_summary", AsyncMock(return_value={"cooling_off_active": False}))
    db = SimpleNamespace(add=Mock(), commit=AsyncMock(), refresh=AsyncMock())
    body = PositionCreate(stock_code="600000", stock_name="synthetic", buy_price=10, shares=100, prev_close=9)
    with pytest.raises(HTTPException) as error:
        await routes.open_position(body, db)
    assert error.value.status_code == 403 and "未获开仓信号" in error.value.detail["message"]
    db.add.assert_not_called()
    result = await routes.open_position(body.model_copy(update={"force_override": True}), db)
    assert not result["is_disciplined"] and "未获开仓信号" in result["violation_reason"]
    assert db.add.call_args.args[0].emotion_temp_at_buy is None


@pytest.mark.asyncio
async def test_fuyao_quota_is_shared_across_clients_and_has_reserved_slots(monkeypatch):
    quota = ProviderQuota(capacity=4)
    monkeypatch.setattr(fuyao, "_quota", quota)
    monkeypatch.setattr(fuyao, "get_settings", lambda: Settings(hithink_finance_api_key="unused-test-only"))
    assert quota.acquire(background=True) and quota.acquire(background=True)
    assert not quota.acquire(background=True) and quota.acquire()
    for _ in range(3):
        quota.release()
    transport = Mock(return_value=httpx.Response(429, headers={"Retry-After": "45"}))
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        await fuyao.FuyaoMarketData().trading_days(client, NOW.date(), NOW.date())
        assert await fuyao.FuyaoMarketData().index_snapshot(client) is None
    transport.assert_called_once()


def test_historical_live_and_news_time_policies_are_not_interchangeable():
    old = NOW - timedelta(days=3)
    assert Observation(Provider.FUYAO, NOW.date(), NOW, NOW, Clock.CAPTURE).status(
        NOW, NOW.date(), max_age=timedelta(seconds=90)) == Status.UNVERIFIED
    assert recent_event(old, NOW, future=timedelta(seconds=30))
    assert not recent_event(NOW + timedelta(seconds=31), NOW, future=timedelta(seconds=30))
    assert not closed_session(NOW.date(), NOW) and closed_session(date(2026, 12, 16), NOW)
    assert PinnedEdition("2026-12-17", "first").matches(through="2026-12-17", data_hash="first")
    assert not PinnedEdition("2026-12-17", "first").matches(through="2026-12-16", data_hash="first")
