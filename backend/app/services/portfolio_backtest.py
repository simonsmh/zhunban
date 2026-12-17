from __future__ import annotations

import asyncio
import re
from bisect import bisect_right
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Position
from app.engine.exit_backtest import (
    STOCK_CODE, Entry, ExcludedPosition, ExitBacktestRequest, PositionBacktestCoverage, PositionExclusionReason,
)
from app.engine.position_tracking import EXIT_START
from app.services.transport import provider_tls
from app.services.adapters import (
    TencentMinuteSession, fetch_tencent_recent_sessions, fetch_tencent_recent_trading_days, to_tencent_symbol,
)
from app.services.fuyao import FuyaoMarketData, SHANGHAI
from app.services.data_sources import closed_session
from app.services.seed_data import is_demo_position


SHANGHAI_INDEX = "sh000001"
_position_code = re.compile(r"(?:SH|SZ|[01]\.)?([0-9]{6})(?:\.(?:SH|SZ))?", re.IGNORECASE)
_fuyao = FuyaoMarketData()


class BacktestMarketUnavailable(ValueError):
    pass


async def _trading_days(client: httpx.AsyncClient, today: date, start_date: date | None = None) -> set[date]:
    recent_start = today - timedelta(days=45)
    start = min(recent_start, start_date or recent_start)
    days = await _fuyao.trading_days(client, start, today)
    if len(days) >= 2:
        return days
    # The benchmark index trades on the same sessions as the A-share market.
    # Pull daily bars for the requested calendar even when minute data starts much later.
    count = 35 if start == recent_start else min(800, (today - start).days + 1)
    fallback = await fetch_tencent_recent_trading_days(client, count=count)
    return days | {day for day in fallback if day <= today}


async def recent_backtest_sessions(
    client: httpx.AsyncClient, now: datetime, horizon: int,
    start_date: date | None = None,
) -> tuple[list[date], list[date]]:
    now = now.astimezone(SHANGHAI)
    today = now.date()
    until = datetime.combine(today, EXIT_START, SHANGHAI) + timedelta(minutes=horizon)
    calendar, index = await asyncio.gather(
        _trading_days(client, today, start_date),
        fetch_tencent_recent_sessions(client, SHANGHAI_INDEX),
    )
    if len(calendar) < 2 or not index:
        raise BacktestMarketUnavailable("近期交易日历或分时行情暂不可用，请稍后重试")
    completed = {
        day for day, tape in index.items()
        if horizon in tape.points and closed_session(day, now, final_at=until.time())
    }
    # The daily index can lag during the active session. The intraday window confirms this date.
    days = sorted(calendar | completed)
    return days, sorted(completed.intersection(days[1:]))


async def fetch_backtest_quotes(
    client: httpx.AsyncClient, codes: list[str], *, include_minutes: bool = False,
) -> dict[str, dict[date, TencentMinuteSession]]:
    slots = asyncio.Semaphore(12)

    async def fetch(code: str) -> tuple[str, dict[date, TencentMinuteSession]]:
        async with slots:
            symbol = to_tencent_symbol(code)
            if include_minutes:
                return code, await fetch_tencent_recent_sessions(client, symbol, include_minutes=True)
            return code, await fetch_tencent_recent_sessions(client, symbol)

    return dict(await asyncio.gather(*(fetch(code) for code in dict.fromkeys(codes))))


async def prepare_position_backtest(
    db: AsyncSession, request: ExitBacktestRequest, now: datetime,
) -> tuple[list[tuple[Entry, list[tuple[Decimal, Decimal]]]], PositionBacktestCoverage]:
    async with httpx.AsyncClient(verify=provider_tls()) as client:
        days, available = await recent_backtest_sessions(client, now, request.horizon_minutes)
        coverage = PositionBacktestCoverage(
            available_sessions=available, included_samples=0, included_sessions=0, excluded=[],
        )
        if not available:
            return [], coverage

        start = request.start_date or available[0]
        end = request.end_date or available[-1]
        targets = {day for day in days[1:] if start <= day <= end}
        if not targets:
            return [], coverage
        first_buy_date = days[days.index(min(targets)) - 1]
        positions = (await db.scalars(
            select(Position)
            .where(Position.buy_date >= first_buy_date, Position.buy_date < max(targets),
                   Position.status.in_(("OPEN", "CLOSED")))
            .order_by(Position.buy_date, Position.id)
        )).all()
        for position in positions:
            db.expunge(position)
        await db.rollback()

        available_set = set(available)
        candidates = []
        for position in positions:
            next_day = bisect_right(days, position.buy_date)
            session_date = days[next_day]
            if session_date not in targets:
                continue
            code = _position_code.fullmatch(position.stock_code.strip())
            if is_demo_position(position):
                coverage.excluded.append(_excluded(position, session_date, "demo"))
            elif (
                position.buy_date != days[next_day - 1] or not code or not STOCK_CODE.fullmatch(code[1])
                or not position.buy_price.is_finite() or position.buy_price <= 0
                or position.shares <= 0 or position.was_sealed_yesterday is None
            ):
                coverage.excluded.append(_excluded(position, session_date, "invalid_entry"))
            elif session_date not in available_set:
                coverage.excluded.append(_excluded(position, session_date, "unavailable_session"))
            else:
                candidates.append((position, code[1], session_date))

        quotes = await fetch_backtest_quotes(client, [code for _, code, _ in candidates])

    histories = []
    minutes = range(request.horizon_minutes + 1)
    for position, code, session_date in candidates:
        tape = quotes[code].get(session_date)
        if tape is None or tape.prev_close is None:
            coverage.excluded.append(_excluded(position, session_date, "missing_market"))
        elif any(minute not in tape.points for minute in minutes):
            coverage.excluded.append(_excluded(position, session_date, "incomplete_window"))
        else:
            entry = Entry(
                code, position.buy_date, session_date, position.buy_price, position.shares,
                position.was_sealed_yesterday, tape.prev_close, tape.points[0][0],
                name=position.stock_name,
            )
            histories.append((entry, [tape.points[minute] for minute in minutes]))
    coverage.included_samples = len(histories)
    coverage.included_sessions = len({entry.session_date for entry, _ in histories})
    coverage.excluded.sort(key=lambda item: (item.session_date, item.position_id))
    return histories, coverage


def _excluded(position: Position, session_date: date, reason: PositionExclusionReason) -> ExcludedPosition:
    return ExcludedPosition(
        position_id=position.id, stock_code=position.stock_code, stock_name=position.stock_name,
        buy_date=position.buy_date, session_date=session_date, reason=reason,
    )
