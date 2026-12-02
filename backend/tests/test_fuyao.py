from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.api import routes
from app.config import Settings
from app.engine.rules import RuleEngine
from app.services import fuyao, market_data


@pytest.mark.asyncio
async def test_trading_calendar_uses_the_existing_fuyao_key(monkeypatch):
    monkeypatch.setattr(fuyao, "get_settings", lambda: Settings(hithink_finance_api_key="test-key"))

    def handler(request):
        assert request.url.path == "/api/a-share/calendar/trading-days"
        assert request.headers["X-api-key"] == "test-key"
        assert request.url.params["start_date"] == "20261127"
        assert request.url.params["end_date"] == "20261201"
        return httpx.Response(200, json={"code": 0, "data": {"item": [
            {"date": "20261127"}, {"date": "20261130"}, {"date": "20261201"},
            {"date": "20261202"}, {"date": "not a date"},
        ]}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        days = await fuyao.FuyaoMarketData().trading_days(client, date(2026, 11, 27), date(2026, 12, 1))
    assert days == {date(2026, 11, 27), date(2026, 11, 30), date(2026, 12, 1)}


@pytest.mark.asyncio
async def test_daily_kline_uses_stock_search_and_preserves_chart_units(monkeypatch):
    monkeypatch.setattr(fuyao, "get_settings", lambda: Settings(hithink_finance_api_key="test-key"))
    paths = []

    def handler(request):
        assert request.headers["X-api-key"] == "test-key"
        paths.append(request.url.path)
        if request.url.path == "/api/meta/tickers/search":
            assert request.url.params["asset_type"] == "a-share"
            return httpx.Response(200, json={"code": 0, "data": {"item": [
                {"thscode": "000001.SZ", "ticker": "000001", "name": "平安银行"},
                {"thscode": "000002.SZ", "ticker": "000002", "name": "万科A"},
            ]}})
        assert request.url.params["thscode"] == "000001.SZ"
        assert request.url.params["adjust"] == "forward"
        start = int(request.url.params["start"])
        rows = [
            {"date_ms": start + day * 86400000, "open_price": 10, "low_price": 9,
             "high_price": 12, "close_price": 10 + day / 10, "volume": 3200}
            for day in (2, 1)
        ]
        return httpx.Response(200, json={"code": 0, "data": {"item": rows}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await fuyao.FuyaoMarketData().daily_kline(client, "000001", 20, is_index=False)
    assert paths == ["/api/meta/tickers/search", "/api/a-share/prices/historical"]
    assert result["name"] == "平安银行"
    assert result["source"] == "fuyao_kline"
    assert [bar["close"] for bar in result["bars"]] == [10.1, 10.2]
    assert result["bars"][0]["volume"] == 32


@pytest.mark.asyncio
async def test_day_endpoint_service_falls_back_after_fuyao_business_error(monkeypatch):
    monkeypatch.setattr(fuyao, "get_settings", lambda: Settings(hithink_finance_api_key="test-key"))
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.host == "fuyao.aicubes.cn":
            assert "adjust" not in request.url.params
            assert request.url.params["thscode"] == "000001.SH"
            return httpx.Response(200, json={"code": 2003, "data": None})
        assert "X-api-key" not in request.headers
        return httpx.Response(200, json={"data": {"name": "上证指数", "klines": [
            "2026-11-27,3500,3501,3502,3499,1000",
        ]}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(market_data.httpx, "AsyncClient", lambda **_: client)
    result = await market_data.MarketDataService(RuleEngine()).get_kline_data(
        "000001", "day", 20, is_index=True
    )
    assert paths == ["/api/a-share-index/prices/historical", "/api/qt/stock/kline/get"]
    assert result["source"] == "eastmoney_kline"


@pytest.mark.asyncio
@pytest.mark.parametrize(("phase", "status", "expected"), [
    ("closed", "final", True),
    ("live", "ready", False),
    ("final", "not_ready", False),
])
async def test_auction_requires_final_data(monkeypatch, phase, status, expected):
    class Afternoon(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 30, 14, tzinfo=tz)

    monkeypatch.setattr(fuyao, "datetime", Afternoon)
    monkeypatch.setattr(fuyao, "get_settings", lambda: Settings(hithink_finance_api_key="test-key"))

    def handler(request):
        if request.url.path == "/api/meta/tickers/search":
            data = {"item": [{"thscode": "600519.SH", "ticker": "600519"}]}
        else:
            assert request.url.params["stage"] == "final"
            data = {
                "auction_phase": phase,
                "data_status": status,
                "timestamp": int(Afternoon.now(fuyao.SHANGHAI).timestamp() * 1000),
                "item": [{
                    "thscode": "600519.SH", "pre_close_price": 100, "auction_price": 99,
                    "auction_pct": -1, "auction_volume_ratio": 0.8, "float_market_cap": 2e10,
                }],
            }
        return httpx.Response(200, json={"code": 0, "data": data})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        quotes = await fuyao.FuyaoMarketData().auction_quotes(client, ["600519"])
    assert bool(quotes) == expected
    if expected:
        assert quotes["600519"].volume_ratio == 0.8
        assert quotes["600519"].float_cap_yi == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("quote_at", [None, datetime(2026, 12, 1, 10, 0)])
async def test_auction_sync_keeps_limit_opening_pending_without_auction_orderbook(monkeypatch, quote_at):
    class MarketClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 1, 9, 26, tzinfo=tz)

    monkeypatch.setattr(routes, "datetime", MarketClock)
    plan = SimpleNamespace(stock_code="600519", auction_status="PENDING", is_active=True)
    db = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [plan]))),
        commit=AsyncMock(),
    )
    quote = fuyao.AuctionQuote(
        prev_close=Decimal("100"), open_price=Decimal("110"), pct_change=10,
        volume_ratio=1.5, float_cap_yi=10,
    )
    monkeypatch.setattr(routes.market_service, "fetch_final_auction_quotes", AsyncMock(
        return_value={"600519": quote},
    ))
    books = {"600519": SimpleNamespace(quote_at=quote_at)} if quote_at else {}
    refresh_orderbooks = AsyncMock(return_value=books)
    monkeypatch.setattr(routes.market_service, "refresh_live_orderbooks", refresh_orderbooks)

    result = await routes.sync_auction_from_live_quotes(db)
    assert result == {"total": 1, "checked": 0, "volume_ratio_count": 0, "status": "unavailable", "results": []}
    refresh_orderbooks.assert_awaited_once_with(["600519"], auction_date=MarketClock.now().date())
    assert vars(plan) == {"stock_code": "600519", "auction_status": "PENDING", "is_active": True}


@pytest.mark.asyncio
@pytest.mark.parametrize(("plans", "status"), [([], "empty"), ([object()], "not_ready")])
async def test_auction_does_not_query_upstream_when_empty_or_before_open(monkeypatch, plans, status):
    class MarketClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 2, 9, 24, tzinfo=tz)

    monkeypatch.setattr(routes, "datetime", MarketClock)
    fetch = AsyncMock()
    monkeypatch.setattr(routes.market_service, "fetch_final_auction_quotes", fetch)
    db = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: plans))),
        commit=AsyncMock(),
    )
    result = await routes.sync_auction_from_live_quotes(db)
    assert (result["status"], result["total"], result["checked"]) == (status, len(plans), 0)
    fetch.assert_not_awaited()
    db.commit.assert_not_awaited()
