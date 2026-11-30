from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Optional, Sequence


TWO_PLACES = Decimal("0.01")


def to_decimal(value: Decimal | float | int | str) -> Decimal:
    return Decimal(str(value))


def calc_limit_up_price(prev_close: Decimal | float | str) -> Decimal:
    """主板非 ST 股票精确涨停价: round(prev_close * 1.10, 2) using ROUND_HALF_UP."""
    pc = to_decimal(prev_close)
    return (pc * Decimal("1.10")).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def calc_limit_down_price(prev_close: Decimal | float | str) -> Decimal:
    """主板非 ST 股票精确跌停价: round(prev_close * 0.90, 2) using ROUND_HALF_UP."""
    pc = to_decimal(prev_close)
    return (pc * Decimal("0.90")).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def calc_exact_limit_up_pct(prev_close: Decimal | float | str) -> float:
    """精确涨停涨幅百分比（用于对比旧版固定 +9.8% 失真）。"""
    pc = to_decimal(prev_close)
    if pc <= 0:
        return 0.0
    lu = calc_limit_up_price(pc)
    pct = ((lu - pc) / pc) * Decimal("100")
    return float(pct.quantize(TWO_PLACES, rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class FeeBreakdown:
    commission: Decimal
    transfer_fee: Decimal
    stamp_duty: Decimal
    fee_total: Decimal
    gross_pnl: Decimal
    net_pnl: Decimal
    pnl_pct: float


def calc_trade_fees(
    buy_price: Decimal | float | str,
    sell_price: Decimal | float | str,
    shares: int,
    commission_rate: Decimal = Decimal("0.00025"),
    min_commission: Decimal = Decimal("5.00"),
    transfer_rate: Decimal = Decimal("0.00001"),
    stamp_duty_rate: Decimal = Decimal("0.0005"),
) -> FeeBreakdown:
    """A 股实盘成本口径：双边券商佣金（最低5元）+ 双边过户费 + 卖出端印花税（0.05%）。"""
    bp = to_decimal(buy_price)
    sp = to_decimal(sell_price)
    qty = Decimal(str(shares))

    buy_amt = bp * qty
    sell_amt = sp * qty

    buy_comm = max(min_commission, (buy_amt * commission_rate).quantize(TWO_PLACES, rounding=ROUND_HALF_UP))
    sell_comm = max(min_commission, (sell_amt * commission_rate).quantize(TWO_PLACES, rounding=ROUND_HALF_UP))
    commission = (buy_comm + sell_comm).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)

    transfer_fee = ((buy_amt + sell_amt) * transfer_rate).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    stamp_duty = (sell_amt * stamp_duty_rate).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    fee_total = (commission + transfer_fee + stamp_duty).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)

    gross_pnl = (sell_amt - buy_amt).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    net_pnl = (gross_pnl - fee_total).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    pnl_pct = float(((net_pnl / buy_amt) * Decimal("100")).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)) if buy_amt > 0 else 0.0

    return FeeBreakdown(
        commission=commission,
        transfer_fee=transfer_fee,
        stamp_duty=stamp_duty,
        fee_total=fee_total,
        gross_pnl=gross_pnl,
        net_pnl=net_pnl,
        pnl_pct=pnl_pct,
    )


