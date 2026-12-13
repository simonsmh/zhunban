from __future__ import annotations

import csv
import io
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, time
from decimal import Decimal
from typing import Any, Literal

from app.engine.calculator import calc_limit_up_price, calc_trade_fees
from app.engine.exit_backtest import (
    FIXED_STOP_LOSS_PCT, FIXED_TAKE_PROFIT_PCT, ExcludedPosition, ExitPolicy, Sample, TimelineRun,
    fixed_exit_signal, get_timeline_run,
)
from app.engine.position_tracking import CONTINUOUS_ENTRY_END, EXIT_START, ExitTrackingParameters, decide_exit, describe_exit


TimelinePhase = Literal["full", "training", "comparison"]
TimelineScheme = Literal["baseline", "experiment", "optimized"]
FIXED_EXIT_GUIDANCE = {
    "STOP_LOSS_FROM_ENTRY": f"相对模拟买入价达到 {FIXED_STOP_LOSS_PCT}% 止损线。",
    "TAKE_PROFIT_FROM_ENTRY": f"相对模拟买入价达到 +{FIXED_TAKE_PROFIT_PCT}% 止盈线。",
    "HOLD": f"继续观察相对模拟买入价的 {FIXED_STOP_LOSS_PCT}% 止损和 +{FIXED_TAKE_PROFIT_PCT}% 止盈。",
}


def _moment(day: date, minute: time) -> str:
    return f"{day.isoformat()}T{minute:%H:%M}"


def _clock(minute: int) -> time:
    total_minutes = EXIT_START.hour * 60 + EXIT_START.minute + minute
    return time(*divmod(total_minutes, 60))


@dataclass(frozen=True, slots=True)
class Profit:
    realized: int = 0
    floating: int = 0
    valued: int = 0

    def payload(self) -> dict[str, float]:
        return {
            "net": (self.realized + self.floating + self.valued) / 100,
            "realized": self.realized / 100,
            "floating": self.floating / 100,
            "valued": self.valued / 100,
        }


@dataclass(frozen=True, slots=True)
class StockPoint:
    moment: str
    operation: str
    position: str
    guidance: str
    price: Decimal | None = None
    vwap: Decimal | None = None
    pct: float | None = None
    change: Decimal | None = None
    signal: str | None = None
    tier: str | None = None
    profit: Profit = Profit()

    def payload(self) -> dict[str, Any]:
        return {
            "moment": self.moment, "operation": self.operation, "position": self.position, "guidance": self.guidance,
            "price": self.price, "vwap": self.vwap, "pct": self.pct, "change": self.change,
            "signal": self.signal, "tier": self.tier, "pnl": self.profit.payload(),
        }


@dataclass(slots=True)
class Frame:
    operations: Counter[str] = field(default_factory=Counter)
    signals: Counter[str] = field(default_factory=Counter)
    marks: Counter[str] = field(default_factory=Counter)
    highlights: list[dict[str, Any]] = field(default_factory=list)
    realized: int = 0
    floating: int = 0
    valued: int = 0
    holding: int = 0
    pending: int = 0


