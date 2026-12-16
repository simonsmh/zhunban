from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import (Boolean, Column, Date, DateTime, Float, Integer, LargeBinary, Numeric, String, Table, Text,
                        UniqueConstraint, func)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class AccountRow:
    """Private data. An unassigned legacy record never belongs to a caller."""
    account_id: Mapped[str | None] = mapped_column(String(48), index=True, nullable=True)


class MemberRow(AccountRow):
    member_id: Mapped[str | None] = mapped_column(String(48), index=True, nullable=True)


class PositionTrackingProfile(Base):
    __tablename__ = "account_tracking_profiles"

    account_id: Mapped[str] = mapped_column(String(48), primary_key=True)
    parameters_json: Mapped[str] = mapped_column(Text, nullable=False)


class ArchivedLimitUpPool(Base):
    __tablename__ = "archived_limit_up_pools"

    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    next_trade_date: Mapped[date | None] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(12), nullable=False)
    rows_json: Mapped[str] = mapped_column(Text, nullable=False)


class ArchivedStockMinutes(Base):
    __tablename__ = "archived_stock_minutes"

    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    stock_code: Mapped[str] = mapped_column(String(6), primary_key=True)
    minute_data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)


class WatchlistCandidateBatch(AccountRow, Base):
    __tablename__ = "watchlist_candidate_batches"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    stock_codes_json: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    results_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


# Separate from both workspace data and exported public-market datasets. Only
# the calendar day and the CRON occupancy mask may be projected anonymously.
AUCTION_COUNTERS = (
    "no_scope", "no_pending", "calendar_skip", "scan_error",
    "dispatches", "queued", "cached", "joined", "backoff", "batches",
    "finished", "skipped", "cancelled", "error",
    "attempted", "new_quotes", "reused_book", "fresh_ready", "ready", "needs_book", "empty", "failed",
)
auction_audit_days = Table(
    "auction_audit_days", Base.metadata,
    Column("trade_date", Date, primary_key=True),
    Column("slots", Integer, nullable=False, default=0),
    *(Column(name, Integer, nullable=False, default=0) for name in AUCTION_COUNTERS),
)


