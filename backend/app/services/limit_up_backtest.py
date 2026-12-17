from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal, DecimalException
from functools import lru_cache
from typing import Any
from unicodedata import normalize

from cachetools import TTLCache
import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.datasets import read_dataset, read_datasets, save_dataset
from app.db.market_archive import (
    ArchivedPool, MinuteKey, PoolSource, archived_minute_dates, archived_minutes, archived_pool_links, archived_pools,
    replay_minutes, save_break_caps, save_pool_caps,
)
from app.engine.calculator import calc_limit_up_price
from app.engine.exit_backtest import (
    STOCK_CODE, Entry, ExcludedPosition, ExitBacktestRequest, LimitUpBacktestCoverage, LimitUpDayCoverage,
    LimitUpSelection, PositionExclusionReason, SimulatedEntry,
)
from app.engine.position_tracking import EXIT_START
from app.services.adapters import TencentMinuteSession, fetch_eastmoney_closing_limit_ups
from app.services.etf_board import etf_board
from app.services.fuyao import FuyaoMarketData, SHANGHAI
from app.services.data_sources import Provider, closed_session, first_accepted
from app.services.transport import provider_tls
from app.services.portfolio_backtest import BacktestMarketUnavailable, fetch_backtest_quotes, recent_backtest_sessions


DEFAULT_ENTRY_SESSIONS = 4
_fuyao = FuyaoMarketData()
_closing_pools: TTLCache[tuple[date, bool], list[dict[str, Any]] | None] = TTLCache(maxsize=64, ttl=300)
_recent_tapes: TTLCache[tuple[date, str], dict[date, TencentMinuteSession]] = TTLCache(maxsize=512, ttl=300)


async def closing_pool(
    client: httpx.AsyncClient, day: date, now: datetime, *, include_market_cap: bool = False,
) -> tuple[PoolSource, list[dict[str, Any]]] | None:
    async def east():
        # Historic empty pages can mean an expired provider window.
        return (await _eastmoney_pool(client, day)) or None

    result = await first_accepted((Provider.FUYAO, lambda: _fuyao.closing_limit_up_pool(client, day, now)),
                                  (Provider.EASTMONEY, east), accept=lambda rows: rows is not None)
    if not result:
        return None
    provider, rows = result
    if provider == Provider.FUYAO:
        if include_market_cap and rows:
            rows = await _supplement_caps(client, day, "fuyao", rows)
        return "fuyao", rows
    return "eastmoney", rows


@lru_cache(maxsize=64)
def _pool_lock(day: date, broken: bool) -> asyncio.Lock:
    return asyncio.Lock()


async def _eastmoney_pool(
    client: httpx.AsyncClient, day: date, *, broken: bool = False,
) -> list[dict[str, Any]] | None:
    key = (day, broken)
    # Collapse simultaneous replays and cache failures briefly as well as successes.
    async with _pool_lock(day, broken):
        if key not in _closing_pools:
            _closing_pools[key] = await fetch_eastmoney_closing_limit_ups(client, day, broken=broken)
        return _closing_pools[key]


def _cap(value: Any) -> Decimal | None:
    try:
        amount = Decimal(str(value))
        return amount if amount.is_finite() and amount > 0 else None
    except DecimalException:
        return None


def _needs_cap(row: dict[str, Any]) -> bool:
    return _cap(row.get("tshare")) is None or (not row.get("broken") and _cap(row.get("ltsz")) is None)


def _same_close(row: dict[str, Any], source: PoolSource, other: dict[str, Any]) -> bool:
    # Some feeds use full-width A/B suffixes. A different name at the same price
    # is not a safe match, nor are two missing prices.
    price = _buy_price(row, source)
    return (price is not None and price == _buy_price(other, "eastmoney")
            and normalize("NFKC", str(row.get("n"))).strip() == normalize("NFKC", str(other.get("n"))).strip())


