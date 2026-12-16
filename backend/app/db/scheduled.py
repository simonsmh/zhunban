"""Skip empty browser workspaces before starting scoped background work."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
import logging
import re
from typing import Literal

from cachetools import TTLCache
from sqlalchemy import delete, select, union
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.access import BROWSER_LIMIT, BROWSER_TTL, Access, Grant, grants, public_workspace
from app.config import get_settings
from app.db.models import AuctionLease, EtfWatch, Position, PushSubscription, WatchlistPlan
from app.db.session import engine


async def recipients(topic: Literal["stocks", "funds", "subscriptions"], day: date | None = None) -> tuple[Grant, ...]:
    """Intersect authorized accounts with a single ID-only query. Never read personal rows here.

    The result is a scheduling hint. All rule evaluation and deliveries still use the full
    account/member scope and check permissions and subscription settings again.
    """
    active = grants()
    if topic != "subscriptions":
        strategy = "short" if topic == "stocks" else "long"
        active = tuple(g for g in active if strategy in g.strategies)
    accounts = {g.account for g in active}
    if not accounts:
        return ()
    if topic == "stocks":
        positions, plans = Position.__table__.c, WatchlistPlan.__table__.c
        query = union(
            select(positions.account_id).where(positions.account_id.in_(accounts), positions.status == "OPEN"),
            select(plans.account_id).where(plans.account_id.in_(accounts), plans.trade_date == day),
        )
    elif topic == "funds":
        col = EtfWatch.__table__.c.account_id
        query = select(col).where(col.in_(accounts)).distinct()
    else:
        fields = PushSubscription.__table__.c
        query = select(fields.account_id).where(fields.account_id.in_(accounts), fields.is_active.is_(True)).distinct()
    async with engine.connect() as connection:
        matching = set(await connection.scalars(query))
    return tuple(g for g in active if g.account in matching)


# A verified browser with a pending plan can survive a single-worker restart
# for auction prefetch only. Never restore a Grant, session or alert recipient.
logger = logging.getLogger(__name__)
_renewed: TTLCache[tuple[str, date], bool] = TTLCache(maxsize=BROWSER_LIMIT, ttl=600)
_LEASE = timedelta(seconds=BROWSER_TTL)


async def remember_auction(access: Access, day: date, now: datetime) -> None:
    """Best effort after a successful watchlist write, or after serving a pending list."""
    if (not get_settings().enable_live_upstream or not public_workspace() or access.grant is None
            or not access.allows("short")
            or access.account != "web_" + access.grant.sha256[:40]):
        return
    key = (access.account, day)
    if key in _renewed:
        return
    _renewed[key] = True
    stamp = now.astimezone(timezone.utc).replace(tzinfo=None)
    table = AuctionLease.__table__
    try:
        async with asyncio.timeout(2), engine.begin() as conn:
            insert = pg_insert if conn.dialect.name == "postgresql" else sqlite_insert
            stmt = insert(table).values(account_id=access.account, trade_date=day, expires_at=stamp + _LEASE)
            await conn.execute(stmt.on_conflict_do_update(
                index_elements=[table.c.account_id],
                set_={"trade_date": day, "expires_at": stamp + _LEASE},
                where=table.c.expires_at < stmt.excluded.expires_at,
            ))
            newest = select(table.c.account_id).order_by(
                table.c.expires_at.desc(), table.c.account_id
            ).limit(BROWSER_LIMIT)
            await conn.execute(delete(table).where(
                (table.c.expires_at <= stamp) | table.c.account_id.not_in(newest)))
    except Exception:
        # Fail open to the ordinary live set. Keep the throttle even during
        # a database outage so page polling cannot create a retry storm.
        logger.warning("auction_schedule outcome=lease_error")


async def expire_auction_leases(now: datetime) -> None:
    """Purge expired hints even when nobody opens the watchlist again."""
    table = AuctionLease.__table__
    stamp = now.astimezone(timezone.utc).replace(tzinfo=None)
    try:
        async with engine.begin() as conn:
            await conn.execute(delete(table).where(
                (table.c.expires_at <= stamp) | (table.c.trade_date <= now.date())))
    except Exception:
        logger.warning("auction_schedule outcome=cleanup_error")


async def auction_targets(now: datetime) -> list[str] | None:
    """Select only distinct public symbols, never personal plans or positions.

    Explicit grants are authoritative. In public mode live browsers take
    precedence; only unoccupied slots can be filled by recent, same-day hints.
    """
    active = {g.account for g in grants() if "short" in g.strategies}
    slots = BROWSER_LIMIT - len(active)
    if public_workspace() and slots > 0:
        stamp = now.astimezone(timezone.utc).replace(tzinfo=None)
        lease = AuctionLease.__table__.c
        try:
            async with engine.connect() as conn:
                recovered = await conn.scalars(select(lease.account_id).where(
                    lease.trade_date == now.date(), lease.expires_at > stamp,
                    lease.expires_at <= stamp + _LEASE, lease.account_id.not_in(active),
                ).order_by(lease.expires_at.desc(), lease.account_id).limit(slots))
                active.update(a for a in recovered if re.fullmatch(r"web_[a-f0-9]{40}", a))
        except Exception:
            logger.warning("auction_schedule outcome=restore_error")
            if not active:
                raise
    if not active:
        return None
    plans = WatchlistPlan.__table__.c
    async with engine.connect() as conn:
        codes = await conn.scalars(select(plans.stock_code).where(
            plans.account_id.in_(active), plans.trade_date == now.date(),
            plans.is_active.is_(True), plans.auction_status == "PENDING",
        ).distinct().order_by(plans.stock_code))
        return list(codes)