class AuctionLease(Base):
    """Scheduler-only, expiring browser hint. Not a login, permission or watchlist copy."""
    __tablename__ = "auction_leases"

    account_id: Mapped[str] = mapped_column(String(48), primary_key=True)
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class WatchlistPlan(AccountRow, Base):
    """每日盘前精选预案池与 09:25 竞价核对记录"""

    __tablename__ = "watchlist_plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trade_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    stock_code: Mapped[str] = mapped_column(String(12), index=True, nullable=False)
    stock_name: Mapped[str] = mapped_column(String(64), nullable=False)
    sector: Mapped[str] = mapped_column(String(64), default="主线题材")
    board_position: Mapped[str] = mapped_column(String(32), default="首板")  # 首板 / 1进2 / 连板
    prev_close: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    limit_up_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    float_cap_yi: Mapped[float] = mapped_column(Float, nullable=False)  # 流通市值（亿元）
    auction_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    auction_vol_ratio: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # PENDING / VALID / EXCLUDED_ONE_WORD / EXCLUDED_LOW_OPEN / WARN_HIGH_OPEN
    auction_status: Mapped[str] = mapped_column(String(32), default="PENDING")
    auction_note: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # MODE_A_SWEEP / MODE_B_SEAL
    trigger_mode: Mapped[str] = mapped_column(String(24), default="MODE_B_SEAL")
    reason_tag: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    reason_source: Mapped[Optional[str]] = mapped_column(String(64), default="东方财富概念")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Position(AccountRow, Base):
    """当前持仓（用于次日 09:30–10:00 分时离场纪律跟踪）"""

    __tablename__ = "positions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stock_code: Mapped[str] = mapped_column(String(12), index=True, nullable=False)
    stock_name: Mapped[str] = mapped_column(String(64), nullable=False)
    buy_date: Mapped[date] = mapped_column(Date, nullable=False)
    buy_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    shares: Mapped[int] = mapped_column(Integer, nullable=False)
    prev_close: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    limit_up_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    was_sealed_yesterday: Mapped[bool] = mapped_column(Boolean, default=True)
    board_position: Mapped[str] = mapped_column(String(32), default="首板")
    trigger_mode: Mapped[str] = mapped_column(String(24), default="MODE_B_SEAL")
    emotion_temp_at_buy: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    emotion_cycle_at_buy: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    market_seal_rate_at_buy: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    is_disciplined: Mapped[bool] = mapped_column(Boolean, default=True)
    violation_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="OPEN", index=True)  # OPEN / CLOSED
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class TradeLog(AccountRow, Base):
    """实盘成交流水（含双边佣金、过户费、印花税及违纪归因）"""

    __tablename__ = "trade_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stock_code: Mapped[str] = mapped_column(String(12), index=True, nullable=False)
    stock_name: Mapped[str] = mapped_column(String(64), nullable=False)
    trade_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    buy_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    sell_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    shares: Mapped[int] = mapped_column(Integer, nullable=False)
    commission: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    transfer_fee: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    stamp_duty: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    fee_total: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    gross_pnl: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    net_pnl: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    pnl_pct: Mapped[float] = mapped_column(Float, nullable=False)
    emotion_temp: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    emotion_cycle: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    market_seal_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    board_position: Mapped[str] = mapped_column(String(32), default="首板")
    trigger_mode: Mapped[str] = mapped_column(String(24), default="MODE_B_SEAL")
    was_broken_board: Mapped[bool] = mapped_column(Boolean, default=False)
    is_disciplined: Mapped[bool] = mapped_column(Boolean, default=True)
    violation_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class MarketDailySnapshot(Base):
    """每日 15:35 收盘定稿快照"""

    __tablename__ = "market_daily_snapshots"

    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    emotion_temp: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    emotion_cycle: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    seal_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    broken_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    limit_up_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    limit_down_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    big_loss_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    max_streak: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    streak_2plus_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    top_sector: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    top_sector_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    turnover_trillion: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    up_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    down_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    raw_ladder_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class NewsEvent(Base):
    """公告排雷与题材催化消息（强制保留四项溯源元数据）"""

    __tablename__ = "news_events"
    # Old seed rows have no event identity and are intentionally invisible.
    external_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    important: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    origins_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stock_code: Mapped[Optional[str]] = mapped_column(String(12), index=True, nullable=True)
    stock_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # ANNOUNCEMENT_RISK / CATALYST_NEWS / LIMIT_UP_REASON
    event_type: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    risk_tags_json: Mapped[str] = mapped_column(Text, default="[]")
    source_name: Mapped[str] = mapped_column(String(64), nullable=False)
    published_at: Mapped[datetime] = mapped_column(DateTime, index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    origin_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    # 1 = 法定公告 (巨潮/交易所), 2 = 权威快讯 (东财/财联社), 3 = 社区
    priority: Mapped[int] = mapped_column(Integer, default=2)
    dedup_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class PushSubscription(MemberRow, Base):
    """Web Push (VAPID) 与多端 Webhook 订阅配置"""

    __tablename__ = "push_subscriptions"
    strategy: Mapped[str | None] = mapped_column(String(10), nullable=True)
    important_only: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    news_keywords_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # WEBPUSH / WECOM / DINGTALK / FEISHU / BARK / CUSTOM_WEBHOOK
    channel_type: Mapped[str] = mapped_column(String(24), default="WEBPUSH")
    endpoint: Mapped[str] = mapped_column(String(1024), unique=True, nullable=False)
    p256dh: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    auth: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    device_label: Mapped[str] = mapped_column(String(128), default="默认终端")
    sub_levels_json: Mapped[str] = mapped_column(
        Text, default='{"P0":true,"P1":true,"P2":true,"P3":true,"NEWS":true}'
    )
    dnd_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    dnd_start: Mapped[str] = mapped_column(String(8), default="15:05")
    dnd_end: Mapped[str] = mapped_column(String(8), default="09:15")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class AlertHistory(MemberRow, Base):
    """告警推送回执与历史审计"""

    __tablename__ = "alert_history"
    __table_args__ = (UniqueConstraint("account_id", "member_id", "event_key"),)
    important: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    event_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    in_inbox: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    read_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    strategy: Mapped[str | None] = mapped_column(String(10), nullable=True)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    level: Mapped[str] = mapped_column(String(16), index=True, nullable=False)  # P0..P3 / NEWS / ETF / RESEARCH / FUND_RISK / FEED
    stock_code: Mapped[Optional[str]] = mapped_column(String(12), nullable=True)
    stock_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    source_footer: Mapped[str] = mapped_column(String(256), nullable=False)
    target_url: Mapped[str] = mapped_column(String(512), default="/")
    channel_summary: Mapped[str] = mapped_column(String(128), default="WebSocket")
    # DELIVERED / FAILED / SUPPRESSED_P0
    delivery_status: Mapped[str] = mapped_column(String(24), default="DELIVERED")
    error_detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)


class MarketDataset(Base):
    """Last complete public snapshot. No account information or credentials."""

    __tablename__ = "market_datasets"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    payload: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class EtfWatch(AccountRow, Base):
    __tablename__ = "etf_watch"
    __table_args__ = (UniqueConstraint("account_id", "symbol"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(12), nullable=False)
    move_pct: Mapped[float] = mapped_column(Float, nullable=False)
    volume_ratio: Mapped[float] = mapped_column(Float, nullable=False)


class NewsIdentity(Base):
    """Each provider event can be linked only once to a merged item."""
    __tablename__ = "news_identities"

    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    external_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    news_id: Mapped[int] = mapped_column(Integer, nullable=False)


class NewsDispatch(Base):
    """Short-lived work persisted in the same transaction as a newly eligible news event."""
    __tablename__ = "news_dispatch"

    news_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class PushDelivery(MemberRow, Base):
    __tablename__ = "push_deliveries"
    __table_args__ = (UniqueConstraint("subscription_id", "alert_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    alert_id: Mapped[int] = mapped_column(Integer, nullable=False)
    subscription_id: Mapped[int] = mapped_column(Integer, nullable=False)
    endpoint_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_try: Mapped[datetime] = mapped_column(DateTime, index=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
