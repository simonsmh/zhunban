from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from decimal import Decimal, DecimalException
from typing import Any, Literal

from cachetools import TTLCache
import httpx

from app.engine.calculator import calc_limit_up_price
from app.engine.exit_backtest import (
    STOCK_CODE, Entry, ExcludedPosition, ExitBacktestRequest, LimitUpBacktestCoverage, LimitUpDayCoverage,
    LimitUpSelection, PositionExclusionReason, SimulatedEntry,
)
from app.engine.position_tracking import EXIT_START
from app.services.adapters import TencentMinuteSession, fetch_eastmoney_closing_limit_ups
from app.services.fuyao import FuyaoMarketData, SHANGHAI
from app.services.portfolio_backtest import fetch_backtest_quotes, recent_backtest_sessions


PoolSource = Literal["fuyao", "eastmoney"]
_fuyao = FuyaoMarketData()
_closing_pools: TTLCache[date, list[dict[str, Any]]] = TTLCache(maxsize=10, ttl=300)
_recent_tapes: TTLCache[tuple[date, str], dict[date, TencentMinuteSession]] = TTLCache(maxsize=512, ttl=300)


async def _closing_pool(
    client: httpx.AsyncClient, day: date, now: datetime,
) -> tuple[PoolSource, list[dict[str, Any]]] | None:
    rows = await _fuyao.closing_limit_up_pool(client, day, now)
    if rows is not None:
        return "fuyao", rows
    rows = _closing_pools.get(day)
    if rows is None:
        rows = await fetch_eastmoney_closing_limit_ups(client, day)
        if rows is not None:
            _closing_pools[day] = rows
    return ("eastmoney", rows) if rows is not None else None


async def _load_quotes(
    client: httpx.AsyncClient, candidates: list[tuple[ExcludedPosition, Decimal]], today: date, horizon: int,
) -> dict[str, dict[date, TencentMinuteSession]]:
    needed: dict[str, set[date]] = {}
    for candidate, _ in candidates:
        needed.setdefault(candidate.stock_code, set()).add(candidate.session_date)
    quotes = {}
    missing = []
    for code, sessions in needed.items():
        cached = _recent_tapes.get((today, code))
        if cached and all(
            day in cached and cached[day].prev_close is not None
            and all(minute in cached[day].points for minute in range(horizon + 1))
            for day in sessions
        ):
            quotes[code] = cached
        else:
            missing.append(code)
    fresh = await fetch_backtest_quotes(client, missing)
    for code, tapes in fresh.items():
        if tapes:
            _recent_tapes[today, code] = tapes
    return {**quotes, **fresh}


def _buy_price(row: dict[str, Any], source: PoolSource) -> Decimal | None:
    raw = row.get("close_price" if source == "fuyao" else "p")
    try:
        price = Decimal(str(raw))
        if not price.is_finite():
            return None
        if source == "eastmoney":
            price /= 1000
        return price if 0 < price <= 1_000_000 else None
    except DecimalException:
        return None


