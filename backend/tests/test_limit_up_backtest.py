from datetime import date, datetime, time
from decimal import Decimal
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import routes
from app.db.models import Base
from app.db.session import get_db
from app.engine.calculator import calc_trade_fees
from app.engine.position_tracking import DEFAULT_EXIT_TRACKING
from app.services import limit_up_backtest, portfolio_backtest
from app.services.adapters import ReopenTrade, TencentMinuteSession, fetch_eastmoney_closing_limit_ups


@pytest.mark.asyncio
async def test_eastmoney_full_closing_pool_requests_every_page_and_exact_day():
    calls = []

    def handler(request):
        params = request.url.params
        assert params["date"] == "20261127"
        page = int(params["Pageindex"])
        calls.append(page)
        # qdate is the vendor's latest session, even when the requested rows are historical.
        rows = [{"c": str(code), "p": 11000, "lbc": 1} for code in (
            range(600000, 600500) if page == 0 else [600000, 600001, 600500]
        )]
        if page == 1:
            rows[1]["p"] = 22000
        return httpx.Response(200, json={"data": {"tc": 503, "pool": rows, "qdate": 20261202}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        rows = await fetch_eastmoney_closing_limit_ups(client, date(2026, 11, 27))
    assert calls == [0, 1]
    assert len(rows) == 501
    assert rows[0]["p"] == 11000
    assert rows[1]["p"] is None
    assert rows[-1]["c"] == "600500"


@pytest.mark.asyncio
async def test_limit_up_backtest_selects_market_samples_and_rolls_to_the_next_trading_day(monkeypatch, tmp_path):
    monkeypatch.setattr(limit_up_backtest, "_closing_pools", {})
    first_requested = date(2026, 10, 8)
    friday = date(2026, 11, 27)
    thursday = date(2026, 11, 26)
    monday = date(2026, 11, 30)
    tuesday = date(2026, 12, 1)
    wednesday = date(2026, 12, 2)

    class MarketClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 2, 9, 34, tzinfo=tz)

    monkeypatch.setattr(routes, "datetime", MarketClock)
    calendar = AsyncMock(return_value=set())
    monkeypatch.setattr(portfolio_backtest._fuyao, "trading_days", calendar)
    fallback_calendar = AsyncMock(return_value={first_requested, thursday, friday, monday, tuesday, wednesday})
    monkeypatch.setattr(portfolio_backtest, "fetch_tencent_recent_trading_days", fallback_calendar)

    points = {i: (Decimal("11") - Decimal("0.1") * i, Decimal("11")) for i in range(6)}
    first = TencentMinuteSession(
        Decimal("10"), points, Decimal("11"), time(9, 40), (ReopenTrade(time(9, 45), Decimal("10.80"), Decimal(300)),),
    )
    second = TencentMinuteSession(
        Decimal("11"), points, Decimal("12.10"), time(14, 38), (ReopenTrade(time(14, 46), Decimal("12.00"), Decimal(500)),),
    )
    third = TencentMinuteSession(Decimal("12.10"), points)
    quotes = {
        "sh000001": {friday: first, monday: second, tuesday: third, wednesday: third},
        "sh600519": {friday: first, monday: second, tuesday: third},
        "sz000001": {friday: first},
        "sh600016": {monday: first, tuesday: TencentMinuteSession(Decimal("11"), {0: points[0]})},
        "sh600111": {friday: TencentMinuteSession(Decimal("10"), points, Decimal("11"), time(9, 30))},
    }

    async def quote(client, symbol):
        return quotes[symbol]

    fetch_quotes = AsyncMock(side_effect=quote)
    monkeypatch.setattr(portfolio_backtest, "fetch_tencent_recent_sessions", fetch_quotes)

    async def fuyao(client, day, now):
        if day == friday:
            return [
                {"c": "600519", "n": "样本甲", "close_price": "11", "lbc": 3},
                {"c": "000001", "n": "缺行情", "close_price": "11", "lbc": 2},
                {"c": "600111", "n": "一字锁板", "close_price": "11", "lbc": 2},
                {"c": "300001", "n": "创业板", "close_price": "10", "lbc": 2},
                {"c": "000002", "n": "*ST测试", "close_price": "10", "lbc": 2},
                {"c": "000003", "n": "未开板新股", "close_price": "10", "lbc": 2, "is_new": True},
                {"c": "601318", "n": "首板", "close_price": "10", "lbc": 1},
                {"c": "601398", "n": "高板", "close_price": "10", "lbc": 4},
            ]
        return None

    primary = AsyncMock(side_effect=fuyao)
    fallback = AsyncMock(return_value=[
        {"c": "600519", "n": "样本甲", "p": 12100, "lbc": 3},
        {"c": "600016", "n": "缺分钟", "p": 11000, "lbc": 2},
        {"c": "601319", "n": "缺价格", "lbc": 2},
    ])
    monkeypatch.setattr(limit_up_backtest._fuyao, "closing_limit_up_pool", primary)
    monkeypatch.setattr(limit_up_backtest, "fetch_eastmoney_closing_limit_ups", fallback)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'backtest.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def database():
        async with sessions() as session:
            yield session

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_db] = database
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            options = {
                "experiment": DEFAULT_EXIT_TRACKING.model_dump(), "horizon_minutes": 5,
                "start_date": first_requested.isoformat(), "end_date": tuesday.isoformat(),
                "limit_up": {"min_streak": 2, "max_streak": 3, "shares": 200},
                "optimize": True,
                "include_timeline": True,
            }
            response = await client.post("/api/backtests/exit", json={**options, "source": "limit_up"})
            assert response.status_code == 200, response.text
            report = response.json()
            assert report["training"]["start_date"] == monday.isoformat()
            assert report["comparison"]["start_date"] == tuesday.isoformat()
            assert report["comparison"]["samples"] == 1
            assert report["baseline"]["net_pnl"] == float(calc_trade_fees("12.10", points[5][0], 200).net_pnl)

            coverage = report["coverage"]
            assert coverage["requested_start_date"] == first_requested.isoformat()
            assert coverage["requested_end_date"] == tuesday.isoformat()
            assert calendar.await_args.args[1:] == (first_requested, wednesday)
            assert fallback_calendar.await_args.kwargs["count"] > 35
            assert coverage["available_entry_dates"] == ["2026-11-27", "2026-11-30"]
            assert coverage["included_samples"] == 2
            assert [(day["buy_date"], day["session_date"], day["source"], day["status"]) for day in coverage["entry_days"]] == [
                ("2026-10-08", "2026-11-26", None, "unavailable_session"),
                ("2026-11-26", "2026-11-27", None, "unavailable_session"),
                ("2026-11-27", "2026-11-30", "fuyao", "loaded"),
                ("2026-11-30", "2026-12-01", "eastmoney", "loaded"),
                ("2026-12-01", "2026-12-02", None, "unavailable_session"),
            ]
            assert [day["missing_minutes"] for day in coverage["entry_days"]] == ["entry", "entry", None, None, "pending_exit"]
            assert {row["reason"] for row in coverage["excluded"]} == {
                "missing_market", "incomplete_window", "invalid_entry", "unfilled_entry",
            }
            assert sorted(call.args[1] for call in fetch_quotes.await_args_list) == [
                "sh000001", "sh600016", "sh600111", "sh600519", "sz000001",
            ]
            assert fallback.await_count == 1 and fallback.await_args.args[1] == monday

            repeat = {**options, "replay_id": report["replay_id"]}
            response = await client.post("/api/backtests/exit", json=repeat)
            assert response.json() == {**report, "timeline_id": response.json()["timeline_id"]}
            assert primary.await_count == 2
            altered = {**repeat, "limit_up": {**options["limit_up"], "shares": 300}}
            assert (await client.post("/api/backtests/exit", json=altered)).status_code == 410

            url = "/api/backtests/exit/timeline"
            params = {"timeline_id": report["timeline_id"]}
            replay = (await client.get(url, params=params)).json()
            events = replay["frames"]
            assert events[0]["moment"] == "2026-11-27T09:30"
            assert events[0]["operations"] == {"BUY_ORDER": 1}
            assert events[0]["pnl"]["net"] == 0
            assert any(event["operations"] == {"NO_FILL": 1} for event in events)
            assert all(event["operations"].get("BUY_FILL", 0) == 0 for event in events if event["moment"].endswith("15:00"))
            validation = (await client.get(url, params={**params, "phase": "comparison", "scheme": "baseline"})).json()
            assert validation["frames"][-1]["pnl"]["net"] == report["baseline"]["net_pnl"]
            assert not validation["frames"][-1]["holding"]
            assert report["optimization_progress"][0]["trial"] == 1
            assert report["optimization_progress"][-1]["parameters"] == report["optimized"]["parameters"]
            stock = (await client.get(url, params={**params, "phase": "comparison", "scheme": "baseline", "sample_id": 0})).json()
            assert stock["frames"][0]["moment"] == "2026-11-30T14:38"
            assert stock["frames"][1]["moment"] == "2026-11-30T14:46"
            assert stock["frames"][-1]["operation"] == "SELL"
            assert stock["frames"][-1]["signal"] == "STOP_LOSS_NOW"
            assert stock["frames"][-1]["pnl"]["realized"] == report["baseline"]["net_pnl"]

            no_fill = {**options, "source": "limit_up", "limit_up": {**options["limit_up"], "shares": 600}}
            response = await client.post("/api/backtests/exit", json=no_fill)
            assert response.status_code == 422
            timeline_id = response.json()["detail"]["timeline_id"]
            replay = (await client.get(url, params={"timeline_id": timeline_id})).json()
            assert all(not sample["filled"] for sample in replay["samples"])
            assert replay["frames"][-1]["pnl"]["net"] == 0
    finally:
        await engine.dispose()