async def _supplement_caps(
    client: httpx.AsyncClient, day: date, source: PoolSource, rows: list[dict[str, Any]], *, broken: bool = False,
) -> list[dict[str, Any]]:
    """Keep the original pool and all its prices. Only fill missing dated valuation fields."""
    alternate = await _eastmoney_pool(client, day, broken=broken)
    if not alternate:
        return rows
    east = {row["c"]: row for row in alternate}
    fields = ("tshare",) if broken else ("tshare", "ltsz")
    updated = list(rows)
    for index, row in enumerate(rows):
        other = east.get(row["c"])
        if not other or not _needs_cap(row) or not _same_close(row, source, other):
            continue
        if broken and row.get("ztp") is not None and row["ztp"] != other.get("ztp"):
            continue
        if any(_cap(row.get(k)) is not None and _cap(row[k]) != _cap(other.get(k)) for k in fields):
            continue
        additions = {k: other[k] for k in fields if _cap(row.get(k)) is None and _cap(other.get(k)) is not None}
        if additions:
            updated[index] = {**row, **additions}
    return updated


async def repair_archived_caps(
    db: AsyncSession, client: httpx.AsyncClient, pools: dict[date, ArchivedPool],
) -> None:
    if not get_settings().enable_live_upstream:
        return
    # Bound cold fetches even on a long historical replay. No database transaction
    # stays open while waiting for the provider.
    pending = []
    cold = 0
    for day in sorted(pools, reverse=True):
        pool = pools[day]
        if not any(_needs_cap(row) for row in pool.rows):
            continue
        if (day, False) not in _closing_pools:
            if cold >= 2:
                continue
            cold += 1
        pending.append(pool)
    results = await asyncio.gather(*(
        _supplement_caps(client, pool.trade_date, pool.source, pool.rows) for pool in pending
    ))
    for pool, rows in zip(pending, results):
        if rows != pool.rows:
            await save_pool_caps(db, pool, rows)
            pools[pool.trade_date] = replace(pool, rows=rows)


async def break_pool(client: httpx.AsyncClient, day: date, now: datetime, *, repair_caps: bool = True) -> dict | None:
    """Collect securities that touched a limit but closed below it. Keep the raw close for tape checks."""
    key = f"limit.break.v1.{day}"
    stored = await read_dataset(key)
    can_fetch = get_settings().enable_live_upstream and closed_session(day, now)
    if stored and stored.get("date") == day.isoformat():
        if repair_caps and can_fetch and any(_needs_cap(row) for row in stored["rows"]):
            rows = await _supplement_caps(client, day, "fuyao", stored["rows"], broken=True)
            if rows != stored["rows"]:
                updated = {**stored, "rows": rows, "supplemented": not any(_needs_cap(r) for r in rows)}
                await save_break_caps(key, stored, updated)
                return updated
        return stored
    if not can_fetch:
        return None
    primary, alternate = await asyncio.gather(
        _fuyao._limit_pool(client, "break", day, now, for_archive=True),
        _eastmoney_pool(client, day, broken=True),
    )
    if primary is None and not alternate:
        # Empty historic Eastmoney pages may indicate an expired provider window.
        return None
    east = {row["c"]: row for row in alternate or []}
    candidates = {row["c"]: row for row in primary or []}
    rows = []
    for code in sorted(candidates.keys() | east.keys()):
        quote, other = candidates.get(code), east.get(code)
        base = quote or other
        if not base or not is_limit_up_candidate(code, base.get("n"), base):
            continue
        if quote and other and not _same_close(quote, "fuyao", other):
            return None
        price = _buy_price(base, "fuyao" if quote else "eastmoney")
        if price is None:
            return None
        rows.append({"c": code, "n": base["n"], "close_price": str(price), "broken": True,
                     "ztp": other.get("ztp") if other else None,
                     "tshare": other.get("tshare") if other else None})
    result = {"date": day.isoformat(), "rows": rows, "source": "fuyao" if primary is not None else "eastmoney",
              "supplemented": bool(alternate) and not any(_needs_cap(r) for r in rows)}
    await save_dataset(key, result)
    return result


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


