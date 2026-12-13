from __future__ import annotations

import asyncio
from datetime import date, datetime, time

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.market_archive import (
    ArchivedPool, archived_minute_keys, archived_pools, save_archived_minutes, save_archived_pools,
)
from app.services.transport import provider_tls
from app.services.fuyao import SHANGHAI
from app.services.limit_up_backtest import break_pool, closing_pool, is_limit_up_candidate, repair_archived_caps
from app.services.portfolio_backtest import fetch_backtest_quotes, recent_backtest_sessions


ARCHIVE_AFTER_CLOSE = time(15, 10)
QUOTE_BATCH_SIZE = 36


async def archive_recent_limit_ups(db: AsyncSession, now: datetime) -> int:
    """Catch up closed market sessions while they are still in the free minute feed."""
    now = now.astimezone(SHANGHAI)
    today = now.date()
    async with httpx.AsyncClient(verify=provider_tls()) as client:
        days, recent = await recent_backtest_sessions(client, now, 30)
        closed = {day for day in recent if day < today or (day == today and now.time() >= ARCHIVE_AFTER_CLOSE)}
        if not closed:
            return 0
        next_sessions = dict(zip(days, days[1:]))
        previous = {day for day, following in next_sessions.items() if following in closed}
        pools = await archived_pools(db, min(closed | previous), max(closed))
        present = await archived_minute_keys(db, closed)
        await db.rollback()

        missing_pools = sorted(closed - pools.keys())
        pulled = await asyncio.gather(*(closing_pool(client, day, now, include_market_cap=True) for day in missing_pools))
        changes = []
        for day, result in zip(missing_pools, pulled):
            if result is not None:
                source, rows = result
                changes.append(ArchivedPool(day, next_sessions.get(day), source, rows))
        for day, pool in pools.items():
            following = next_sessions.get(day)
            if pool.next_trade_date is None and following is not None:
                changes.append(ArchivedPool(day, following, pool.source, pool.rows))
        await save_archived_pools(db, changes)
        pools.update({pool.trade_date: pool for pool in changes})

        needed: dict[str, set[date]] = {}
        for pool in pools.values():
            wanted = closed.intersection((pool.trade_date, pool.next_trade_date))
            if not wanted:
                continue
            broken = await break_pool(client, pool.trade_date, now)
            for row in pool.rows + (broken["rows"] if broken else []):
                code = row.get("c")
                if is_limit_up_candidate(code, row.get("n"), row):
                    for day in wanted:
                        if (day, code) not in present:
                            needed.setdefault(code, set()).add(day)

        codes = sorted(needed)
        saved = 0
        for offset in range(0, len(codes), QUOTE_BATCH_SIZE):
            quotes = await fetch_backtest_quotes(client, codes[offset:offset + QUOTE_BATCH_SIZE], include_minutes=True)
            saved += await save_archived_minutes(db, {
                (day, code): tape for code, days in quotes.items() for day, tape in days.items() if day in needed[code]
            })
        # Prioritize time-limited minute tapes before revisiting older valuation gaps.
        await repair_archived_caps(db, client, pools)
        return saved
