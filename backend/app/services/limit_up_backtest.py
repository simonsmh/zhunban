from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from decimal import Decimal, DecimalException
from typing import Any

from cachetools import TTLCache
import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.market_archive import (
    MinuteKey, PoolSource, archived_minute_dates, archived_minutes, archived_pool_links, archived_pools,
)
from app.engine.calculator import calc_limit_up_price
from app.engine.exit_backtest import (
    STOCK_CODE, Entry, ExcludedPosition, ExitBacktestRequest, LimitUpBacktestCoverage, LimitUpDayCoverage,
    LimitUpSelection, PositionExclusionReason, SimulatedEntry,
)
from app.engine.position_tracking import EXIT_START
from app.services.adapters import TencentMinuteSession, fetch_eastmoney_closing_limit_ups
from app.services.fuyao import FuyaoMarketData, SHANGHAI
from app.services.portfolio_backtest import BacktestMarketUnavailable, fetch_backtest_quotes, recent_backtest_sessions


DEFAULT_ENTRY_SESSIONS = 4
_fuyao = FuyaoMarketData()
_closing_pools: TTLCache[date, list[dict[str, Any]]] = TTLCache(maxsize=10, ttl=300)
_recent_tapes: TTLCache[tuple[date, str], dict[date, TencentMinuteSession]] = TTLCache(maxsize=512, ttl=300)


async def closing_pool(
    client: httpx.AsyncClient, day: date, now: datetime, *, include_market_cap: bool = False,
) -> tuple[PoolSource, list[dict[str, Any]]] | None:
    rows = await _fuyao.closing_limit_up_pool(client, day, now)
    if rows is not None:
        if include_market_cap and rows:
            eastmoney = {row["c"]: row for row in await _eastmoney_pool(client, day) or []}
            # Only use the same day's valuation with a matching unadjusted closing price.
            rows = [
                {**row, "tshare": other.get("tshare")}
                if (other := eastmoney.get(row["c"])) and _buy_price(row, "fuyao") == _buy_price(other, "eastmoney")
                else row
                for row in rows
            ]
        return "fuyao", rows
    rows = await _eastmoney_pool(client, day)
    return ("eastmoney", rows) if rows is not None else None


async def _eastmoney_pool(client: httpx.AsyncClient, day: date) -> list[dict[str, Any]] | None:
    rows = _closing_pools.get(day)
    if rows is None:
        rows = await fetch_eastmoney_closing_limit_ups(client, day)
        if rows is not None:
            _closing_pools[day] = rows
    return rows


async def _load_quotes(
    client: httpx.AsyncClient, keys: set[MinuteKey], today: date, horizon: int,
) -> dict[MinuteKey, TencentMinuteSession]:
    needed: dict[str, set[date]] = {}
    for day, code in sorted(keys):
        needed.setdefault(code, set()).add(day)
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
    fresh = await fetch_backtest_quotes(client, missing) if missing else {}
    for code, tapes in fresh.items():
        if tapes:
            _recent_tapes[today, code] = tapes
    return {(day, code): tape for code, tapes in {**quotes, **fresh}.items() for day, tape in tapes.items()}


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


def is_limit_up_candidate(code: Any, name: Any, row: dict[str, Any]) -> bool:
    return (
        isinstance(code, str) and STOCK_CODE.fullmatch(code) is not None
        and isinstance(name, str) and bool(name.strip()) and "ST" not in name.upper() and not row.get("is_new")
    )


def _outside(value: Decimal, low: Decimal | None, high: Decimal | None) -> bool:
    return (low is not None and value < low) or (high is not None and value > high)


def _selection_exclusion(
    selection: LimitUpSelection, price: Decimal, row: dict[str, Any],
) -> PositionExclusionReason | None:
    if _outside(price, selection.min_price, selection.max_price):
        return "outside_price_range"
    if selection.min_market_cap_yi is None and selection.max_market_cap_yi is None:
        return None
    try:
        market_cap = Decimal(str(row.get("tshare"))) / 100_000_000
    except DecimalException:
        return "missing_market_cap"
    if not market_cap.is_finite() or market_cap <= 0:
        return "missing_market_cap"
    if _outside(market_cap, selection.min_market_cap_yi, selection.max_market_cap_yi):
        return "outside_market_cap_range"
    return None