async def prior_close_references(
    db: AsyncSession, codes: list[str], signal: date, target: date,
) -> dict[str, tuple[Decimal, float, str]]:
    """Only for preparing the following session. Never a source for an auction, trade or live signal."""
    now = datetime.now(SHANGHAI)
    if ((target <= now.date() and (target != now.date() or now.time() >= time(9, 25)))
            or signal >= target or target not in etf_board.calendar
            or max((d for d in etf_board.calendar if d < target), default=None) != signal):
        return {}
    pool = (await archived_pools(db, signal, signal)).get(signal)
    if not pool or pool.next_trade_date not in (None, target):
        return {}
    tapes = await archived_minutes(db, {(signal, code) for code in codes})
    verified = {}
    for row in pool.rows:
        code = row.get("c")
        tape = tapes.get((signal, code))
        if (not tape or not tape.prev_close or not is_limit_up_candidate(code, row.get("n"), row)
                or type(row.get("lbc")) is not int or row["lbc"] < 2):
            continue
        price = _buy_price(row, pool.source)
        if price is None or tape.close_price != price or price != calc_limit_up_price(tape.prev_close):
            continue
        try:
            cap, total = Decimal(str(row.get("ltsz"))), Decimal(str(row.get("tshare")))
            if not cap.is_finite() or not total.is_finite() or not (
                1_000_000 <= min(cap, total) <= max(cap, total) <= 100_000_000_000_000
            ):
                continue
            # The upstream share counts sometimes differ by single digits. Never accept
            # an excess of ten shares or a visible difference at 0.01 亿 precision.
            if cap > total and (cap - total >= price * 10 or round(cap / 10**8, 2) != round(total / 10**8, 2)):
                continue
        except DecimalException:
            continue
        label = "同花顺收盘池" if pool.source == "fuyao" else "东财收盘池"
        verified[code] = price, float(round(cap / 100_000_000, 2)), f"{label}、东财流通市值、腾讯收盘核价"
    return verified


def _outside(value: Decimal, low: Decimal | None, high: Decimal | None) -> bool:
    return (low is not None and value < low) or (high is not None and value > high)


