from __future__ import annotations

import csv
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import StringIO

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.routes import router
from app.db.models import Base
from app.db.session import get_db
from app.engine.calculator import calc_trade_fees
from app.engine.exit_backtest import CSV_COLUMNS, ExitBacktestRequest, run_exit_backtest
from app.engine.position_tracking import DEFAULT_EXIT_TRACKING, ExitTrackingParameters, exit_tracking_blocker
from app.engine.rules import PositionExitTick, RuleEngine


def make_csv(series: list[tuple[date, list[Decimal]]]) -> str:
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(CSV_COLUMNS)
    for sample_id, (session, prices) in enumerate(series):
        for minute, price in enumerate(prices):
            hour, minute_of_hour = divmod(9 * 60 + 30 + minute, 60)
            writer.writerow((sample_id, "600519", session - timedelta(days=1), session, 10, 100, 1,
                             10, 9.5, f"{hour:02}:{minute_of_hour:02}", price, "9.80"))
    return output.getvalue()


def test_equal_window_compares_same_samples_and_applies_fees():
    prices = [Decimal(value) for value in ("9.50", "9.45", "9.40", "9.35", "9.30", "9.25")]
    prices += [prices[-1]] * 25
    data = make_csv([(date(2026, 11, 26), prices), (date(2026, 11, 27), prices[:-1])])
    result = run_exit_backtest(
        ExitBacktestRequest(csv_text=data, experiment=ExitTrackingParameters(weak_wait_minutes=1)),
        DEFAULT_EXIT_TRACKING,
    )
    assert result["observation_minutes"] == 30
    assert result["comparison"]["samples"] == 1
    assert result["excluded_samples"] == 1
    assert result["baseline"]["net_pnl"] == float(calc_trade_fees(10, prices[5], 100).net_pnl)
    assert result["experiment"]["net_pnl"] == float(calc_trade_fees(10, prices[1], 100).net_pnl)


def test_optimizer_does_not_choose_parameters_from_validation_samples():
    dates = [date(2026, 11, day) for day in (23, 24, 25, 26, 27)]
    falling = [Decimal("9.50") - Decimal("0.05") * m for m in range(11)]
    rising = list(reversed(falling))

    def run(last_days):
        data = make_csv(list(zip(dates, [falling, falling, falling, last_days, last_days])))
        return run_exit_backtest(ExitBacktestRequest(
            csv_text=data, experiment=DEFAULT_EXIT_TRACKING, horizon_minutes=10, optimize=True,
        ), DEFAULT_EXIT_TRACKING)

    first, second = run(falling), run(rising)
    assert first["training"]["sessions"] == first["comparison"]["sessions"] == 2
    assert first["training"]["end_date"] < first["comparison"]["start_date"]
    assert first["omitted_sessions"] == 1 and first["trials"] > 1
    assert first["optimized"]["parameters"] == second["optimized"]["parameters"]
    assert first["optimized"]["parameters"]["weak_wait_minutes"] == 2
    assert first["optimized"]["net_pnl"] != second["optimized"]["net_pnl"]


def test_live_tracking_requires_t_plus_one_opening_window_and_today_quote():
    now = datetime(2026, 12, 2, 9, 35)
    assert exit_tracking_blocker(now, now.date(), True)[0] == "WAIT_T1"
    assert exit_tracking_blocker(now, date(2026, 12, 1), False)[0] == "WAIT_QUOTE"
    assert exit_tracking_blocker(now.replace(hour=10), date(2026, 12, 1), True)[0] == "WAIT_WINDOW"
    assert exit_tracking_blocker(now, date(2026, 12, 1), True) is None


def test_reading_a_configured_exit_does_not_consume_the_scheduled_alert():
    rules = RuleEngine()
    tick = PositionExitTick(
        "600519", "测试标的", Decimal("10"), Decimal("9.50"), Decimal("9.40"),
        Decimal("9.60"), Decimal("11"), True, time(9, 32),
    )
    params = ExitTrackingParameters(weak_wait_minutes=2)
    assert rules.evaluate_next_day_exit(tick, use_debounce=False)["action"] == "HOLD"
    assert rules.evaluate_next_day_exit(tick, use_debounce=False, parameters=params)["action"] == "STOP_LOSS_NOW"
    assert rules.evaluate_next_day_exit(tick, parameters=params)["signal"] is not None
    assert rules.evaluate_next_day_exit(tick, parameters=params)["signal"] is None


@pytest.mark.asyncio
async def test_profile_persists_and_is_the_backtest_baseline(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'portfolio.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def database():
        async with sessions() as db:
            yield db

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = database
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            url = "/api/portfolio/exit-tracking"
            assert (await client.get(url)).json()["parameters"] == DEFAULT_EXIT_TRACKING.model_dump()
            saved = ExitTrackingParameters(weak_wait_minutes=7)
            assert (await client.put(url, json=saved.model_dump())).status_code == 200
            assert (await client.get(url)).json()["parameters"] == saved.model_dump()
            payload = ExitBacktestRequest(
                csv_text=make_csv([(date(2026, 11, 26), [Decimal("9.50")] * 6)]),
                experiment=ExitTrackingParameters(weak_wait_minutes=2), horizon_minutes=5,
            ).model_dump(mode="json")
            response = await client.post("/api/portfolio/exit-backtest", json=payload)
            assert response.status_code == 200, response.text
            assert response.json()["baseline"]["parameters"] == saved.model_dump()
            assert response.json()["baseline"]["valued_at_end"] == 1
            assert response.json()["experiment"]["triggered"] == 1
            assert (await client.get(url)).json()["parameters"] == saved.model_dump()
    finally:
        await engine.dispose()