def _stock_points(
    case: Sample | ExcludedPosition, parameters: ExitTrackingParameters, exit_policy: ExitPolicy,
) -> Iterator[StockPoint]:
    if isinstance(case, ExcludedPosition):
        if case.order_at is not None:
            yield StockPoint(
                _moment(case.buy_date, case.order_at), "BUY_ORDER", "PENDING",
                "首次在分钟行情中观察到涨停，模拟挂涨停价买单。", price=case.limit_price,
            )
        yield StockPoint(
            _moment(case.buy_date, CONTINUOUS_ENTRY_END), "NO_FILL", "UNFILLED",
            "连续竞价结束，未出现符合模拟条件的开板成交，撤销模拟买单。"
            if case.order_at is not None else "连续竞价结束，分钟行情内未观察到触板，未挂单。",
        )
        return

    entry = case.entry
    simulation = entry.simulated_entry
    if simulation is None:
        raise LookupError("缺少可回放的盘中入场记录")
    yield StockPoint(
        _moment(entry.entry_date, simulation.order_at), "BUY_ORDER", "PENDING",
        "首次在分钟行情中观察到涨停，模拟挂涨停价买单。", price=entry.buy_price,
    )
    profit = Profit(floating=case.net_cents_at_price(simulation.market_price))
    yield StockPoint(
        _moment(entry.entry_date, simulation.filled_at), "BUY_FILL", "HOLDING",
        f"观察价低于涨停价，分钟成交量约 {simulation.minute_shares:g} 股，符合模拟成交条件。",
        price=simulation.market_price, profit=profit,
    )

    position = "HOLDING"
    prior_price = entry.prev_close
    limit_price = calc_limit_up_price(entry.prev_close)
    last_minute = len(case.prices) - 1
    for minute, (price, vwap) in enumerate(zip(case.prices, case.vwaps)):
        pct = float((price - entry.prev_close) / entry.prev_close * 100)
        operation, signal, tier = "OBSERVE", None, None
        if position == "SOLD":
            guidance = "此方案已退出。已实现净盈亏固定，后续行情继续更新。"
        else:
            if exit_policy == "fixed_bracket":
                signal = fixed_exit_signal(entry.buy_price, price)
                guidance = FIXED_EXIT_GUIDANCE[signal]
            else:
                tier, signal = decide_exit(
                    case.open_pct, pct, price < vwap, price >= limit_price, entry.was_sealed, minute, parameters,
                )
                guidance = describe_exit(tier, signal, parameters, _clock(last_minute))
            net = case.net_cents_at(minute)
            if signal not in ("HOLD", "LOCK_LIMIT_UP"):
                operation, position, profit = "SELL", "SOLD", Profit(realized=net)
            elif minute == last_minute:
                operation, position, profit = "END_MARK", "VALUED", Profit(valued=net)
            else:
                profit = Profit(floating=net)
        yield StockPoint(
            _moment(entry.session_date, _clock(minute)), operation, position, guidance,
            price, vwap, round(pct, 4), price - prior_price, signal, tier, profit,
        )
        prior_price = price


def comparison_csv(timeline_id: str) -> str:
    """Actual comparison set only. Unfilled orders and optimization training rows are not trades."""
    run = get_timeline_run(timeline_id)
    if not run.comparison:
        raise LookupError("没有已模拟成交的可比样本")
    variants = [("基准", run.baseline, "tracking"), ("实验", run.experiment, run.experiment_exit_policy)]
    if run.best:
        variants.append(("寻优", run.best, "tracking"))
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    columns = ["结果", "时间", "价格", "双边税费", "净盈亏", "触发条件"]
    writer.writerow(["股票代码", "股票名称", "买入日", "模拟挂单时刻", "模拟成交时刻", "买入价", "股数",
                     "买入金额", "当日收盘状态", "离场日", "离场日开盘价",
                     *(name + field for name, _, _ in variants for field in columns)])
    for sample in run.comparison:
        e = sample.entry
        entry = e.simulated_entry
        if entry is None:
            raise LookupError("缺少模拟买入明细")
        name = e.name.strip()
        if name.startswith(("=", "+", "-", "@")):
            name = "'" + name
        symbol = e.code + (".SH" if e.code.startswith("6") else ".SZ")
        values = [symbol, name, e.entry_date, entry.order_at.strftime("%H:%M"), entry.filled_at.strftime("%H:%M"),
                  e.buy_price, e.shares, sample.entry_cost, "封板" if e.was_sealed else "炸板", e.session_date, e.open_price]
        for _, params, policy in variants:
            point = next(p for p in _stock_points(sample, params, policy) if p.operation in ("SELL", "END_MARK"))
            if point.price is None:
                raise LookupError("缺少相应分钟行情")
            fees = calc_trade_fees(e.buy_price, point.price, e.shares)
            values.extend(["触发退出" if point.operation == "SELL" else "末价估值", point.moment[-5:], point.price,
                           fees.fee_total, fees.net_pnl, point.guidance])
        writer.writerow(values)
    return "\ufeff" + buffer.getvalue()


