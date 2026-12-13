"""Skip empty browser workspaces before starting scoped background work."""
from __future__ import annotations

from datetime import date
from typing import Literal

from sqlalchemy import select, union

from app.access import Grant, grants
from app.db.models import EtfWatch, Position, PushSubscription, WatchlistPlan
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
