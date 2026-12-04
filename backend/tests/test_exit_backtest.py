from __future__ import annotations

import csv
import random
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
from app.engine import exit_backtest
from app.engine.calculator import calc_trade_fees
from app.engine.exit_backtest import (
    CSV_COLUMNS,
    Entry,
    ExitBacktestRequest,
    LimitUpBacktestCoverage,
    SimulatedEntry,
    _exit_outcome,
    _find_best_parameters,
    _load_replay,
    _parameter_grid,
    run_exit_backtest,
    run_market_backtest,
)
from app.engine.exit_timeline import build_stock_timeline, build_timeline
from app.engine.position_tracking import DEFAULT_EXIT_TRACKING, ExitTrackingParameters, decide_exit, exit_tracking_blocker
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


def test_timeline_freezes_realized_pnl_but_keeps_showing_quotes_after_exit():
    bought, session = date(2026, 12, 1), date(2026, 12, 2)
    fill = SimulatedEntry(time(9, 45), time(10), Decimal("10.95"), Decimal(1000))
    weak = Entry("600519", bought, session, Decimal(11), 100, True, Decimal(11), Decimal("10.50"), simulated_entry=fill)
    flat = Entry("000001", bought, session, Decimal(11), 100, True, Decimal(11), Decimal("11.01"), simulated_entry=fill)
    weak_quotes = [
        (Decimal(price), Decimal("10.60")) for price in ("10.50", "10.35", "10.55", "10.90", "10.80", "10.70")
    ]
    flat_quotes = [(Decimal("11.01"), Decimal("11.01"))] * 6
    params = ExitTrackingParameters(weak_wait_minutes=1)
    request = ExitBacktestRequest(source="limit_up", experiment=params, horizon_minutes=5, include_timeline=True)
    coverage = LimitUpBacktestCoverage(
        available_sessions=[session], available_entry_dates=[bought], entry_days=[],
        included_samples=2, included_sessions=1, excluded=[],
    )
    report = run_market_backtest(request, DEFAULT_EXIT_TRACKING, [(weak, weak_quotes), (flat, flat_quotes)], coverage)
    timeline_id = report["timeline_id"]
    stock = build_stock_timeline(timeline_id, "full", "experiment", 0)["frames"]
    sell = next(row for row in stock if row["operation"] == "SELL")
    assert sell["moment"] == "2026-12-02T09:31"
    assert sell["signal"] == "STOP_LOSS_NOW"
    assert stock[-1]["price"] == Decimal("10.70")
    assert stock[-1]["signal"] is None
    assert stock[-1]["pnl"] == sell["pnl"]
    final = build_timeline(timeline_id, "full", "experiment")["frames"][-1]
    assert final["pnl"]["net"] == report["experiment"]["net_pnl"]
    assert final["pnl"]["realized"] == sell["pnl"]["net"]
    assert final["pnl"]["valued"] == float(calc_trade_fees(11, "11.01", 100).net_pnl)
    assert final["pnl"]["floating"] == 0
    assert final["operations"] == {"END_MARK": 1}


def test_fixed_bracket_hits_inclusive_thresholds_and_matches_replay():
    bought, session = date(2026, 12, 2), date(2026, 12, 3)
    fill = SimulatedEntry(time(9, 45), time(10), Decimal("9.95"), Decimal(1000))
    prices = [
        ["10.39", "10.39", "10.40", "9.50", "9.50", "9.50"],
        ["9.81", "9.80", "10.42", "10.42", "10.42", "10.42"],
        ["10.20"] * 6,
    ]
    histories = [
        (Entry(code, bought, session, Decimal(10), 100, True, Decimal("9.99"), Decimal(series[0]), simulated_entry=fill),
         [(Decimal(price), Decimal("10.35")) for price in series])
        for code, series in zip(("600519", "000001", "600000"), prices)
    ]
    request = ExitBacktestRequest(
        source="limit_up", exit_policy="fixed_bracket", experiment=DEFAULT_EXIT_TRACKING,
        horizon_minutes=5, include_timeline=True,
    )
    coverage = LimitUpBacktestCoverage(
        available_sessions=[session], available_entry_dates=[bought], entry_days=[],
        included_samples=3, included_sessions=1, excluded=[],
    )
    report = run_market_backtest(request, DEFAULT_EXIT_TRACKING, histories, coverage)
    assert report["experiment"]["fixed_exit"] == {"stop_loss_pct": -2, "take_profit_pct": 4}
    assert "fixed_exit" not in report["baseline"]
    assert report["experiment"]["triggered"] == 2
    assert report["experiment"]["valued_at_end"] == 1
    timeline_id = report["timeline_id"]
    for sample, minute, signal in ((0, "09:32", "TAKE_PROFIT_FROM_ENTRY"), (1, "09:31", "STOP_LOSS_FROM_ENTRY")):
        stock = build_stock_timeline(timeline_id, "full", "experiment", sample)["frames"]
        sale = next(row for row in stock if row["operation"] == "SELL")
        assert sale["moment"] == f"2026-12-03T{minute}"
        assert sale["signal"] == signal
        assert stock[-1]["pnl"] == sale["pnl"]
    expected = sum(calc_trade_fees(10, price, 100).net_pnl for price in ("10.40", "9.80", "10.20"))
    frames = build_timeline(timeline_id, "full", "experiment")["frames"]
    assert frames[-1]["pnl"]["net"] == report["experiment"]["net_pnl"] == float(expected)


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