def calc_emotion_temperature(
    up_count: Optional[int],
    down_count: Optional[int],
    seal_rate: Optional[float],
    max_streak: Optional[int],
    streak_2plus_count: Optional[int],
    yesterday_lu_avg_pct: Optional[float],
    limit_down_count: Optional[int],
    big_loss_count: Optional[int],
) -> Optional[float]:
    """
    情绪温度（0°–100°）加权模型（PRD 10.1）:
    - 全市场上涨家数占比 (25%)
    - 封板率 (25%)
    - 连板高度与晋级热度 (25%)
    - 昨日涨停今日平均溢价 (25%)
    - 减去跌停与大面扣分项
    任一核心底层因子为 None 时严格返回 None（严禁以 0 参与加权）。
    """
    required = [
        up_count,
        down_count,
        seal_rate,
        max_streak,
        streak_2plus_count,
        yesterday_lu_avg_pct,
        limit_down_count,
        big_loss_count,
    ]
    if any(x is None for x in required):
        return None

    total_active = (up_count or 0) + (down_count or 0)
    if total_active <= 0:
        return None

    # 1. 上涨家数占比得分 (0-100)
    up_score = min(100.0, max(0.0, (up_count / total_active) * 100.0))

    # 2. 封板率得分 (0-100)
    seal_score = min(100.0, max(0.0, float(seal_rate)))

    # 3. 连板高度与 2板+ 晋级热度 (0-100)
    height_part = min(60.0, max(0.0, ((max_streak - 1) / 7.0) * 60.0))
    count_part = min(40.0, max(0.0, (streak_2plus_count / 25.0) * 40.0))
    streak_score = height_part + count_part

    # 4. 昨日涨停今日溢价 (-5% -> 0分, +5% -> 100分)
    premium_score = min(100.0, max(0.0, ((yesterday_lu_avg_pct + 5.0) / 10.0) * 100.0))

    raw = 0.25 * up_score + 0.25 * seal_score + 0.25 * streak_score + 0.25 * premium_score

    # 跌停与大面扣分
    penalty = max(0.0, (limit_down_count - 3) * 1.5) + max(0.0, (big_loss_count - 5) * 0.8)
    temp = min(100.0, max(0.0, raw - penalty))
    return round(temp, 1)


@dataclass(frozen=True)
class EmotionCycleSpec:
    cycle_code: str  # ICE / LAUNCH / CLIMAX / EBB / UNKNOWN
    cycle_label: str
    total_pos_cap: int  # percentage 0-100
    single_pos_cap: int  # percentage 0-100
    strategy_advice: str


def map_emotion_cycle(
    emotion_temp: Optional[float],
    limit_down_count: Optional[int],
    yesterday_lu_big_loss_ratio: Optional[float] = None,
) -> EmotionCycleSpec:
    """PRD 3.2 情绪温度与仓位上限映射（退潮期优先于温度判定）。"""
    if emotion_temp is None or limit_down_count is None:
        return EmotionCycleSpec(
            cycle_code="UNKNOWN",
            cycle_label="数据暂缺",
            total_pos_cap=0,
            single_pos_cap=0,
            strategy_advice="行情风控数据缺失，暂停自动开仓建议，请核验数据源",
        )

    if limit_down_count >= 12 or (
        yesterday_lu_big_loss_ratio is not None and yesterday_lu_big_loss_ratio > 25.0
    ):
        return EmotionCycleSpec(
            cycle_code="EBB",
            cycle_label="退潮期",
            total_pos_cap=0,
            single_pos_cap=0,
            strategy_advice="强制防守，只卖不买（核按钮/大面扩散）",
        )

    if emotion_temp <= 25.0:
        return EmotionCycleSpec(
            cycle_code="ICE",
            cycle_label="冰点期",
            total_pos_cap=10,
            single_pos_cap=10,
            strategy_advice="轻仓试错首板或空仓等待转折",
        )
    if emotion_temp <= 75.0:
        return EmotionCycleSpec(
            cycle_code="LAUNCH",
            cycle_label="启动 / 发酵期",
            total_pos_cap=60,
            single_pos_cap=20,
            strategy_advice="黄金出手窗口，聚焦主线首板与 1 进 2 换手板",
        )
    return EmotionCycleSpec(
        cycle_code="CLIMAX",
        cycle_label="高潮期",
        total_pos_cap=20,
        single_pos_cap=10,
        strategy_advice="严控仓位，谨防次日一致转分歧，炸板率超 35% 直接否决",
    )


