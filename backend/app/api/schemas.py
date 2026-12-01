from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class WatchlistCreate(BaseModel):
    stock_code: str = Field(..., min_length=6, max_length=12)
    stock_name: str = Field(..., min_length=1, max_length=64)
    sector: str = "主线题材"
    board_position: str = "首板"
    prev_close: float = Field(..., gt=0)
    float_cap_yi: float = Field(50.0, gt=0)
    trigger_mode: str = "MODE_B_SEAL"  # MODE_A_SWEEP | MODE_B_SEAL
    reason_tag: Optional[str] = None
    reason_source: str = "东方财富概念"


class WatchlistCandidateCreate(BaseModel):
    stock_code: str = Field(..., min_length=6, max_length=12)


class WatchlistCandidateBatchCreate(BaseModel):
    stock_codes: list[str] = Field(..., min_length=1, max_length=100)


class WatchlistUpdate(BaseModel):
    trigger_mode: Optional[str] = None
    is_active: Optional[bool] = None
    reason_tag: Optional[str] = None


class AuctionCheckItem(BaseModel):
    plan_id: int
    auction_pct: float
    is_one_word_limit_up: bool = False
    vol_ratio: Optional[float] = None


class PositionCreate(BaseModel):
    stock_code: str = Field(..., min_length=6, max_length=12)
    stock_name: str = Field(..., min_length=1, max_length=64)
    buy_price: float = Field(..., gt=0)
    shares: int = Field(..., gt=0)
    prev_close: float = Field(..., gt=0)
    was_sealed_yesterday: bool = True
    board_position: str = "首板"
    trigger_mode: str = "MODE_B_SEAL"
    force_override: bool = False


class PositionClose(BaseModel):
    sell_price: float = Field(..., gt=0)
    was_broken_board: bool = False


class TradeLogCreate(BaseModel):
    stock_code: str
    stock_name: str
    buy_price: float = Field(..., gt=0)
    sell_price: float = Field(..., gt=0)
    shares: int = Field(..., gt=0)
    board_position: str = "首板"
    trigger_mode: str = "MODE_B_SEAL"
    was_broken_board: bool = False
    is_disciplined: bool = True
    violation_reason: Optional[str] = None


class PushSubscriptionCreate(BaseModel):
    channel_type: str = "WEBPUSH"  # WEBPUSH / WECOM / DINGTALK / FEISHU / BARK / CUSTOM_WEBHOOK
    endpoint: str
    p256dh: Optional[str] = None
    auth: Optional[str] = None
    device_label: str = "当前浏览器 PWA"
    sub_levels: dict[str, bool] = Field(
        default_factory=lambda: {"P0": True, "P1": True, "P2": True, "P3": True, "NEWS": True}
    )
    dnd_enabled: bool = True
    dnd_start: str = "15:05"
    dnd_end: str = "09:15"


class PushSubscriptionUpdate(BaseModel):
    device_label: Optional[str] = None
    sub_levels: Optional[dict[str, bool]] = None
    dnd_enabled: Optional[bool] = None
    dnd_start: Optional[str] = None
    dnd_end: Optional[str] = None
    is_active: Optional[bool] = None


class ScenarioSwitchRequest(BaseModel):
    scenario: str  # launch_window | climax_p0_veto | ebb_nuclear | data_missing | live_feed
