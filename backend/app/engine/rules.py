from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time
from decimal import Decimal
from typing import Optional
from zoneinfo import ZoneInfo

from cachetools import TTLCache

from app.engine.calculator import calc_limit_up_price, map_emotion_cycle, to_decimal
from app.engine.position_tracking import (
    DEFAULT_EXIT_TRACKING, ExitTrackingParameters, decide_exit, describe_exit, minutes_from_open,
)


@dataclass
class MarketRiskEvaluation:
    risk_p0_veto: bool
    risk_data_anomaly: bool
    veto_reasons: list[str] = field(default_factory=list)
    cycle_code: str = "UNKNOWN"
    cycle_label: str = "数据暂缺"
    total_pos_cap: int = 0
    single_pos_cap: int = 0
    strategy_advice: str = ""


@dataclass
class StockOrderbookTick:
    stock_code: str
    stock_name: str
    prev_close: Decimal
    limit_up_price: Decimal
    current_price: Decimal
    pct_change: float
    vwap: Decimal
    turnover_pct: float
    ask1_amount_wan: float  # 卖一挂单金额（万元）
    ask1_decay_3s_pct: float  # 卖一3秒衰减百分比 (0-100)
    ask1_to_5_total_wan: float  # 卖一至卖五总挂单金额（万元）
    seal_amount_wan: float  # 封单金额（万元）
    float_cap_yi: float  # 流通市值（亿元）
    sealed_seconds: int  # 连续封板秒数
    broken_count: int  # 当日炸板次数
    max_pullback_after_break_pct: float  # 首次炸板后最大回落幅度 (%)
    first_touch_time: Optional[time] = None
    sector: str = "主线题材"
    sector_limit_up_count: int | None = None
    trigger_mode: str = "MODE_B_SEAL"  # MODE_A_SWEEP / MODE_B_SEAL
    is_in_active_watchlist: bool = True


@dataclass
class PositionExitTick:
    stock_code: str
    stock_name: str
    prev_close: Decimal
    open_price: Decimal
    current_price: Decimal
    vwap: Decimal
    limit_up_price: Decimal
    was_sealed_yesterday: bool
    current_time: time


@dataclass
class RuleSignal:
    level: str  # P0 / P1 / P2 / P3
    stock_code: Optional[str]
    stock_name: Optional[str]
    title: str
    body: str
    source_footer: str
    target_url: str
    suppressed_by_p0: bool = False
    veto_reason: Optional[str] = None
    signal_type: str = ""
    event_key: str = ""
    important: bool = True


