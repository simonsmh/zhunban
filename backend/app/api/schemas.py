from __future__ import annotations

from typing import Annotated, Literal, Optional

from pydantic import BaseModel, Field, StringConstraints


class WatchlistCreate(BaseModel):
    stock_code: str = Field(..., min_length=6, max_length=12)
    stock_name: str = Field(..., min_length=1, max_length=64)
    sector: str = Field("", max_length=64)
    board_position: str = "首板"
    prev_close: float = Field(..., gt=0, allow_inf_nan=False)
    float_cap_yi: float = Field(gt=0, allow_inf_nan=False)
    trigger_mode: Literal["MODE_A_SWEEP", "MODE_B_SEAL"] = "MODE_B_SEAL"
    reason_tag: Optional[str] = None
    reason_source: str = "手动填写"


class WatchlistCandidateCreate(BaseModel):
    stock_code: str = Field(..., min_length=6, max_length=12)


class WatchlistCandidateBatchCreate(BaseModel):
    stock_codes: list[str] = Field(..., min_length=1, max_length=100)


class WatchlistUpdate(BaseModel):
    trigger_mode: Optional[str] = None
    is_active: Optional[bool] = None
    reason_tag: Optional[str] = None


class PositionCreate(BaseModel):
    stock_code: str = Field(..., min_length=6, max_length=12)
    stock_name: str = Field(..., min_length=1, max_length=64)
    buy_price: float = Field(..., gt=0, allow_inf_nan=False)
    shares: int = Field(..., gt=0, le=10_000_000, multiple_of=100)
    prev_close: float = Field(..., gt=0, allow_inf_nan=False)
    was_sealed_yesterday: bool = True
    board_position: str = "首板"
    trigger_mode: str = "MODE_B_SEAL"
    force_override: bool = False


class PositionClose(BaseModel):
    sell_price: float = Field(..., gt=0, allow_inf_nan=False)
    was_broken_board: bool = False


class TradeLogCreate(BaseModel):
    stock_code: str
    stock_name: str
    buy_price: float = Field(..., gt=0, allow_inf_nan=False)
    sell_price: float = Field(..., gt=0, allow_inf_nan=False)
    shares: int = Field(..., gt=0)
    board_position: str = "首板"
    trigger_mode: str = "MODE_B_SEAL"
    was_broken_board: bool = False
    is_disciplined: bool = True
    violation_reason: Optional[str] = None


Clock = Annotated[str, Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")]
Scope = Literal["long", "short", "both"]
Keyword = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
Keywords = Annotated[list[Keyword], Field(max_length=12)]


class ReadAlerts(BaseModel):
    ids: list[Annotated[int, Field(strict=True, gt=0, le=2_147_483_647)]] = Field(min_length=1, max_length=50)


class PushSubscriptionCreate(BaseModel):
    channel_type: Literal["WEBPUSH", "INBOX", "WECOM", "DINGTALK", "FEISHU", "BARK", "CUSTOM_WEBHOOK"] = "WEBPUSH"
    endpoint: str = Field(default="", max_length=1024)
    strategy: Scope | None = None
    important_only: bool = True
    news_keywords: Keywords = Field(default_factory=list)
    p256dh: Optional[str] = None
    auth: Optional[str] = None
    device_label: str = Field("当前浏览器 PWA", max_length=128)
    sub_levels: dict[str, bool] = Field(
        default_factory=lambda: {"P0": True, "P1": True, "P2": True, "P3": True, "NEWS": True, "ETF": True}
    )
    dnd_enabled: bool = True
    dnd_start: Clock = "15:05"
    dnd_end: Clock = "09:15"


class PushSubscriptionUpdate(BaseModel):
    strategy: Scope | None = None
    important_only: bool | None = None
    news_keywords: Keywords | None = None
    device_label: Optional[str] = Field(None, max_length=128)
    sub_levels: Optional[dict[str, bool]] = None
    dnd_enabled: Optional[bool] = None
    dnd_start: Optional[Clock] = None
    dnd_end: Optional[Clock] = None
    is_active: Optional[bool] = None


class WatchThresholds(BaseModel):
    move_pct: float = Field(default=2, ge=0.1, le=30)
    volume_ratio: float = Field(default=1.5, ge=1.01, le=100)