def evaluate_auction_snapshot(
    auction_pct: float,
    is_one_word_limit_up: bool,
    vol_ratio: Optional[float] = None,
) -> tuple[str, str]:
    """PRD 4.2 09:25 集合竞价核对与剔除规则。"""
    if is_one_word_limit_up:
        return "EXCLUDED_ONE_WORD", "竞价一字封死涨停，自动移出主动打板监控"
    if auction_pct < -3.0:
        return "EXCLUDED_LOW_OPEN", f"竞价低开 {auction_pct:.2f}%（<-3%），弱势剔除出当日打板池"
    if auction_pct > 7.0 and (vol_ratio is None or vol_ratio < 1.5):
        return "WARN_HIGH_OPEN", f"竞价高开 {auction_pct:.2f}% 且量比不足，标记「防抢筹兑现」，降低出手优先级"
    return "VALID", "通过 09:25 竞价核对，进入有效监控"


def calc_effective_single_pos_cap(
    cycle_single_cap: int,
    available_account_cap: int,
    cooling_off_active: bool,
) -> int:
    """PRD 6.1 & 6.2 刚性单票仓位上限计算（含冷静期减半）。"""
    base = min(cycle_single_cap, max(0, available_account_cap))
    if cooling_off_active:
        return base // 2
    return base


