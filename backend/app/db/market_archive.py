from __future__ import annotations

import asyncio
import json
import zlib
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from typing import Any, Literal, cast

from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ArchivedLimitUpPool, ArchivedStockMinutes
from app.services.adapters import TencentMinuteSession, parse_tencent_minute_session


PoolSource = Literal["fuyao", "eastmoney"]
MinuteKey = tuple[date, str]
QUERY_BATCH_SIZE = 400


@dataclass(frozen=True, slots=True)
class ArchivedPool:
    trade_date: date
    next_trade_date: date | None
    source: PoolSource
    rows: list[dict[str, Any]]


async def archived_pools(
    db: AsyncSession, start: date | None = None, end: date | None = None,
) -> dict[date, ArchivedPool]:
    query = select(ArchivedLimitUpPool)
    if start is not None:
        query = query.where(ArchivedLimitUpPool.trade_date >= start)
    if end is not None:
        query = query.where(ArchivedLimitUpPool.trade_date <= end)
    return {
        row.trade_date: ArchivedPool(row.trade_date, row.next_trade_date, cast(PoolSource, row.source), json.loads(row.rows_json))
        for row in await db.scalars(query)
    }


async def archived_minute_dates(db: AsyncSession) -> set[date]:
    return set(await db.scalars(select(ArchivedStockMinutes.trade_date).distinct()))


async def archived_pool_links(db: AsyncSession) -> dict[date, date | None]:
    result = await db.execute(select(ArchivedLimitUpPool.trade_date, ArchivedLimitUpPool.next_trade_date))
    return {day: following for day, following in result}


async def archived_minute_keys(db: AsyncSession, dates: set[date]) -> set[MinuteKey]:
    result = await db.execute(
        select(ArchivedStockMinutes.trade_date, ArchivedStockMinutes.stock_code)
        .where(ArchivedStockMinutes.trade_date.in_(dates)),
    )
    return {(day, code) for day, code in result}


# Minutes are immutable and public. Share decoded data, never an account’s selection or outcome.
@lru_cache(maxsize=1536)
def _decode_tape(payload: bytes) -> TencentMinuteSession:
    previous_close, *minutes = zlib.decompress(payload).decode("ascii").splitlines()
    return parse_tencent_minute_session(previous_close, minutes)


def _decode_minutes(rows: list[tuple[date, str, bytes]]) -> dict[MinuteKey, TencentMinuteSession]:
    return {(day, code): _decode_tape(payload) for day, code, payload in rows}


async def archived_minutes(db: AsyncSession, keys: set[MinuteKey]) -> dict[MinuteKey, TencentMinuteSession]:
    wanted = sorted(keys)
    rows = []
    for offset in range(0, len(wanted), QUERY_BATCH_SIZE):
        query = select(ArchivedStockMinutes.trade_date, ArchivedStockMinutes.stock_code, ArchivedStockMinutes.minute_data)
        predicate = tuple_(ArchivedStockMinutes.trade_date, ArchivedStockMinutes.stock_code)
        result = await db.execute(query.where(predicate.in_(wanted[offset:offset + QUERY_BATCH_SIZE])))
        rows.extend((day, code, payload) for day, code, payload in result)
    return await asyncio.to_thread(_decode_minutes, rows) if rows else {}


async def save_archived_pools(db: AsyncSession, pools: list[ArchivedPool]) -> None:
    if not pools:
        return
    insert = postgres_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    stmt = insert(ArchivedLimitUpPool).values([
        {"trade_date": pool.trade_date, "next_trade_date": pool.next_trade_date, "source": pool.source,
         "rows_json": json.dumps(pool.rows, ensure_ascii=False, separators=(",", ":"))}
        for pool in pools
    ])
    await db.execute(stmt.on_conflict_do_update(index_elements=["trade_date"], set_={
        "next_trade_date": func.coalesce(ArchivedLimitUpPool.next_trade_date, stmt.excluded.next_trade_date),
    }))
    await db.commit()


async def save_archived_minutes(db: AsyncSession, tapes: dict[MinuteKey, TencentMinuteSession]) -> int:
    rows = [
        {"trade_date": day, "stock_code": code,
         "minute_data": zlib.compress("\n".join((str(tape.prev_close), *tape.minute_rows)).encode("ascii"))}
        for (day, code), tape in tapes.items()
        if tape.minute_rows and tape.prev_close is not None and tape.close_price is not None
    ]
    insert = postgres_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    for offset in range(0, len(rows), QUERY_BATCH_SIZE):
        stmt = insert(ArchivedStockMinutes).values(rows[offset:offset + QUERY_BATCH_SIZE])
        await db.execute(stmt.on_conflict_do_nothing(index_elements=["trade_date", "stock_code"]))
        await db.commit()
    return len(rows)
