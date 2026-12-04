from datetime import date, datetime, time
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.market_archive import archived_minutes, archived_pools
from app.db.models import Base
from app.engine.exit_backtest import ExitBacktestRequest, LimitUpSelection, run_market_backtest
from app.engine.position_tracking import DEFAULT_EXIT_TRACKING
from app.services import limit_up_archive, limit_up_backtest
from app.services.adapters import parse_tencent_minute_session
from app.services.fuyao import SHANGHAI
from app.services.portfolio_backtest import BacktestMarketUnavailable


FRIDAY = date(2026, 11, 27)
MONDAY = date(2026, 11, 30)


def _tape(previous_close: Decimal, limit_price: Decimal):
    rows = []
    turnover = Decimal(0)
    clocks = [*range(9 * 60 + 30, 11 * 60 + 31), *range(13 * 60, 15 * 60 + 1)]
    for index, minute in enumerate(clocks, 1):
        at = time(*divmod(minute, 60))
        price = limit_price - Decimal("0.10") if index == 3 else limit_price
        turnover += price * 100
        rows.append(f"{at:%H%M} {price} {index} {turnover}")
    return parse_tencent_minute_session(previous_close, rows, include_minutes=True)


@pytest.mark.asyncio
async def test_archive_catches_up_next_trading_day_and_filters_old_samples_without_live_quotes(tmp_path, monkeypatch):
    rows = [
        {"c": "600001", "n": "样本甲", "p": 11000, "tshare": 5_000_000_000, "lbc": 1},
        {"c": "600002", "n": "高价样本", "p": 22000, "tshare": 5_000_000_000, "lbc": 1},
        {"c": "600003", "n": "大市值样本", "p": 11000, "tshare": 15_000_000_000, "lbc": 1},
        {"c": "600004", "n": "缺市值样本", "p": 11000, "lbc": 1},
        {"c": "300001", "n": "非主板", "p": 11000, "lbc": 1},
    ]
    pools = AsyncMock(side_effect=lambda client, day, now, **options: ("eastmoney", rows if day == FRIDAY else []))
    monkeypatch.setattr(limit_up_archive, "closing_pool", pools)

    async def market_sessions(client, now, horizon):
        days = [date(2026, 11, 26), FRIDAY, MONDAY] if now.date() == MONDAY else [date(2026, 11, 26), FRIDAY]
        return days, days[1:]

    async def quotes(client, codes, *, include_minutes):
        assert include_minutes
        return {
            code: {FRIDAY: _tape(Decimal(20 if code == "600002" else 10), Decimal(22 if code == "600002" else 11)),
                   MONDAY: _tape(Decimal(11), Decimal("11.20"))}
            for code in codes
        }

    requested_quotes = AsyncMock(side_effect=quotes)
    monkeypatch.setattr(limit_up_archive, "recent_backtest_sessions", market_sessions)
    monkeypatch.setattr(limit_up_archive, "fetch_backtest_quotes", requested_quotes)

    path = tmp_path / "archive.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions() as db:
            assert await limit_up_archive.archive_recent_limit_ups(db, datetime.combine(FRIDAY, time(15, 5), SHANGHAI)) == 0
            assert not pools.called
            assert await limit_up_archive.archive_recent_limit_ups(db, datetime.combine(FRIDAY, time(15, 30), SHANGHAI)) == 4
            assert not (await archived_pools(db))[FRIDAY].next_trade_date
            assert not await archived_minutes(db, {(MONDAY, "600001")})
            assert await limit_up_archive.archive_recent_limit_ups(db, datetime.combine(MONDAY, time(15, 30), SHANGHAI)) == 4
            assert (await archived_pools(db))[FRIDAY].next_trade_date == MONDAY
            assert await limit_up_archive.archive_recent_limit_ups(db, datetime.combine(MONDAY, time(16, 30), SHANGHAI)) == 0
            assert requested_quotes.await_count == 2
            assert pools.await_count == 2

        monkeypatch.setattr(limit_up_backtest, "recent_backtest_sessions", AsyncMock(side_effect=BacktestMarketUnavailable("offline")))
        online_quotes = AsyncMock(side_effect=AssertionError("archived pairs must not need remote quotes"))
        monkeypatch.setattr(limit_up_backtest, "fetch_backtest_quotes", online_quotes)
        request = ExitBacktestRequest(
            source="limit_up", start_date=FRIDAY, end_date=FRIDAY, horizon_minutes=5, include_timeline=True,
            experiment=DEFAULT_EXIT_TRACKING, limit_up=LimitUpSelection(min_price=11, max_price=20, max_market_cap_yi=100),
        )
        # A new session reads the durable data after the upstream window has passed.
        async with sessions() as db:
            histories, coverage = await limit_up_backtest.prepare_limit_up_backtest(db, request, datetime(2027, 1, 5, tzinfo=SHANGHAI))
        assert [entry.code for entry, _ in histories] == ["600001"]
        assert histories[0][0].simulated_entry.filled_at == time(9, 32)
        assert coverage.archived_samples == 1
        assert coverage.archived_sessions == [FRIDAY, MONDAY]
        assert {row.stock_code: row.reason for row in coverage.excluded} == {
            "600002": "outside_price_range", "600003": "outside_market_cap_range", "600004": "missing_market_cap",
        }
        assert run_market_backtest(request, DEFAULT_EXIT_TRACKING, histories, coverage)["comparison"]["samples"] == 1
        online_quotes.assert_not_called()
    finally:
        await engine.dispose()


def test_archive_only_retains_complete_regular_session():
    complete = _tape(Decimal(10), Decimal(11))
    assert len(complete.minute_rows) == 242
    assert complete.minute_rows[-1].startswith("1500 ")
    gap = list(complete.minute_rows[:-2]) + [complete.minute_rows[-1]]
    incomplete = parse_tencent_minute_session(10, gap, include_minutes=True)
    assert incomplete.close_price == Decimal(11)
    assert not incomplete.minute_rows
