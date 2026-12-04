from __future__ import annotations

from datetime import date, datetime, time

from pydantic import BaseModel, ConfigDict, Field


class ExitTrackingParameters(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    weak_open_pct: float = Field(default=-3, ge=-10, le=0)
    strong_open_pct: float = Field(default=3, ge=0.1, le=10)
    weak_wait_minutes: int = Field(default=5, ge=0, le=30)
    flat_wait_minutes: int = Field(default=15, ge=0, le=30)
    flat_target_pct: float = Field(default=5, ge=0.1, le=10)


DEFAULT_EXIT_TRACKING = ExitTrackingParameters()
CONTINUOUS_ENTRY_END = time(14, 57)
EXIT_START = time(9, 30)
EXIT_END = time(10, 0)


def minutes_from_open(at: time) -> int:
    return (at.hour - EXIT_START.hour) * 60 + at.minute - EXIT_START.minute


def is_exit_tracking_time(now: datetime) -> bool:
    minute = now.time().replace(second=0, microsecond=0)
    return now.weekday() < 5 and EXIT_START <= minute <= EXIT_END


def exit_tracking_blocker(now: datetime, buy_date: date, has_current_quote: bool) -> tuple[str, str] | None:
    if buy_date >= now.date():
        return "WAIT_T1", "T+1 限制：买入当日不生成离场提醒。"
    if not is_exit_tracking_time(now):
        return "WAIT_WINDOW", "离场跟踪时段为北京时间 09:30–10:00。"
    if not has_current_quote:
        return "WAIT_QUOTE", "等待当日有效开盘价与分时行情。"
    return None


def decide_exit(
    open_pct: float,
    current_pct: float,
    below_vwap: bool,
    at_limit: bool,
    was_sealed: bool,
    elapsed_minutes: int,
    parameters: ExitTrackingParameters,
) -> tuple[str, str]:
    if not was_sealed or open_pct <= parameters.weak_open_pct:
        action = "STOP_LOSS_NOW" if below_vwap and elapsed_minutes >= parameters.weak_wait_minutes else "HOLD"
        return "WEAK_OR_BROKEN", action
    if open_pct >= parameters.strong_open_pct:
        if at_limit:
            return "STRONG_GAP_UP", "LOCK_LIMIT_UP"
        return "STRONG_GAP_UP", "TAKE_PROFIT_VWAP_BREAK" if below_vwap else "HOLD"
    if current_pct < 0:
        return "FLAT_OR_SLIGHT_UP", "EXIT_BELOW_ZERO"
    if elapsed_minutes >= parameters.flat_wait_minutes and current_pct < parameters.flat_target_pct:
        return "FLAT_OR_SLIGHT_UP", "EXIT_NO_STRENGTH"
    return "FLAT_OR_SLIGHT_UP", "HOLD"


def describe_exit(
    tier: str, action: str, parameters: ExitTrackingParameters, until: time = EXIT_END,
) -> str:
    if tier == "WEAK_OR_BROKEN":
        return f"弱势低开或昨日炸板：开盘 {parameters.weak_wait_minutes} 分钟后若仍低于分时均价线则止损。"
    if tier == "STRONG_GAP_UP":
        if action == "LOCK_LIMIT_UP":
            return "强势高开且已封死涨停，继续锁仓博弈连板"
        if action == "TAKE_PROFIT_VWAP_BREAK":
            return "强势高开但跌破分时均价线，分批止盈离场"
        return f"强势高开，持仓观察至 {until:%H:%M}，守住分时均线博弈连板"
    return (f"平开或小幅波动：跌破昨收，或开盘 {parameters.flat_wait_minutes} 分钟后"
            f"涨幅仍低于 {parameters.flat_target_pct:g}%，则离场。")