def _cases(
    run: TimelineRun, phase: TimelinePhase, scheme: TimelineScheme,
) -> tuple[tuple[Sample | ExcludedPosition, ...], ExitTrackingParameters, ExitPolicy]:
    if phase != "full" and not run.training:
        raise LookupError("当前回测没有独立的训练和验证阶段")
    if scheme == "optimized" and (phase != "comparison" or run.best is None):
        raise LookupError("寻优方案可在样本外验证阶段回放")
    params = {"baseline": run.baseline, "experiment": run.experiment, "optimized": run.best}[scheme]
    if params is None:
        raise LookupError("当前回测没有寻优结果")
    samples = {"full": run.samples, "training": run.training, "comparison": run.comparison}[phase]
    days = {sample.session_date for sample in samples}
    unfilled = tuple(row for row in run.unfilled if phase == "full" or row.session_date in days)
    exit_policy = run.experiment_exit_policy if scheme == "experiment" else "tracking"
    return (*samples, *unfilled), params, exit_policy


def _sample_label(sample_id: int, case: Sample | ExcludedPosition) -> dict[str, Any]:
    if isinstance(case, ExcludedPosition):
        return {
            "id": sample_id, "code": case.stock_code, "name": case.stock_name,
            "buy_date": case.buy_date, "session_date": case.session_date, "filled": False,
        }
    entry = case.entry
    return {
        "id": sample_id, "code": entry.code, "name": entry.name or entry.code,
        "buy_date": entry.entry_date, "session_date": entry.session_date, "filled": True,
        "closed_sealed": entry.was_sealed,
    }


def build_timeline(timeline_id: str, phase: TimelinePhase, scheme: TimelineScheme) -> dict[str, Any]:
    cases, parameters, exit_policy = _cases(get_timeline_run(timeline_id), phase, scheme)
    frames: defaultdict[str, Frame] = defaultdict(Frame)
    labels = []
    for sample_id, case in enumerate(cases):
        labels.append(_sample_label(sample_id, case))
        previous_profit = Profit()
        previous_position = None
        previous_signal = None
        for point in _stock_points(case, parameters, exit_policy):
            frame = frames[point.moment]
            if point.operation != "OBSERVE":
                frame.operations[point.operation] += 1
                if len(frame.highlights) < 6:
                    frame.highlights.append({"id": sample_id, "operation": point.operation})
            if point.signal:
                frame.signals[point.signal] += 1
                if point.signal == "LOCK_LIMIT_UP" and previous_signal != point.signal:
                    frame.operations["LOCK_LIMIT_UP"] += 1
                    if len(frame.highlights) < 6:
                        frame.highlights.append({"id": sample_id, "operation": "LOCK_LIMIT_UP"})
            if point.change is not None:
                direction = "up" if point.change > 0 else "down" if point.change < 0 else "flat"
                frame.marks[direction] += 1
            frame.realized += point.profit.realized - previous_profit.realized
            frame.floating += point.profit.floating - previous_profit.floating
            frame.valued += point.profit.valued - previous_profit.valued
            frame.holding += (point.position == "HOLDING") - (previous_position == "HOLDING")
            frame.pending += (point.position == "PENDING") - (previous_position == "PENDING")
            previous_profit, previous_position, previous_signal = point.profit, point.position, point.signal

    realized = floating = valued = holding = pending = 0
    moments = []
    for moment, frame in sorted(frames.items()):
        realized += frame.realized
        floating += frame.floating
        valued += frame.valued
        holding += frame.holding
        pending += frame.pending
        moments.append({
            "moment": moment, "operations": dict(frame.operations), "signals": dict(frame.signals),
            "market": dict(frame.marks), "pnl": Profit(realized, floating, valued).payload(),
            "holding": holding, "pending": pending, "highlights": frame.highlights,
        })
    return {"samples": labels, "frames": moments}


def build_stock_timeline(
    timeline_id: str, phase: TimelinePhase, scheme: TimelineScheme, sample_id: int,
) -> dict[str, Any]:
    run = get_timeline_run(timeline_id)
    cases, parameters, exit_policy = _cases(run, phase, scheme)
    if not 0 <= sample_id < len(cases):
        raise LookupError("该阶段没有此样本")
    case = cases[sample_id]
    return {
        "sample": _sample_label(sample_id, case),
        "shares": case.entry.shares if isinstance(case, Sample) else run.shares,
        "buy_price": case.entry.buy_price if isinstance(case, Sample) else case.limit_price,
        "prev_close": case.entry.prev_close if isinstance(case, Sample) else None,
        "frames": [point.payload() for point in _stock_points(case, parameters, exit_policy)],
    }