class RuleEngine:
    """
    A 股短线打板 P0-P3 规则状态机（单进程内存防抖锁）。
    - P0 大盘总闸门最高优先级，触发时静默阻断全部 P2 出手信号。
    - TTLCache 内存防抖：P2 180s / P1 300s / P3 600s / P0 持续期间 1800s。
    """

    def __init__(self) -> None:
        self._p2_cache: TTLCache[str, bool] = TTLCache(maxsize=512, ttl=180)
        self._p1_cache: TTLCache[str, bool] = TTLCache(maxsize=512, ttl=300)
        self._p3_cache: TTLCache[str, bool] = TTLCache(maxsize=512, ttl=600)
        self._p0_repeat_cache: TTLCache[str, bool] = TTLCache(maxsize=16, ttl=1800)
        self.last_p0_veto: bool = False

    def reset_debounce(self) -> None:
        self._p2_cache.clear()
        self._p1_cache.clear()
        self._p3_cache.clear()
        self._p0_repeat_cache.clear()

    def evaluate_market_p0(
        self,
        broken_rate: Optional[float],
        limit_down_count: Optional[int],
        yesterday_lu_big_loss_ratio: Optional[float],
        emotion_temp: Optional[float],
    ) -> MarketRiskEvaluation:
        """
        PRD 3.1 大盘防守否决规则（P0 硬约束）：
        - 炸板率 > 35%（封板率 < 65%）
        - 跌停家数 >= 12 家
        - 昨日涨停股当日跌幅 >= 5% 占比 > 25%
        缺数时标记 risk_data_anomaly=True，严禁以 0 兜底误判。
        """
        if broken_rate is None or limit_down_count is None or yesterday_lu_big_loss_ratio is None:
            return MarketRiskEvaluation(
                risk_p0_veto=True,
                risk_data_anomaly=True,
                veto_reasons=["风控核心数据缺失（炸板率、跌停数或昨日涨停大面占比），暂停信号"],
                cycle_code="UNKNOWN",
                cycle_label="数据暂缺",
                total_pos_cap=0,
                single_pos_cap=0,
                strategy_advice="行情数据异常，严禁盲目开仓",
            )

        veto_reasons: list[str] = []
        if broken_rate > 35.0:
            veto_reasons.append(f"全市场炸板率 {broken_rate:.1f}% > 35%（封板率 {100.0 - broken_rate:.1f}% < 65%）")
        if limit_down_count >= 12:
            veto_reasons.append(f"核按钮扩散：全市场跌停 {limit_down_count} 家 ≥ 12 家")
        if yesterday_lu_big_loss_ratio is not None and yesterday_lu_big_loss_ratio > 25.0:
            veto_reasons.append(f"亏钱效应扩散：昨日涨停大面占比 {yesterday_lu_big_loss_ratio:.1f}% > 25%")

        cycle = map_emotion_cycle(emotion_temp, limit_down_count, yesterday_lu_big_loss_ratio)
        return MarketRiskEvaluation(
            risk_p0_veto=len(veto_reasons) > 0,
            risk_data_anomaly=False,
            veto_reasons=veto_reasons,
            cycle_code=cycle.cycle_code,
            cycle_label=cycle.cycle_label,
            total_pos_cap=0 if veto_reasons else cycle.total_pos_cap,
            single_pos_cap=0 if veto_reasons else cycle.single_pos_cap,
            strategy_advice=cycle.strategy_advice,
        )

    def check_p0_transition_signal(
        self,
        risk: MarketRiskEvaluation,
        source_label: str,
        now_str: str,
    ) -> Optional[RuleSignal]:
        """P0 状态切换时生成熔断通知或解除通知；持续期间每 30 分钟提醒一次。"""
        # Retain the last confirmed veto through feed gaps. Missing temperature
        # doesn't hide a real measured threshold crossing, nor clear an old one.
        if risk.risk_data_anomaly or (not risk.risk_p0_veto and risk.cycle_code == "UNKNOWN"):
            return None
        prev = self.last_p0_veto
        self.last_p0_veto = risk.risk_p0_veto

        if risk.risk_p0_veto and not prev:
            self._p0_repeat_cache["p0_active"] = True
            return RuleSignal(
                level="P0",
                stock_code=None,
                stock_name=None,
                title="【P0 熔断级】大盘总闸门触发 · 冻结全部出手信号",
                body="；".join(risk.veto_reasons) + "。系统已锁定全部预案股「出手」按钮，仅允许持仓止损/平仓。",
                source_footer=f"行情源：{source_label} · {now_str}",
                target_url="/market",
                signal_type="P0_TRIGGERED",
            )

        if risk.risk_p0_veto and prev:
            if "p0_active" not in self._p0_repeat_cache:
                self._p0_repeat_cache["p0_active"] = True
                return RuleSignal(
                    level="P0",
                    stock_code=None,
                    stock_name=None,
                    title="【P0 持续警示】大盘防守否决仍在生效",
                    body="；".join(risk.veto_reasons) + "。请保持防守纪律，切勿逆势开仓。",
                    source_footer=f"行情源：{source_label} · {now_str}",
                    target_url="/market",
                    signal_type="P0_REMINDER",
                )
            return None

        if not risk.risk_p0_veto and prev:
            self._p0_repeat_cache.pop("p0_active", None)
            return RuleSignal(
                level="P0",
                stock_code=None,
                stock_name=None,
                title="【P0 解除通知】大盘风控总闸门已解除",
                body=f"当前市场周期：{risk.cycle_label}｜允许总仓位 ≤ {risk.total_pos_cap}%｜单票上限 ≤ {risk.single_pos_cap}%。",
                source_footer=f"行情源：{source_label} · {now_str}",
                target_url="/watchlist",
                signal_type="P0_CLEARED",
            )
        return None

    def check_individual_reverse_veto(self, tick: StockOrderbookTick) -> Optional[str]:
        """PRD 5.4 个股出手反向一票否决条件。"""
        if tick.first_touch_time is not None and tick.first_touch_time >= time(14, 30):
            return "尾盘偷袭板（14:30 后首次触及涨停，次日溢价走弱）"
        if tick.broken_count > 2:
            return f"高频烂板（当日炸板 {tick.broken_count} 次 > 2 次，筹码分歧过大）"
        if tick.turnover_pct > 35.0:
            return f"异常巨量换手（换手率 {tick.turnover_pct:.1f}% > 35%，高位派发风险）"
        return None

    def evaluate_watchlist_tick(
        self,
        tick: StockOrderbookTick,
        risk: MarketRiskEvaluation,
        broken_rate: Optional[float],
        effective_single_cap: int,
        source_label: str = "东方财富实时",
        use_debounce: bool = True,
    ) -> dict:
        """
        评估单只预案股的实时状态（P2 出手 / P3 准备 / 反向否决 / P0 屏蔽），
        返回前端展示态 + 可选待推送 RuleSignal。
        """
        lu_price = calc_limit_up_price(tick.prev_close)
        price = to_decimal(tick.current_price)
        dist_to_lu_pct = float(((lu_price - price) / tick.prev_close) * Decimal("100")) if tick.prev_close > 0 else 99.0
        vwap_bias_pct = (
            float(((price - tick.vwap) / tick.vwap) * Decimal("100")) if tick.vwap > 0 else 0.0
        )

        reverse_veto = self.check_individual_reverse_veto(tick)
        now_str = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%H:%M:%S")

        # 检查是否满足 P2 出手条件
        p2_matched = False
        p2_mode_label = ""
        p2_detail = ""

        if tick.is_in_active_watchlist and reverse_veto is None:
            if tick.trigger_mode == "MODE_A_SWEEP":
                # 模式 A：扫板模式
                near_lu = price >= (lu_price - Decimal("0.01"))
                ask1_fast_decay = tick.ask1_decay_3s_pct >= 50.0 or tick.ask1_amount_wan < 500.0
                market_ok = broken_rate is not None and broken_rate <= 35.0
                if near_lu and ask1_fast_decay and market_ok:
                    p2_matched = True
                    p2_mode_label = "模式A·扫板"
                    p2_detail = f"卖一剩余 {tick.ask1_amount_wan:.0f}万（3秒衰减 {tick.ask1_decay_3s_pct:.0f}%）"
            else:
                # 模式 B：确认封板 / 回封模式（推荐默认）
                at_lu = price >= lu_price
                float_cap_1pct_wan = tick.float_cap_yi * 100.0  # 1% of 流通市值 in 万元
                seal_strong = tick.seal_amount_wan >= 3000.0 or tick.seal_amount_wan >= float_cap_1pct_wan
                first_seal_ok = at_lu and tick.broken_count == 0 and tick.sealed_seconds >= 30 and seal_strong
                reseal_ok = (
                    at_lu
                    and tick.broken_count == 1
                    and tick.max_pullback_after_break_pct <= 2.0
                    and tick.seal_amount_wan >= 1500.0
                )
                if first_seal_ok:
                    p2_matched = True
                    p2_mode_label = "模式B·首封确认"
                    p2_detail = f"封单 {tick.seal_amount_wan:,.0f}万（稳封 {tick.sealed_seconds}秒）"
                elif reseal_ok:
                    p2_matched = True
                    p2_mode_label = "模式B·分歧回封"
                    p2_detail = f"回落 {tick.max_pullback_after_break_pct:.2f}% 后放量回封，封单 {tick.seal_amount_wan:,.0f}万"

        # 检查 P3 准备条件
        data_blocked = risk.risk_data_anomaly or (not risk.risk_p0_veto and risk.cycle_code == "UNKNOWN")
        p3_matched = (
            tick.is_in_active_watchlist
            and not risk.risk_p0_veto
            and effective_single_cap > 0
            and not data_blocked
            and (tick.pct_change >= 8.0 or dist_to_lu_pct <= 2.0)
        )

        status = "WATCHING"
        signal: Optional[RuleSignal] = None

        if reverse_veto is not None:
            status = "REVERSE_VETO"
        elif data_blocked:
            status = "DATA_BLOCKED"
        elif not risk.risk_p0_veto and effective_single_cap <= 0:
            status = "CAP_BLOCKED"
        elif p2_matched:
            if risk.risk_p0_veto:
                status = "P0_BLOCKED"
                # PRD 12.2: P0 否决生效时自动静默屏蔽 P2 推送（仅记录状态，不触发推送）
            else:
                status = "P2_TRIGGER"
                cache_key = f"{tick.stock_code}:P2"
                if (not use_debounce) or (cache_key not in self._p2_cache):
                    if use_debounce:
                        self._p2_cache[cache_key] = True
                    br_text = f"{broken_rate:.1f}%" if broken_rate is not None else "—"
                    signal = RuleSignal(
                        level="P2",
                        stock_code=tick.stock_code,
                        stock_name=tick.stock_name,
                        title=f"【出手确认·{p2_mode_label}】{tick.stock_name}（{tick.stock_code}）触及精准涨停价",
                        body=(
                            f"现价 {price:.2f}（+{tick.pct_change:.2f}%，涨停价 {lu_price:.2f}）｜{p2_detail}｜"
                            f"大盘炸板率 {br_text}（允许）｜建议单票仓位 ≤ {effective_single_cap}%"
                        ),
                        source_footer=f"行情源：{source_label} · {now_str}｜题材归因：{tick.sector}",
                        target_url=f"/watchlist?code={tick.stock_code}",
                        signal_type="P2_ENTRY",
                    )
        elif p3_matched:
            status = "P3_PREPARE"
            cache_key = f"{tick.stock_code}:P3"
            if (not use_debounce) or (cache_key not in self._p3_cache):
                if use_debounce:
                    self._p3_cache[cache_key] = True
                signal = RuleSignal(
                    level="P3",
                    stock_code=tick.stock_code,
                    stock_name=tick.stock_name,
                    title=f"【准备预警】{tick.stock_name}（{tick.stock_code}）逼近涨停",
                    body=(
                        f"现价 {price:.2f}（+{tick.pct_change:.2f}%，距涨停 {dist_to_lu_pct:.2f}%）｜"
                        f"卖一至卖五 {tick.ask1_to_5_total_wan:,.0f}万｜均线乖离 {vwap_bias_pct:+.2f}%｜"
                        f"换手 {tick.turnover_pct:.1f}%"
                        + (f"｜板块涨停 {tick.sector_limit_up_count} 家" if tick.sector_limit_up_count is not None else "")
                    ),
                    source_footer=f"行情源：{source_label} · {now_str}｜题材归因：{tick.sector}",
                    target_url=f"/watchlist?code={tick.stock_code}",
                    signal_type="P3_PREPARE",
                )

        return {
            "status": status,
            "limit_up_price": float(lu_price),
            "dist_to_lu_pct": round(dist_to_lu_pct, 2),
            "vwap_bias_pct": round(vwap_bias_pct, 2),
            "reverse_veto_reason": reverse_veto,
            "p0_blocked": risk.risk_p0_veto,
            "signal": signal,
        }

    def evaluate_next_day_exit(
        self,
        pos: PositionExitTick,
        source_label: str = "东方财富实时",
        use_debounce: bool = True,
        parameters: ExitTrackingParameters = DEFAULT_EXIT_TRACKING,
    ) -> dict:
        """
        PRD Section 7 次日持仓离场三档可执行纪律：
        1. 强势高开 (>= +3.0%)：观察至 10:00；若封板锁仓；若上冲无力跌破分时均线 -> 分批止盈
        2. 平开/小幅高开 (0.0% ~ +3.0%)：开盘 15-30 分钟无法转强 (> +5%) 或跌破 0% -> 止盈/保本离场
        3. 弱势低开 (<= -3.0%) 或昨日炸板：严禁补仓；开盘 5-15 分钟反抽无法站稳分时均线 -> 无条件止损
        """
        open_pct = float(((pos.open_price - pos.prev_close) / pos.prev_close) * Decimal("100"))
        cur_pct = float(((pos.current_price - pos.prev_close) / pos.prev_close) * Decimal("100"))
        below_vwap = pos.current_price < pos.vwap
        sealed_today = pos.current_price >= pos.limit_up_price
        now_str = pos.current_time.strftime("%H:%M:%S")

        tier, action = decide_exit(
            open_pct, cur_pct, below_vwap, sealed_today, pos.was_sealed_yesterday,
            minutes_from_open(pos.current_time), parameters,
        )
        guidance = describe_exit(tier, action, parameters)

        signal: Optional[RuleSignal] = None
        if action not in ("HOLD", "LOCK_LIMIT_UP"):
            cache_key = f"{pos.stock_code}:P1:{action}"
            if (not use_debounce) or (cache_key not in self._p1_cache):
                if use_debounce:
                    self._p1_cache[cache_key] = True
                signal = RuleSignal(
                    level="P1",
                    stock_code=pos.stock_code,
                    stock_name=pos.stock_name,
                    title=f"【P1 持仓离场提醒】{pos.stock_name}（{pos.stock_code}）触发次日离场纪律",
                    body=(
                        f"现价 {pos.current_price:.2f}（{cur_pct:+.2f}%）｜开盘 {open_pct:+.2f}%｜"
                        f"分时均价 {pos.vwap:.2f}｜指令：{guidance}"
                    ),
                    source_footer=f"行情源：{source_label} · {now_str}",
                    target_url="/portfolio",
                    signal_type=action,
                )

        return {
            "tier": tier,
            "action": action,
            "open_pct": round(open_pct, 2),
            "current_pct": round(cur_pct, 2),
            "below_vwap": below_vwap,
            "guidance": guidance,
            "signal": signal,
        }