def _selection_exclusion(
    selection: LimitUpSelection, price: Decimal, row: dict[str, Any], closing: Decimal,
) -> PositionExclusionReason | None:
    if _outside(price, selection.min_price, selection.max_price):
        return "outside_price_range"
    if selection.min_market_cap_yi is None and selection.max_market_cap_yi is None:
        return None
    try:
        # Market cap at the limit, using that session’s outstanding shares for both groups.
        market_cap = Decimal(str(row.get("tshare"))) * price / closing / 100_000_000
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
    async with AsyncExitStack() as resources:
        client: httpx.AsyncClient | None = None

        async def upstream() -> httpx.AsyncClient:
            nonlocal client
            if client is None:
                # A complete archive needs no HTTP client. On a cache miss keep
                # synchronous CA bundle loading off the event loop.
                tls = await asyncio.to_thread(provider_tls)
                client = await resources.enter_async_context(httpx.AsyncClient(verify=tls))
            return client

        today = now.date()
        window_end = datetime.combine(today, EXIT_START, SHANGHAI) + timedelta(minutes=request.horizon_minutes)
        calendar = [d for d in etf_board.verified_calendar(today) if d <= today]
        latest = [d for d in calendar if d < today or now >= window_end][-5:]
        if not get_settings().enable_live_upstream:
            # Offline replay must stay inside the portable dataset. In particular, never replace
            # its historical range with the newest five sessions returned by a live provider.
            days, recent = [], []
        elif (len(latest) == 5 and set(latest) <= minute_dates and set(latest[:-1]) <= saved_links.keys()
                and (not request.start_date or request.start_date >= calendar[0])):
            # The current exchange calendar and immutable archives already cover this window.
            # No upstream request for each tweak to a filter. Missing individual tapes may still be retried.
            days, recent = calendar, latest
        else:
            try:
                days, recent = await recent_backtest_sessions(
                    await upstream(), now, request.horizon_minutes, request.start_date,
                )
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
            archived_sessions=sorted(minute_dates), include_broken=selection.include_broken,
        )
        if start is None or end is None:
            return [], coverage
        selected = [day for day in days if start <= day <= end]
        previous = {following: prev for prev, following in next_sessions.items()}
        saved_pools = await archived_pools(db, previous.get(start, start), end)
        await db.rollback()
        if include_market_cap and get_settings().enable_live_upstream:
            requested = {d: saved_pools[d] for d in selected if d in saved_pools and d in available_entry_set
                         and any(_needs_cap(r) for r in saved_pools[d].rows)}
            if requested:
                await repair_archived_caps(db, await upstream(), requested)
                saved_pools.update(requested)
        ready = [day for day in selected if day in available_entry_set and day not in saved_pools
                 and get_settings().enable_live_upstream]
        pools_by_day = {}
        if ready:
            market = await upstream()
            pools = await asyncio.gather(*(
                closing_pool(market, day, now, include_market_cap=include_market_cap) for day in ready
            ))
            pools_by_day.update(zip(ready, pools))
        pools_by_day.update({day: (pool.source, pool.rows) for day, pool in saved_pools.items()})

        break_keys = tuple(f"limit.break.v1.{d}" for d in selected if d in available_entry_set)
        stored_breaks = await read_datasets(break_keys) if selection.include_broken and break_keys else {}
        candidates: list[tuple[ExcludedPosition, Decimal, dict[str, Any]]] = []
        match_by_day: dict[date, LimitUpDayCoverage] = {}
        for day in selected:
            session = next_sessions.get(day)
            pool = pools_by_day.get(day)
            if day not in available_entry_set or session is None:
                if day not in available_set:
                    missing = "entry"
                elif session is None or (session == today and now < window_end):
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
            broken = stored_breaks.get(f"limit.break.v1.{day}")
            if selection.include_broken:
                repair = include_market_cap and day in live_available
                if (not broken or broken.get("date") != day.isoformat()
                        or (repair and any(_needs_cap(r) for r in broken["rows"]))):
                    broken = (await break_pool(await upstream(), day, now, repair_caps=repair)
                              if get_settings().enable_live_upstream else None)
            if selection.include_broken and broken is None:
                coverage.entry_days.append(LimitUpDayCoverage(
                    buy_date=day, session_date=session, status="missing_break_pool",
                ))
                continue
            day_stats = LimitUpDayCoverage(
                buy_date=day, session_date=session, source=source, status="loaded", matched=0,
                break_source=broken["source"] if broken else None,
            )
            coverage.entry_days.append(day_stats)
            match_by_day[day] = day_stats
            # A broken stock's attempted streak is yesterday's confirmed streak plus today's touch.
            # Do not infer a streak when the user's filter needs a previous pool we cannot verify.
            prior_streaks = None
            restrict_streak = selection.min_streak > 1 or selection.max_streak is not None
            if broken and restrict_streak and (prior := previous.get(day)):
                previous_day = saved_pools.get(prior)
                prior_pool = ((previous_day.source, previous_day.rows) if previous_day else pools_by_day.get(prior))
                if not prior_pool and get_settings().enable_live_upstream:
                    prior_pool = await closing_pool(await upstream(), prior, now)
                if prior_pool:
                    prior_streaks = {r["c"]: r.get("lbc") for r in prior_pool[1]}
            sealed_codes = {r["c"] for r in rows}
            all_rows = rows + ([r for r in broken["rows"] if r["c"] not in sealed_codes] if broken else [])
            for row in all_rows:
                code, name, streak = row.get("c"), row.get("n"), row.get("lbc")
                if not is_limit_up_candidate(code, name, row):
                    continue
                if row.get("broken"):
                    history = prior_streaks.get(code, 0) if prior_streaks is not None else None
                    streak = (history + 1 if type(history) is int and history >= 0 else None) if restrict_streak else 1
                candidate = ExcludedPosition(
                    stock_code=code, stock_name=name, buy_date=day, session_date=session, reason="invalid_entry",
                )
                if type(streak) is not int or streak < 0:
                    coverage.excluded.append(candidate)
                    continue
                streak = max(streak, 1)
                if streak < selection.min_streak or (selection.max_streak is not None and streak > selection.max_streak):
                    continue
                closing = _buy_price(row, "fuyao" if row.get("broken") else source)
                if closing is None:
                    coverage.excluded.append(candidate)
                    continue
                candidates.append((candidate, closing, row))

        entries = {(row.buy_date, row.stock_code) for row, _, _ in candidates}
        exits = {(row.session_date, row.stock_code) for row, _, _ in candidates}
        keys = entries | exits
        local_quotes = await replay_minutes(db, {key for key in keys if key[0] in minute_dates}, exits - entries)
        live_keys = {key for key in keys - local_quotes.keys() if key[0] in live_available}
        quotes = local_quotes
        if live_keys:
            quotes = {**await _load_quotes(await upstream(), live_keys, today, request.horizon_minutes), **local_quotes}

    histories = []
    minutes = range(request.horizon_minutes + 1)
    for candidate, close, row in candidates:
        entry_key = (candidate.buy_date, candidate.stock_code)
        exit_key = (candidate.session_date, candidate.stock_code)
        buy_tape, tape = quotes.get(entry_key), quotes.get(exit_key)
        if buy_tape is None or buy_tape.close_price is None or buy_tape.prev_close is None:
            candidate.reason = "missing_entry_market"
            coverage.excluded.append(candidate)
            continue
        buy_price = calc_limit_up_price(buy_tape.prev_close)
        sealed = not row.get("broken")
        if not sealed and close == buy_price and buy_tape.close_price == close:
            candidate.reason = "ambiguous_close"
            coverage.excluded.append(candidate)
            continue
        if (buy_tape.close_price != close or (sealed and close != buy_price) or
                (not sealed and close > buy_price) or
                (row.get("ztp") is not None and _buy_price({"p": row["ztp"]}, "eastmoney") != buy_price)):
            coverage.excluded.append(candidate)
            continue
        if reason := _selection_exclusion(selection, buy_price, row, close):
            candidate.reason = reason
            coverage.excluded.append(candidate)
            continue
        stats = match_by_day[candidate.buy_date]
        stats.matched = (stats.matched or 0) + 1
        stats.broken_matches += int(not sealed)
        if buy_tape.first_limit_touch is None or not (fill := next(
            (trade for trade in buy_tape.reopen_trades if trade.shares >= selection.shares), None,
        )):
            candidate.order_at = buy_tape.first_limit_touch
            candidate.limit_price = buy_price
            candidate.reason = "unfilled_entry"
        elif tape is None or tape.prev_close is None:
            candidate.reason = "missing_market"
        elif tape.prev_close != close:
            # Corporate actions or inconsistent prices require a separate adjustment before comparison.
            candidate.reason = "invalid_entry"
        elif any(minute not in tape.points for minute in minutes):
            candidate.reason = "incomplete_window"
        else:
            entry = Entry(
                candidate.stock_code, candidate.buy_date, candidate.session_date, buy_price, selection.shares,
                sealed, tape.prev_close, tape.points[0][0], name=candidate.stock_name,
                simulated_entry=SimulatedEntry(buy_tape.first_limit_touch, fill.at, fill.price, fill.shares),
            )
            histories.append((entry, [tape.points[minute] for minute in minutes]))
            coverage.archived_samples += int(entry_key in local_quotes and exit_key in local_quotes)
            coverage.broken_samples += int(not sealed)
            continue
        coverage.excluded.append(candidate)

    # Provider and archive iteration order can differ for stocks touching the limit in the same minute.
    histories.sort(key=lambda item: (item[0].entry_date, item[0].simulated_entry.order_at, item[0].code))
    coverage.included_samples = len(histories)
    coverage.included_sessions = len({entry.session_date for entry, _ in histories})
    coverage.excluded.sort(key=lambda row: (row.buy_date, row.stock_code))
    return histories, coverage
