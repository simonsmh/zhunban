from __future__ import annotations

from datetime import timedelta, timezone
from decimal import Decimal

from app.db.models import Position
from app.engine.calculator import calc_limit_up_price
from app.services.market_data import MARKET_TIMEZONE


_DEMO_POSITIONS = (
    dict(
        stock_code="002472",
        stock_name="双环传动",
        buy_price=Decimal("28.40"),
        shares=1000,
        prev_close=Decimal("28.40"),
        limit_up_price=calc_limit_up_price(Decimal("28.40")),
        was_sealed_yesterday=True,
        board_position="1进2",
        trigger_mode="MODE_B_SEAL",
        emotion_temp_at_buy=64.0,
        emotion_cycle_at_buy="LAUNCH",
        market_seal_rate_at_buy=74.5,
        is_disciplined=True,
    ),
    dict(
        stock_code="600410",
        stock_name="华胜天成",
        buy_price=Decimal("20.60"),
        shares=1000,
        prev_close=Decimal("19.85"),
        limit_up_price=calc_limit_up_price(Decimal("19.85")),
        was_sealed_yesterday=False,  # 昨日炸板 -> 触发次日弱势止损纪律
        board_position="连板",
        trigger_mode="MODE_A_SWEEP",
        emotion_temp_at_buy=84.0,
        emotion_cycle_at_buy="CLIMAX",
        market_seal_rate_at_buy=58.0,
        is_disciplined=False,
        violation_reason="高潮期炸板率超限违纪开仓",
    ),
)


def is_demo_position(position: Position) -> bool:
    if position.created_at is None:
        return False
    created = position.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    seeded_buy_date = created.astimezone(MARKET_TIMEZONE).date() - timedelta(days=1)
    return position.buy_date == seeded_buy_date and any(
        all(getattr(position, field) == value for field, value in demo.items())
        for demo in _DEMO_POSITIONS
    )