@pytest.mark.parametrize(("horizon", "seed"), [
    (30, DEFAULT_EXIT_TRACKING),
    (11, ExitTrackingParameters(weak_open_pct=0, strong_open_pct=0.1, weak_wait_minutes=0, flat_wait_minutes=30)),
    (5, ExitTrackingParameters(weak_open_pct=-10, strong_open_pct=10, weak_wait_minutes=30, flat_target_pct=10)),
])
def test_aggregated_optimizer_matches_minute_by_minute_replay(horizon, seed):
    rng = random.Random(horizon)
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(CSV_COLUMNS)
    opening_prices = (90, 91, 96, 97, 98, 99, 100, 100.1, 102, 103, 104, 107, 109, 110)
    histories = []
    for index, opened in enumerate(opening_prices * 4):
        minutes = list(range(horizon + 1))
        rng.shuffle(minutes)
        points = []
        for minute in minutes:
            # Deliberately include exact zero, target, and limit-up prices.
            price = Decimal(str(rng.choice([opened, 99, 100, 101, 104, 105, 106, 109, 110])))
            vwap = price + rng.choice([Decimal("-0.1"), Decimal("0"), Decimal("0.1")])
            points.append((minute, price, vwap))
            hour, clock_minute = divmod(570 + minute, 60)
            writer.writerow((
                index, "600519", "2026-11-25", "2026-11-26", "100.1234", 100 + index,
                int(index % 5 != 0), 100, opened, f"{hour:02}:{clock_minute:02}", price, vwap,
            ))
        histories.append(sorted(points))
    replay, _ = _load_replay(ExitBacktestRequest(
        csv_text=output.getvalue(), experiment=seed, horizon_minutes=horizon,
    ))
    samples = replay.samples
    assert len(samples) == len(opening_prices) * 4
    assert replay.excluded == 0
    grid = list(_parameter_grid(seed))
    best = _find_best_parameters(samples, grid)
    expected_totals = []
    for candidate in grid:
        total = 0
        for index, (sample, points) in enumerate(zip(samples, histories)):
            opened = Decimal(str(opening_prices[index % len(opening_prices)]))
            for minute, price, vwap in points:
                _, action = decide_exit(
                    float(opened - 100), float(price - 100), price < vwap, price >= 110,
                    index % 5 != 0, minute, candidate,
                )
                triggered = action not in {"HOLD", "LOCK_LIMIT_UP"}
                if triggered:
                    break
            pnl = int(calc_trade_fees("100.1234", price, 100 + index).net_pnl * 100)
            assert _exit_outcome(sample, candidate) == (pnl, triggered)
            total += pnl
        expected_totals.append(total)
    assert best == grid[expected_totals.index(max(expected_totals))]


def test_repeated_tuning_reuses_only_the_same_input_and_window(monkeypatch):
    data = make_csv([(date(2026, 11, 26), [Decimal("9.50")] * 6)])
    request = ExitBacktestRequest(csv_text=data, experiment=DEFAULT_EXIT_TRACKING, horizon_minutes=5)
    clock = exit_backtest.monotonic()
    monkeypatch.setattr(exit_backtest, "monotonic", lambda: clock)
    prepared, replay_id = _load_replay(request)
    changed_profile = ExitBacktestRequest(
        replay_id=replay_id, horizon_minutes=5, experiment=ExitTrackingParameters(weak_wait_minutes=7),
    )
    assert _load_replay(changed_profile)[0] is prepared
    for update in ({"horizon_minutes": 6}, {"start_date": date(2026, 11, 26)}):
        with pytest.raises(exit_backtest.ReplayExpired):
            _load_replay(changed_profile.model_copy(update=update))
    clock += exit_backtest.REPLAY_TTL_SECONDS + 1
    with pytest.raises(exit_backtest.ReplayExpired):
        _load_replay(changed_profile)
    assert _load_replay(request)[0] is not prepared
    assert _load_replay(changed_profile)[1] == replay_id


def test_optimizer_preserves_seed_when_every_candidate_ties():
    data = make_csv([(date(2026, 11, 26), [Decimal("9.50")] * 6)])
    replay, _ = _load_replay(ExitBacktestRequest(
        csv_text=data, experiment=DEFAULT_EXIT_TRACKING, horizon_minutes=5,
    ))
    grid = list(_parameter_grid(DEFAULT_EXIT_TRACKING))
    assert _find_best_parameters(replay.samples, grid) == DEFAULT_EXIT_TRACKING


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
            config = (await client.get(url)).json()
            assert config["parameters"] == DEFAULT_EXIT_TRACKING.model_dump()
            preset = config["limit_up_defensive_preset"]
            assert preset["exit_policy"] == "fixed_bracket"
            assert preset["horizon_minutes"] == 30
            assert preset["selection"] == {
                "min_streak": 1, "max_streak": None, "shares": 100, "min_price": "5", "max_price": "50",
                "min_market_cap_yi": "20", "max_market_cap_yi": "180",
            }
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
            replay = {**payload, "replay_id": response.json()["replay_id"]}
            del replay["csv_text"]
            repeated = await client.post("/api/portfolio/exit-backtest", json=replay)
            assert repeated.status_code == 200, repeated.text
            assert repeated.json() == response.json()
            expired = await client.post("/api/portfolio/exit-backtest", json={**replay, "replay_id": "0" * 64})
            assert expired.status_code == 410
            mixed = await client.post("/api/portfolio/exit-backtest", json={**replay, "csv_text": payload["csv_text"]})
            assert mixed.status_code == 422
            assert (await client.get(url)).json()["parameters"] == saved.model_dump()
    finally:
        await engine.dispose()
