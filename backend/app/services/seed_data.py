from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import MarketDailySnapshot, Position, TradeLog, WatchlistPlan
from app.engine.calculator import calc_limit_up_price, calc_trade_fees
from app.services.market_data import MARKET_TIMEZONE
from app.services.news_service import seed_initial_news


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


async def seed_demo_data_if_empty(session: AsyncSession) -> None:
    """Populate initial realistic A-share watchlist, positions, trades, and news on first boot."""
    await seed_initial_news(session)

    today = datetime.now(MARKET_TIMEZONE).date()
    wl_count = await session.scalar(select(func.count(WatchlistPlan.id)))
    if not wl_count:
        plans = [
            ("000603", "盛达资源", "有色金属", "1进2", Decimal("14.32"), 98.5, 2.85, 2.4, "VALID", "通过 09:25 竞价核对，进入有效监控", "MODE_B_SEAL", "白银涨价主线共振+换手充分"),
            ("601100", "恒立液压", "人形机器人", "首板", Decimal("56.18"), 752.0, 3.12, 2.8, "VALID", "通过 09:25 竞价核对，进入有效监控", "MODE_A_SWEEP", "丝杠核心标的+主线板块领涨"),
            ("600580", "卧龙电驱", "人形机器人", "1进2", Decimal("16.45"), 215.0, 1.95, 1.9, "VALID", "通过 09:25 竞价核对，进入有效监控", "MODE_B_SEAL", "人形机器人电机+主力资金回流"),
            ("002896", "中大力德", "人形机器人", "首板", Decimal("38.64"), 58.2, 7.45, 1.1, "WARN_HIGH_OPEN", "竞价高开 7.45% 且量比不足，标记「防抢筹兑现」，降低出手优先级", "MODE_B_SEAL", "减速器辨识度前排"),
            ("002261", "拓维信息", "AI算力", "连板", Decimal("22.15"), 278.0, -3.40, 0.9, "EXCLUDED_LOW_OPEN", "竞价低开 -3.40%（<-3%），弱势剔除出当日打板池", "MODE_B_SEAL", "公告排雷命中减持+低开核按钮"),
        ]
        for code, name, sector, bp, pc, fcap, apct, vr, astatus, anote, mode, rtag in plans:
            session.add(
                WatchlistPlan(
                    trade_date=today,
                    stock_code=code,
                    stock_name=name,
                    sector=sector,
                    board_position=bp,
                    prev_close=pc,
                    limit_up_price=calc_limit_up_price(pc),
                    float_cap_yi=fcap,
                    auction_pct=apct,
                    auction_vol_ratio=vr,
                    auction_status=astatus,
                    auction_note=anote,
                    trigger_mode=mode,
                    reason_tag=rtag,
                    reason_source="东方财富概念",
                    is_active=(astatus in ("VALID", "WARN_HIGH_OPEN")),
                )
            )

    pos_count = await session.scalar(select(func.count(Position.id)))
    if not pos_count:
        yesterday = today - timedelta(days=1)
        session.add_all(Position(buy_date=yesterday, status="OPEN", **demo) for demo in _DEMO_POSITIONS)

    trade_count = await session.scalar(select(func.count(TradeLog.id)))
    if not trade_count:
        # 12 historical trades (< 20 -> triggers PRD 8.2 small-sample warning!)
        # Includes 9 disciplined trades (positive EV) & 3 undisciplined trades (cost of breaking rules)
        samples = [
            (18, "000603", "盛达资源", "12.10", "13.05", 2000, 58.0, "LAUNCH", 76.0, "首板", "MODE_B_SEAL", False, True, None),
            (16, "603728", "鸣志电器", "42.50", "45.80", 800, 62.5, "LAUNCH", 78.2, "1进2", "MODE_B_SEAL", False, True, None),
            (15, "002195", "岩山科技", "5.82", "5.58", 4000, 86.0, "CLIMAX", 52.0, "连板", "MODE_A_SWEEP", True, False, "P0炸板率>35%期间强行出手"),
            (13, "600580", "卧龙电驱", "14.20", "15.18", 2000, 61.0, "LAUNCH", 74.0, "首板", "MODE_B_SEAL", False, True, None),
            (11, "002896", "中大力德", "33.10", "32.15", 1000, 68.0, "LAUNCH", 71.0, "1进2", "MODE_A_SWEEP", True, True, None),
            (10, "601100", "恒立液压", "51.00", "54.40", 600, 54.0, "LAUNCH", 75.5, "首板", "MODE_B_SEAL", False, True, None),
            (8, "002261", "拓维信息", "24.80", "22.35", 2000, 88.5, "CLIMAX", 41.7, "连板", "MODE_A_SWEEP", True, False, "高潮期超仓位且无视P0否决"),
            (7, "000977", "浪潮信息", "44.20", "46.90", 800, 48.0, "LAUNCH", 73.2, "首板", "MODE_B_SEAL", False, True, None),
            (5, "600536", "中国软件", "48.60", "47.90", 600, 52.0, "LAUNCH", 69.5, "1进2", "MODE_B_SEAL", False, True, None),
            (4, "002472", "双环传动", "25.40", "27.65", 1200, 63.0, "LAUNCH", 79.0, "首板", "MODE_B_SEAL", False, True, None),
            (3, "603019", "中科曙光", "62.40", "58.90", 1000, 82.0, "CLIMAX", 56.4, "连板", "MODE_A_SWEEP", True, False, "超单票仓位上限违纪追高"),
            (1, "000603", "盛达资源", "13.10", "14.32", 2000, 66.0, "LAUNCH", 77.4, "1进2", "MODE_B_SEAL", False, True, None),
        ]
        for days_ago, code, name, bp, sp, sh, temp, cyc, sr, pos_lbl, mode, broken, disc, vreason in samples:
            fees = calc_trade_fees(bp, sp, sh)
            session.add(
                TradeLog(
                    stock_code=code,
                    stock_name=name,
                    trade_date=today - timedelta(days=days_ago),
                    buy_price=Decimal(bp),
                    sell_price=Decimal(sp),
                    shares=sh,
                    commission=fees.commission,
                    transfer_fee=fees.transfer_fee,
                    stamp_duty=fees.stamp_duty,
                    fee_total=fees.fee_total,
                    gross_pnl=fees.gross_pnl,
                    net_pnl=fees.net_pnl,
                    pnl_pct=fees.pnl_pct,
                    emotion_temp=temp,
                    emotion_cycle=cyc,
                    market_seal_rate=sr,
                    board_position=pos_lbl,
                    trigger_mode=mode,
                    was_broken_board=broken,
                    is_disciplined=disc,
                    violation_reason=vreason,
                )
            )

    snap_count = await session.scalar(select(func.count(MarketDailySnapshot.trade_date)))
    if not snap_count:
        session.add(
            MarketDailySnapshot(
                trade_date=today - timedelta(days=1),
                emotion_temp=64.2,
                emotion_cycle="LAUNCH",
                seal_rate=74.8,
                broken_rate=25.2,
                limit_up_count=58,
                limit_down_count=4,
                big_loss_count=7,
                max_streak=4,
                streak_2plus_count=12,
                top_sector="人形机器人",
                top_sector_count=10,
                turnover_trillion=1.49,
                up_count=3410,
                down_count=1590,
            )
        )

    await session.commit()
