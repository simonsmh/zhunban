from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.api import routes
from app.config import Settings
from app.engine.rules import RuleEngine
from app.services import auction, fuyao, market_data


@pytest.mark.asyncio
async def test_market_pools_fetch_all_pages_and_keep_the_risk_filters(monkeypatch):
    monkeypatch.setattr(fuyao, "get_settings", lambda: Settings(hithink_finance_api_key="test-key"))
    now = datetime(2026, 12, 2, 10, tzinfo=fuyao.SHANGHAI)
    market = fuyao.FuyaoMarketData()
    up_calls = []

    def stock(code, name, **fields):
        return {"thscode": code, "name": name, **fields}

    one_word = stock("000001.SZ", "一字板", limit_up_time="09:25", open_times=0, continue_day_cnt=1)
    sealed = stock(
        "600519.SH", "正常封板", limit_up_time="09:31", open_times=0, continue_day_cnt=3,
        seal_money=100000, price_change_ratio_pct=10.03,
    )
    st_rows = [
        stock(f"{601000 + i}.SH", "*ST 测试", is_st=True)
        for i in range(199)
    ]

    def page(stamp, page_number, rows, total=None):
        return {
            "timestamp": int(stamp.timestamp() * 1000),
            "pagination": {"total": len(rows) if total is None else total, "page": page_number, "size": 200},
            "item": rows,
        }

    def handler(request):
        assert request.headers["X-api-key"] == "test-key"
        params = request.url.params
        path = request.url.path
        if path.endswith("/trading-days"):
            data = {"item": [{"date": day} for day in ("20261130", "20261201", "20261202")]}
        elif path.endswith("/limit-up-pool"):
            day = datetime.fromtimestamp(int(params["date_ms"]) / 1000, fuyao.SHANGHAI).date().isoformat()
            assert params["sort_field"] == "limit_up_time"
            page_number = int(params["page"])
            up_calls.append((day, page_number))
            if day == "2026-12-01":
                data = page(now.replace(day=1), 1, [sealed])
            else:
                rows = [one_word, *st_rows] if page_number == 1 else [sealed]
                data = page(now, page_number, rows, total=201)
        elif path.endswith("/limit-break-pool"):
            data = page(now, 1, [stock(
                "600016.SH", "炸板", first_seal_time="09:40", open_times=2, price_change_ratio_pct=-3.5,
            )])
        elif path.endswith("/limit-down-pool"):
            data = page(now, 1, [stock("600030.SH", "*ST 跌停")])
        elif path.endswith("/ths-index-list-by-stock"):
            assert params["type"] == "industry"
            data = {"item": [{"thscode": "600519.SH", "index_list": [{"type": "industry", "name": "白酒"}]}]}
        else:
            assert path == "/api/a-share/prices/snapshot"
            assert params["thscodes"] == "600519.SH"
            data = {
                "timestamp": int(now.timestamp() * 1000),
                "item": [{"thscode": "600519.SH", "price_change_ratio_pct": -5.3}],
            }
        return httpx.Response(200, json={"code": 0, "data": data})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        bundle = await market.limit_pools(client, now)
    assert bundle["source"] == "fuyao_pools"
    assert bundle["trade_date"] == "2026-12-02"
    assert bundle["limit_up_count"] == 2
    assert bundle["limit_down_count"] == 0
    assert bundle["broken_board_count"] == 1
    assert bundle["broken_rate"] == 50.0
    assert bundle["yesterday_lu_big_loss_ratio"] == 100.0
    assert bundle["big_loss_count"] == 2
    assert bundle["ladder"] == [{"streak": 3, "stocks": [{"code": "600519", "name": "正常封板", "sector": "白酒"}]}]
    assert sorted(up_calls) == [("2026-12-01", 1), ("2026-12-02", 1), ("2026-12-02", 2)]


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["stale", "truncated", "zero"])
async def test_fresh_zero_pool_is_distinct_from_stale_or_incomplete_responses(monkeypatch, invalid):
    monkeypatch.setattr(fuyao, "get_settings", lambda: Settings(hithink_finance_api_key="test-key"))
    now = datetime(2026, 12, 2, 9, 26, tzinfo=fuyao.SHANGHAI)
    stamp = now.replace(day=1) if invalid == "stale" else now

    def handler(request):
        return httpx.Response(200, json={"code": 0, "data": {
            "timestamp": int(stamp.timestamp() * 1000),
            "pagination": {"total": int(invalid == "truncated"), "page": 1, "size": 200},
            "item": [],
        }})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await fuyao.FuyaoMarketData()._limit_pool(client, "down", now.date(), now)
    assert result == ([] if invalid == "zero" else None)


