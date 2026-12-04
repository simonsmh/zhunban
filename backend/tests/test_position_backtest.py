from datetime import date, datetime, time
from decimal import Decimal
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import routes
from app.db.models import Base, Position
from app.db.session import get_db
from app.engine.calculator import calc_trade_fees
from app.engine.position_tracking import DEFAULT_EXIT_TRACKING
from app.services import portfolio_backtest
from app.services.adapters import ReopenTrade, TencentMinuteSession, fetch_tencent_recent_sessions
from app.services.seed_data import _DEMO_POSITIONS


@pytest.mark.asyncio
async def test_tencent_sessions_keep_unadjusted_prev_close_and_cumulative_vwap():
    def handle(request):
        assert request.url.path == "/appstock/app/day/query"
        assert request.url.params["code"] == "sh600519"
        return httpx.Response(200, json={"code": 0, "data": {"sh600519": {"data": [
            {"date": "20261202", "prec": "9.75", "data": ["0930 9.75 0 0.00"]},
            {"date": "20261201", "prec": "10.20", "data": [
                "0929 9.50 5 4750", "0930 10.00 10 10000", "0931 9.50 20 19500",
                "0932 9.50 20 19500", "0932 9.45 30 28950", "0933 -- 30 28950",
                "0934 9.45 30 NaN", "1001 9.80 100 97000",
            ]},
        ]}}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        sessions = await fetch_tencent_recent_sessions(client, "sh600519")
    assert sessions[date(2026, 12, 1)] == TencentMinuteSession(Decimal("10.20"), {
        0: (Decimal("10"), Decimal("10")),
        1: (Decimal("9.50"), Decimal("9.75")),
    })
    assert sessions[date(2026, 12, 2)].points == {}


@pytest.mark.asyncio
async def test_tencent_entry_evidence_counts_only_trades_after_the_touch_during_continuous_auction():
    def handle(request):
        return httpx.Response(200, json={"code": 0, "data": {"sh600519": {"data": [
            {"date": "20261201", "prec": "10.00", "data": [
                "0930 11.00 20 22000", "0931 10.95 20 22000", "0932 10.90 21 23090",
                "0934 10.90 100 109200", "0935 11.00 101 110300",
                "0936 10.90 104 113570", "1456 11.00 110 120170",
                "1457 10.90 150 163770", "1500 11.00 200 218770",
            ]},
        ]}}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        sessions = await fetch_tencent_recent_sessions(client, "sh600519")
    entry_day = sessions[date(2026, 12, 1)]
    assert entry_day.first_limit_touch == time(9, 30)
    assert entry_day.reopen_trades == (
        ReopenTrade(time(9, 32), Decimal("10.90"), Decimal(100)),
        ReopenTrade(time(9, 36), Decimal("10.90"), Decimal(300)),
    )
    assert entry_day.close_price == Decimal(11)


@pytest.mark.asyncio
async def test_position_backtest_pulls_next_session_and_reuses_coverage(tmp_path, monkeypatch):
    thursday, friday, monday = [date(2026, 11, day) for day in (26, 27, 30)]
    today = date(2026, 12, 1)

    class MarketClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 1, 9, 34, tzinfo=tz)

    monkeypatch.setattr(routes, "datetime", MarketClock)
    trading_days = AsyncMock(return_value={thursday, friday, monday, today})
    monkeypatch.setattr(portfolio_backtest._fuyao, "trading_days", trading_days)
    daily_fallback = AsyncMock()
    monkeypatch.setattr(portfolio_backtest, "fetch_tencent_recent_trading_days", daily_fallback)

    points = {i: (Decimal("9.5") - Decimal("0.05") * i, Decimal("9.50")) for i in range(6)}
    tape = TencentMinuteSession(Decimal("10"), points)
    incomplete = TencentMinuteSession(Decimal("10"), {i: point for i, point in points.items() if i != 3})
    source = {
        "sh000001": {friday: tape, monday: tape, today: tape},
        "sh600519": {friday: tape, monday: tape},
        "sz000001": {monday: incomplete},
        "sh601318": {},
    }

    async def fetch(client, symbol):
        return source[symbol]

    fetch_quotes = AsyncMock(side_effect=fetch)
    monkeypatch.setattr(portfolio_backtest, "fetch_tencent_recent_sessions", fetch_quotes)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'portfolio.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    def position(code: str, bought: date, **overrides):
        return Position(**{
            "stock_code": code, "stock_name": code, "buy_date": bought, "buy_price": Decimal("10"),
            "shares": 100, "prev_close": Decimal("11"), "limit_up_price": Decimal("12.10"),
            "status": "OPEN", **overrides,
        })

    async with sessions() as db:
        db.add_all([
            position("600519", thursday, status="CLOSED"),
            position("600519.SH", friday),
            position("000001", friday),
            position("601318", friday),
            position("600519", date(2026, 11, 28)),
            position("600519", monday),
            Position(
                **_DEMO_POSITIONS[0], status="CLOSED", buy_date=thursday,
                created_at=datetime(2026, 11, 27, 1),
            ),
        ])
        await db.commit()

    async def database():
        async with sessions() as db:
            yield db

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_db] = database
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            url = "/api/portfolio/exit-backtest"
            options = {
                "experiment": DEFAULT_EXIT_TRACKING.model_dump(), "horizon_minutes": 5,
                "start_date": "2026-11-27", "end_date": "2026-12-01",
            }
            response = await client.post(url, json={**options, "source": "positions", "optimize": True})
            assert response.status_code == 200, response.text
            report = response.json()
            assert report["training"]["start_date"] == friday.isoformat()
            assert report["comparison"]["start_date"] == monday.isoformat()
            assert report["baseline"]["net_pnl"] == float(calc_trade_fees(10, points[5][0], 100).net_pnl)
            assert report["coverage"]["available_sessions"] == ["2026-11-27", "2026-11-30"]
            assert report["coverage"]["included_samples"] == 2
            assert {item["reason"] for item in report["coverage"]["excluded"]} == {
                "demo", "invalid_entry", "missing_market", "incomplete_window", "unavailable_session",
            }
            assert sorted(call.args[1] for call in fetch_quotes.await_args_list) == [
                "sh000001", "sh600519", "sh601318", "sz000001",
            ]
            daily_fallback.assert_not_awaited()

            replay = {**options, "replay_id": report["replay_id"]}
            replay["experiment"] = {**options["experiment"], "weak_wait_minutes": 1}
            response = await client.post(url, json=replay)
            assert response.status_code == 200
            assert response.json()["coverage"] == report["coverage"]
            assert response.json()["comparison"]["samples"] == 2
            assert response.json()["experiment"]["net_pnl"] == float(calc_trade_fees(10, points[1][0], 100).net_pnl) * 2
            assert fetch_quotes.await_count == 4

            single_day = {**options, "start_date": "2026-11-27", "end_date": "2026-11-27"}
            response = await client.post(url, json={**single_day, "source": "positions", "optimize": True})
            assert response.status_code == 422
            detail = response.json()["detail"]
            assert detail["coverage"]["included_samples"] == 1
            assert detail["replay_id"]
            response = await client.post(url, json={**single_day, "replay_id": detail["replay_id"]})
            assert response.status_code == 200
            assert response.json()["comparison"]["sessions"] == 1

            response = await client.post(url, json={**options, "source": "positions", "start_date": "2026-12-01"})
            assert response.status_code == 422
            detail = response.json()["detail"]
            assert detail["coverage"]["included_samples"] == 0
            assert detail["coverage"]["excluded"][0]["reason"] == "unavailable_session"
            assert detail["replay_id"] is None
    finally:
        await engine.dispose()