async def prepare_limit_up_backtest(
    db: AsyncSession, request: ExitBacktestRequest, now: datetime,
) -> tuple[list[tuple[Entry, list[tuple[Decimal, Decimal]]]], LimitUpBacktestCoverage]:
    now = now.astimezone(SHANGHAI)
    selection = request.limit_up or LimitUpSelection()
    include_market_cap = selection.min_market_cap_yi is not None or selection.max_market_cap_yi is not None
    saved_links = await archived_pool_links(db)
    minute_dates = await archived_minute_dates(db)
    await db.rollback()
    async with httpx.AsyncClient() as client:
        try:
            days, recent = await recent_backtest_sessions(client, now, request.horizon_minutes, request.start_date)
        except BacktestMarketUnavailable:
            if not saved_links:
                raise
            days, recent = [], []
        next_sessions = dict(zip(days, days[1:]))
        next_sessions.update({day: following for day, following in saved_links.items() if following is not None})
        days = sorted(set(days) | saved_links.keys())
        live_available = set(recent)
        available_set = live_available | minute_dates
        available = sorted(available_set)
        available_entries = [day for day in available if next_sessions.get(day) in available_set]
        available_entry_set = set(available_entries)
        eligible = [day for day in available_entries if (
            (request.start_date is None or day >= request.start_date)
            and (request.end_date is None or day <= request.end_date)
        )]
        default_start = eligible[max(0, len(eligible) - DEFAULT_ENTRY_SESSIONS)] if eligible else None
        start = request.start_date or default_start
        end = request.end_date or (eligible[-1] if eligible else None)
        coverage = LimitUpBacktestCoverage(
            available_sessions=available, available_entry_dates=available_entries,
            included_samples=0, included_sessions=0, excluded=[], entry_days=[],
            requested_start_date=start, requested_end_date=end,
            archived_sessions=sorted(minute_dates),
        )
        if start is None or end is None:
            return [], coverage
        selected = [day for day in days if start <= day <= end]
        saved_pools = await archived_pools(db, start, end)
        await db.rollback()
        ready = [day for day in selected if day in available_entry_set and day not in saved_pools]
        pools = await asyncio.gather(*(closing_pool(client, day, now, include_market_cap=include_market_cap) for day in ready))
        pools_by_day = dict(zip(ready, pools))
        pools_by_day.update({day: (pool.source, pool.rows) for day, pool in saved_pools.items()})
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
                if not is_limit_up_candidate(code, name, row):
                    continue
                if type(streak) is not int or streak < 0:
                    coverage.excluded.append(ExcludedPosition(
                        stock_code=code, stock_name=name, buy_date=day, session_date=session, reason="invalid_entry",
                    ))
                    continue
                streak = max(streak, 1)
                if streak < selection.min_streak or (selection.max_streak is not None and streak > selection.max_streak):
                    continue
                sample_info = ExcludedPosition(
                    stock_code=code, stock_name=name, buy_date=day, session_date=session, reason="invalid_entry",
                )
                price = _buy_price(row, source)
                if price is None:
                    coverage.excluded.append(sample_info)
                elif (reason := _selection_exclusion(selection, price, row)) is not None:
                    sample_info.reason = reason
                    coverage.excluded.append(sample_info)
                else:
                    matched += 1
                    candidates.append((sample_info, price))
            coverage.entry_days.append(LimitUpDayCoverage(
                buy_date=day, session_date=session, source=source, status="loaded", matched=matched,
            ))

        keys = {(day, row.stock_code) for row, _ in candidates for day in (row.buy_date, row.session_date)}
        local_quotes = await archived_minutes(db, {key for key in keys if key[0] in minute_dates})
        await db.rollback()
        live_keys = {key for key in keys - local_quotes.keys() if key[0] in live_available}
        quotes = {**await _load_quotes(client, live_keys, today, request.horizon_minutes), **local_quotes}

    histories = []
    minutes = range(request.horizon_minutes + 1)
    for candidate, buy_price in candidates:
        entry_key = (candidate.buy_date, candidate.stock_code)
        exit_key = (candidate.session_date, candidate.stock_code)
        buy_tape = quotes.get(entry_key)
        tape = quotes.get(exit_key)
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
            coverage.archived_samples += int(entry_key in local_quotes and exit_key in local_quotes)
        if reason is not None:
            candidate.reason = reason
            coverage.excluded.append(candidate)

    coverage.included_samples = len(histories)
    coverage.included_sessions = len({entry.session_date for entry, _ in histories})
    coverage.excluded.sort(key=lambda row: (row.buy_date, row.stock_code))
    return histories, coverage