async def prepare_limit_up_backtest(
    request: ExitBacktestRequest, now: datetime,
) -> tuple[list[tuple[Entry, list[tuple[Decimal, Decimal]]]], LimitUpBacktestCoverage]:
    now = now.astimezone(SHANGHAI)
    selection = request.limit_up or LimitUpSelection()
    async with httpx.AsyncClient() as client:
        days, available = await recent_backtest_sessions(client, now, request.horizon_minutes, request.start_date)
        next_sessions = dict(zip(days, days[1:]))
        available_set = set(available)
        available_entries = [day for day in available if next_sessions.get(day) in available_set]
        available_entry_set = set(available_entries)
        eligible = [day for day in available_entries if (
            (request.start_date is None or day >= request.start_date)
            and (request.end_date is None or day <= request.end_date)
        )]
        start = request.start_date or (eligible[0] if eligible else None)
        end = request.end_date or (eligible[-1] if eligible else None)
        coverage = LimitUpBacktestCoverage(
            available_sessions=available, available_entry_dates=available_entries,
            included_samples=0, included_sessions=0, excluded=[], entry_days=[],
            requested_start_date=start, requested_end_date=end,
        )
        if start is None or end is None:
            return [], coverage
        selected = [day for day in days if start <= day <= end]
        ready = [day for day in selected if day in available_entry_set]
        pools = await asyncio.gather(*(_closing_pool(client, day, now) for day in ready))
        pools_by_day = dict(zip(ready, pools))
        today = now.date()
        observation_end = datetime.combine(today, EXIT_START, SHANGHAI) + timedelta(minutes=request.horizon_minutes)

        candidates: list[tuple[ExcludedPosition, Decimal]] = []
        for day in selected:
            session = next_sessions.get(day)
            pool = pools_by_day.get(day)
            if day not in available_entry_set or session is None:
                if day not in available_set:
                    missing = "entry"
                elif session is None or (session == today and now < observation_end):
                    missing = "pending_exit"
                else:
                    missing = "exit"
                coverage.entry_days.append(LimitUpDayCoverage(
                    buy_date=day, session_date=session, status="unavailable_session", missing_minutes=missing,
                ))
                continue
            if pool is None:
                coverage.entry_days.append(LimitUpDayCoverage(
                    buy_date=day, session_date=session, status="missing_pool",
                ))
                continue
            source, rows = pool
            matched = 0
            for row in rows:
                code, name, streak = row.get("c"), row.get("n"), row.get("lbc")
                if not isinstance(code, str) or not STOCK_CODE.fullmatch(code):
                    continue
                if not isinstance(name, str) or not name.strip() or "ST" in name.upper() or row.get("is_new"):
                    continue
                if type(streak) is not int or streak < 0:
                    coverage.excluded.append(ExcludedPosition(
                        stock_code=code, stock_name=name, buy_date=day, session_date=session, reason="invalid_entry",
                    ))
                    continue
                streak = max(streak, 1)
                if streak < selection.min_streak or (selection.max_streak is not None and streak > selection.max_streak):
                    continue
                matched += 1
                sample_info = ExcludedPosition(
                    stock_code=code, stock_name=name, buy_date=day, session_date=session, reason="invalid_entry",
                )
                price = _buy_price(row, source)
                if price is None:
                    coverage.excluded.append(sample_info)
                else:
                    candidates.append((sample_info, price))
            coverage.entry_days.append(LimitUpDayCoverage(
                buy_date=day, session_date=session, source=source, status="loaded", matched=matched,
            ))

        quotes = await _load_quotes(client, candidates, now.date(), request.horizon_minutes)

    histories = []
    minutes = range(request.horizon_minutes + 1)
    for candidate, buy_price in candidates:
        tapes = quotes[candidate.stock_code]
        buy_tape = tapes.get(candidate.buy_date)
        tape = tapes.get(candidate.session_date)
        reason: PositionExclusionReason | None = None
        if buy_tape is None or buy_tape.close_price is None or buy_tape.prev_close is None:
            reason = "missing_entry_market"
        elif buy_tape.close_price != buy_price or calc_limit_up_price(buy_tape.prev_close) != buy_price:
            reason = "invalid_entry"
        elif buy_tape.first_limit_touch is None or not (fill := next(
            (trade for trade in buy_tape.reopen_trades if trade.shares >= selection.shares), None,
        )):
            candidate.order_at = buy_tape.first_limit_touch
            candidate.limit_price = buy_price
            reason = "unfilled_entry"
        elif tape is None or tape.prev_close is None:
            reason = "missing_market"
        elif any(minute not in tape.points for minute in minutes):
            reason = "incomplete_window"
        else:
            entry = Entry(
                candidate.stock_code, candidate.buy_date, candidate.session_date, buy_price, selection.shares,
                True, tape.prev_close, tape.points[0][0],
                name=candidate.stock_name,
                simulated_entry=SimulatedEntry(buy_tape.first_limit_touch, fill.at, fill.price, fill.shares),
            )
            histories.append((entry, [tape.points[minute] for minute in minutes]))
        if reason is not None:
            candidate.reason = reason
            coverage.excluded.append(candidate)

    coverage.included_samples = len(histories)
    coverage.included_sessions = len({entry.session_date for entry, _ in histories})
    coverage.excluded.sort(key=lambda row: (row.buy_date, row.stock_code))
    return histories, coverage