def compute_trade_analytics(
    trades: Sequence[Any],
    account_capital: float = 200000.0,
) -> dict[str, Any]:
    """
    计算实盘交易统计、小样本防误导提示、滚动 20 笔 EV 曲线、冷静期状态与违纪代价归因（PRD 6.2 & 8.2）。
    trades 按时间升序排列。
    """
    total_trades = len(trades)
    sample_warning = total_trades < 20
    sample_warning_text = (
        f"样本不足（当前 {total_trades} 笔），不具统计显著性" if sample_warning else None
    )

    if total_trades == 0:
        return {
            "total_trades": 0,
            "win_count": 0,
            "loss_count": 0,
            "win_rate": None,
            "sample_warning": True,
            "sample_warning_text": "样本不足（当前 0 笔），不具统计显著性",
            "total_net_pnl": 0.0,
            "avg_pnl": 0.0,
            "avg_win": 0.0,
            "avg_loss": 0.0,
            "profit_loss_ratio": None,
            "latest_rolling_ev": None,
            "rolling_ev_curve": [],
            "cooling_off_active": False,
            "cooling_off_reason": None,
            "consecutive_broken_losses": 0,
            "consecutive_wins": 0,
            "disciplined_stats": {"count": 0, "win_rate": None, "net_pnl": 0.0},
            "undisciplined_stats": {"count": 0, "win_rate": None, "net_pnl": 0.0},
            "by_board_position": [],
            "by_trigger_mode": [],
        }

    wins = [t for t in trades if float(t.net_pnl) > 0]
    losses = [t for t in trades if float(t.net_pnl) <= 0]
    win_rate = round((len(wins) / total_trades) * 100.0, 2)
    total_net_pnl = round(sum(float(t.net_pnl) for t in trades), 2)
    avg_pnl = round(total_net_pnl / total_trades, 2)
    avg_win = round(sum(float(t.net_pnl) for t in wins) / len(wins), 2) if wins else 0.0
    avg_loss = round(abs(sum(float(t.net_pnl) for t in losses) / len(losses)), 2) if losses else 0.0
    pl_ratio = round(avg_win / avg_loss, 2) if avg_loss > 0 else None

    # 滚动 20 笔数学期望 EV 曲线
    rolling_ev_curve: list[dict[str, Any]] = []
    for idx in range(total_trades):
        window = trades[max(0, idx - 19) : idx + 1]
        w_len = len(window)
        w_wins = [x for x in window if float(x.net_pnl) > 0]
        w_losses = [x for x in window if float(x.net_pnl) <= 0]
        p_win = len(w_wins) / w_len
        p_loss = len(w_losses) / w_len
        w_avg_win_pct = (sum(float(x.pnl_pct) for x in w_wins) / len(w_wins)) if w_wins else 0.0
        w_avg_loss_pct = (
            abs(sum(float(x.pnl_pct) for x in w_losses) / len(w_losses)) if w_losses else 0.0
        )
        # net_pnl / pnl_pct 已扣除双边费用与印花税
        ev_pct = round(p_win * w_avg_win_pct - p_loss * w_avg_loss_pct, 2)
        rolling_ev_curve.append(
            {
                "trade_index": idx + 1,
                "trade_date": str(trades[idx].trade_date),
                "stock_name": trades[idx].stock_name,
                "ev_pct": ev_pct,
                "net_pnl": round(float(trades[idx].net_pnl), 2),
                "cum_pnl": round(sum(float(x.net_pnl) for x in trades[: idx + 1]), 2),
            }
        )

    latest_ev = rolling_ev_curve[-1]["ev_pct"]

    # 冷静期判定（PRD 6.2）:
    # 1. 最近 20 笔滚动 EV 连续为负 (最后 >= 2 个点均 < 0)
    # 2. 连续 3 笔炸板亏损
    # 3. 最近 5 笔（约单周）回撤 >= 5%
    # 解除条件：连续 2 笔盈利
    consecutive_wins = 0
    for t in reversed(trades):
        if float(t.net_pnl) > 0:
            consecutive_wins += 1
        else:
            break

    consecutive_broken_losses = 0
    for t in reversed(trades):
        if float(t.net_pnl) < 0 and getattr(t, "was_broken_board", False):
            consecutive_broken_losses += 1
        else:
            break

    recent_5_pnl = sum(float(t.net_pnl) for t in trades[-5:])
    weekly_drawdown_pct = (-recent_5_pnl / account_capital) * 100.0 if account_capital > 0 else 0.0

    neg_ev_streak = (
        len(rolling_ev_curve) >= 2
        and rolling_ev_curve[-1]["ev_pct"] < 0
        and rolling_ev_curve[-2]["ev_pct"] < 0
    )

    cooling_reasons: list[str] = []
    if consecutive_broken_losses >= 3:
        cooling_reasons.append(f"连续 {consecutive_broken_losses} 笔炸板亏损")
    if weekly_drawdown_pct >= 5.0:
        cooling_reasons.append(f"近周期回撤 {weekly_drawdown_pct:.1f}% ≥ 5%")
    if neg_ev_streak:
        cooling_reasons.append(f"滚动20笔EV连续为负（当前 {latest_ev:.2f}%）")

    cooling_off_active = bool(cooling_reasons) and consecutive_wins < 2
    cooling_off_reason = "；".join(cooling_reasons) if cooling_off_active else None

    # 违纪代价统计
    def _group_stats(items: Sequence[Any]) -> dict[str, Any]:
        if not items:
            return {"count": 0, "win_rate": None, "net_pnl": 0.0}
        w = sum(1 for x in items if float(x.net_pnl) > 0)
        return {
            "count": len(items),
            "win_rate": round((w / len(items)) * 100.0, 2),
            "net_pnl": round(sum(float(x.net_pnl) for x in items), 2),
        }

    disciplined = [t for t in trades if t.is_disciplined]
    undisciplined = [t for t in trades if not t.is_disciplined]

    # 按板位与触发模式归因
    board_groups: dict[str, list[Any]] = {}
    mode_groups: dict[str, list[Any]] = {}
    for t in trades:
        board_groups.setdefault(t.board_position or "首板", []).append(t)
        mode_groups.setdefault(t.trigger_mode or "MODE_B_SEAL", []).append(t)

    return {
        "total_trades": total_trades,
        "win_count": len(wins),
        "loss_count": len(losses),
        "win_rate": win_rate,
        "sample_warning": sample_warning,
        "sample_warning_text": sample_warning_text,
        "total_net_pnl": total_net_pnl,
        "avg_pnl": avg_pnl,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "profit_loss_ratio": pl_ratio,
        "latest_rolling_ev": latest_ev,
        "rolling_ev_curve": rolling_ev_curve,
        "cooling_off_active": cooling_off_active,
        "cooling_off_reason": cooling_off_reason,
        "consecutive_broken_losses": consecutive_broken_losses,
        "consecutive_wins": consecutive_wins,
        "disciplined_stats": _group_stats(disciplined),
        "undisciplined_stats": _group_stats(undisciplined),
        "by_board_position": [{"label": k, **_group_stats(v)} for k, v in board_groups.items()],
        "by_trigger_mode": [{"label": k, **_group_stats(v)} for k, v in mode_groups.items()],
    }
