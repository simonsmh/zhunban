"""Bounded, best-effort telemetry for the 09:25 cron only. Never inspect plan rows."""
from __future__ import annotations

import asyncio
from collections import deque
from datetime import date, datetime, timedelta
import logging
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.db.models import AUCTION_COUNTERS, auction_audit_days as table
from app.db.session import engine

logger = logging.getLogger(__name__)
SHANGHAI = ZoneInfo("Asia/Shanghai")
RETENTION = 7
SLOTS = 15


def _start(today: date) -> date:
    return today - timedelta(days=RETENTION - 1)


async def prune() -> None:
    try:
        async with asyncio.timeout(2), engine.begin() as conn:
            today = datetime.now(SHANGHAI).date()
            await conn.execute(delete(table).where(table.c.trade_date < _start(today)))
    except Exception:
        logger.warning("auction_audit outcome=cleanup_error")


def _upsert(dialect: str, day: date, counts: dict[str, int]):
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    stmt = insert(table).values(trade_date=day, **counts)
    # Multiple workers can hit the same interval. Only the scheduler's coverage
    # is de-duplicated; operator counts describe actual work, not unique stocks.
    changes = {k: table.c[k] + stmt.excluded[k] for k in counts if k != "slots"}
    if "slots" in counts:
        changes["slots"] = table.c.slots.bitwise_or(stmt.excluded.slots)
    return stmt.on_conflict_do_update(index_elements=[table.c.trade_date], set_=changes)


class AuctionAudit:
    """Serialize small DB writes off the capture path, and bound shutdown on outages."""

    def __init__(self) -> None:
        self.enabled = False
        self._pending: deque[tuple[date, dict[str, int]]] = deque()
        self._writer: asyncio.Task | None = None

    def heartbeat(self, now: datetime) -> None:
        if now.weekday() < 5 and now.hour == 9 and 25 <= now.minute < 30:
            slot = (now.minute - 25) * 3 + now.second // 20
            self.add(now.date(), slots=1 << slot)

    def add(self, day: date, **counts: int) -> None:
        if not self.enabled:
            return
        if (not counts or len(self._pending) >= 64 or any(
            (k != "slots" and k not in AUCTION_COUNTERS) or type(v) is not int or v < 0
            for k, v in counts.items()
        )):
            logger.warning("auction_audit outcome=dropped")
            return
        self._pending.append((day, counts))
        if self._writer is None or self._writer.done():
            self._writer = asyncio.create_task(self._drain())

    async def _drain(self) -> None:
        while self._pending:
            day, counts = self._pending.popleft()
            try:
                async with asyncio.timeout(2), engine.begin() as conn:
                    await conn.execute(_upsert(conn.dialect.name, day, counts))
            except Exception:
                logger.warning("auction_audit outcome=write_error")

    async def stop(self) -> None:
        self.enabled = False
        if self._writer:
            try:
                async with asyncio.timeout(3):
                    await self._writer
            except TimeoutError:
                logger.warning("auction_audit outcome=flush_timeout")
            self._pending.clear()
            self._writer = None


async def summary(*, operator: bool) -> dict:
    today = datetime.now(SHANGHAI).date()
    c = table.c
    fields = [c.trade_date, c.slots]
    if operator:
        fields.extend(c[k] for k in AUCTION_COUNTERS)
    query = select(*fields).where(c.trade_date.between(_start(today), today))
    if not operator:
        query = query.where(c.slots > 0)  # A result alone cannot create a public heartbeat.
    async with asyncio.timeout(2), engine.connect() as conn:
        rows = (await conn.execute(query.order_by(c.trade_date.desc()).limit(RETENTION))).mappings().all()
    days = []
    for row in rows:
        item = {"date": row["trade_date"].isoformat(), "observed_slots": row["slots"].bit_count()}
        if operator:
            item.update({k: row[k] for k in AUCTION_COUNTERS})
            item["fresh_quotes"] = row["new_quotes"] - row["reused_book"]
        days.append(item)
    return {"source": "scheduled", "today": today.isoformat(), "timezone": "Asia/Shanghai",
            "slots_per_window": SLOTS, "days": days}