@pytest.mark.asyncio
async def test_fuyao_index_uses_both_exchanges_for_turnover(monkeypatch):
    monkeypatch.setattr(fuyao, "get_settings", lambda: Settings(hithink_finance_api_key="test-key"))

    def handler(request):
        assert request.url.path == "/api/a-share-index/prices/snapshot"
        amounts = {"000001.SH": 1.5e12, "399001.SZ": 1.2e12, "399006.SZ": 0.8e12}
        return httpx.Response(200, json={"code": 0, "data": {"item": [
            {"thscode": code, "last_price": 1000, "turnover": value} for code, value in amounts.items()
        ]}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await fuyao.FuyaoMarketData().index_snapshot(client)
    assert result["turnover_trillion"] == 2.7
    assert result["source"] == "fuyao_index"


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback_date", [None, "2026-12-02", "2026-12-01"])
async def test_market_prefers_fuyao_and_rejects_previous_day_for_live_risk(monkeypatch, fallback_date):
    now = datetime(2026, 12, 2, 9, 26, tzinfo=fuyao.SHANGHAI)

    class MarketClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(fuyao, "get_settings", lambda: Settings(hithink_finance_api_key="test-key"))
    monkeypatch.setattr(market_data, "datetime", MarketClock)
    market = market_data.MarketDataService(RuleEngine())
    base = {
        "source": "fuyao_pools", "trade_date": "2026-12-02",
        "limit_up_count": 10, "limit_down_count": 1, "seal_rate": 90.0, "broken_rate": 10.0,
    }
    fallback = AsyncMock(return_value={**base, "trade_date": fallback_date, "source": "eastmoney_pools"})
    preferred = AsyncMock(return_value=base if fallback_date is None else None)
    index = AsyncMock(return_value={"indices": [], "source": "fuyao_index"})
    monkeypatch.setattr(market._fuyao, "limit_pools", preferred)
    monkeypatch.setattr(market._fuyao, "index_snapshot", index)
    monkeypatch.setattr(market_data, "fetch_live_pools_bundle", fallback)
    monkeypatch.setattr(market_data, "fetch_eastmoney_indices_and_breadth", AsyncMock())
    monkeypatch.setattr(market_data, "fetch_market_breadth_xuangubao", AsyncMock(return_value={"up_count": 90, "down_count": 10}))
    monkeypatch.setattr(market_data, "fetch_intraday_minute_bars", AsyncMock(return_value=None))

    snap = await market.refresh_market_snapshot()
    assert snap.data_source == "fuyao_index"
    if fallback_date is None:
        assert snap.pools_source == "fuyao_pools"
        assert snap.data_source_label == "实盘·扶摇指数+扶摇涨跌停池"
        await market.refresh_market_snapshot()
        preferred.assert_awaited_once()
        fallback.assert_not_awaited()
    else:
        assert snap.pools_source == "eastmoney_pools"
        fallback.assert_awaited_once()
    assert snap.risk["risk_data_anomaly"] is (fallback_date == "2026-12-01")
    assert snap.freshness_tag == ("非今日快照" if fallback_date == "2026-12-01" else "盘中实时")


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
    monkeypatch.setattr(auction, "datetime", MarketClock)
    monkeypatch.setattr(routes.etf_board, "plan_day", lambda: MarketClock.now().date())
    monkeypatch.setattr(routes, "market_service", market_data.MarketDataService(RuleEngine()))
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
    preview = routes.market_service.auctions.get(MarketClock.now().date(), "600519")
    assert preview.state == "needs_book" and preview.quote.pct_change == 10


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
