from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import date, time
from decimal import Decimal, InvalidOperation
from itertools import product
from typing import Any

from pydantic import BaseModel, Field, model_validator

from app.engine.calculator import calc_limit_up_price, calc_trade_fees
from app.engine.position_tracking import ExitTrackingParameters, minutes_from_open, decide_exit


CSV_COLUMNS = (
    "sample_id", "stock_code", "entry_date", "session_date", "buy_price", "shares", "was_sealed",
    "prev_close", "open_price", "time", "price", "vwap",
)


class ExitBacktestRequest(BaseModel):
    csv_text: str = Field(..., min_length=1, max_length=2_000_000)
    experiment: ExitTrackingParameters
    start_date: date | None = None
    end_date: date | None = None
    horizon_minutes: int = Field(default=30, ge=5, le=30)
    optimize: bool = False

    @model_validator(mode="after")
    def validate_dates(self) -> ExitBacktestRequest:
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("开始日期不能晚于结束日期")
        return self


@dataclass(frozen=True)
class Entry:
    code: str
    entry_date: date
    session_date: date
    buy_price: Decimal
    shares: int
    was_sealed: bool
    prev_close: Decimal
    open_price: Decimal


@dataclass(frozen=True)
class Observation:
    current_pct: float
    below_vwap: bool
    at_limit: bool
    net_cents: int


@dataclass(frozen=True)
class Sample:
    session_date: date
    open_pct: float
    was_sealed: bool
    entry_cost: Decimal
    observations: list[Observation]


def _price(raw: str) -> Decimal:
    if len(raw) > 20 or not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,4})?", raw):
        raise ValueError("价格须为最多四位小数的正数")
    value = Decimal(raw)
    if not 0 < value <= 1_000_000:
        raise ValueError("价格超出有效范围")
    return value


def _load_samples(request: ExitBacktestRequest) -> tuple[list[Sample], int]:
    reader = csv.DictReader(io.StringIO(request.csv_text.removeprefix("\ufeff")))
    if not reader.fieldnames or not set(CSV_COLUMNS).issubset(reader.fieldnames):
        raise ValueError("CSV 缺少必要列，请使用分时回测模板")

    groups: dict[str, tuple[Entry, dict[int, tuple[Decimal, Decimal]]]] = {}
    for raw in reader:
        try:
            row = {key: (raw[key] or "").strip() for key in CSV_COLUMNS}
            session_date = date.fromisoformat(row["session_date"])
            if (request.start_date and session_date < request.start_date) or (
                request.end_date and session_date > request.end_date
            ):
                continue
            sample_id = row["sample_id"]
            if not sample_id or not re.fullmatch(r"(?:00[0-3]|60[0135])[0-9]{3}", row["stock_code"]):
                raise ValueError("缺少样本编号，或股票代码不属于沪深主板")
            entry_date = date.fromisoformat(row["entry_date"])
            if entry_date >= session_date or session_date.weekday() >= 5:
                raise ValueError("离场数据须属于买入之后的交易日")
            if row["was_sealed"] not in {"0", "1"}:
                raise ValueError("was_sealed 须为 0 或 1")
            shares = int(row["shares"])
            if not 0 < shares <= 10_000_000:
                raise ValueError("股数超出有效范围")
            at = time.fromisoformat(row["time"])
            if at.second or at.microsecond or at.tzinfo is not None:
                raise ValueError("time 须为北京时间整分钟 HH:MM")
            entry = Entry(
                row["stock_code"], entry_date, session_date, _price(row["buy_price"]), shares,
                row["was_sealed"] == "1", _price(row["prev_close"]), _price(row["open_price"]),
            )
            previous, points = groups.setdefault(sample_id, (entry, {}))
            if previous != entry:
                raise ValueError("同一样本的交易字段不一致")
            minute = minutes_from_open(at)
            if 0 <= minute <= request.horizon_minutes:
                if minute in points:
                    raise ValueError("同一样本的分钟重复")
                points[minute] = (_price(row["price"]), _price(row["vwap"]))
        except (ValueError, InvalidOperation) as exc:
            raise ValueError(f"CSV 第 {reader.line_num} 行：{exc}") from exc

    samples = []
    for entry, points in groups.values():
        if len(points) != request.horizon_minutes + 1:
            continue
        cap = calc_limit_up_price(entry.prev_close)
        observations = [
            Observation(
                float((price - entry.prev_close) / entry.prev_close * 100),
                price < vwap, price >= cap,
                int(calc_trade_fees(entry.buy_price, price, entry.shares).net_pnl * 100),
            )
            for _, (price, vwap) in sorted(points.items())
        ]
        samples.append(Sample(
            entry.session_date, float((entry.open_price - entry.prev_close) / entry.prev_close * 100),
            entry.was_sealed, entry.buy_price * entry.shares, observations,
        ))
    samples.sort(key=lambda sample: sample.session_date)
    return samples, len(groups) - len(samples)


def _exit_outcome(sample: Sample, parameters: ExitTrackingParameters) -> tuple[int, bool]:
    for minute, point in enumerate(sample.observations):
        _, action = decide_exit(
            sample.open_pct, point.current_pct, point.below_vwap, point.at_limit,
            sample.was_sealed, minute, parameters,
        )
        if action not in {"HOLD", "LOCK_LIMIT_UP"}:
            return point.net_cents, True
    return sample.observations[-1].net_cents, False


def _measure(samples: list[Sample], parameters: ExitTrackingParameters) -> dict[str, Any]:
    outcomes = [_exit_outcome(sample, parameters) for sample in samples]
    pnl = Decimal(sum(net for net, _ in outcomes)) / 100
    triggered = sum(signal for _, signal in outcomes)
    return {
        "parameters": parameters.model_dump(),
        "net_pnl": float(pnl),
        "return_pct": round(float(pnl / sum(sample.entry_cost for sample in samples) * 100), 4),
        "win_rate": round(sum(net > 0 for net, _ in outcomes) / len(outcomes) * 100, 2),
        "triggered": triggered,
        "valued_at_end": len(outcomes) - triggered,
    }


def _parameter_grid(seed: ExitTrackingParameters):
    def candidates(value: int | float, step: int, low: int | float, high: int | float):
        return dict.fromkeys((value, max(low, round(value - step, 4)), min(high, round(value + step, 4))))

    for weak, strong, weak_wait, flat_wait, target in product(
        candidates(seed.weak_open_pct, 1, -10, 0),
        candidates(seed.strong_open_pct, 1, 0.1, 10),
        candidates(seed.weak_wait_minutes, 3, 0, 30),
        candidates(seed.flat_wait_minutes, 5, 0, 30),
        candidates(seed.flat_target_pct, 1, 0.1, 10),
    ):
        yield ExitTrackingParameters(
            weak_open_pct=weak, strong_open_pct=strong, weak_wait_minutes=weak_wait,
            flat_wait_minutes=flat_wait, flat_target_pct=target,
        )


def _window(samples: list[Sample]) -> dict[str, Any]:
    return {
        "start_date": samples[0].session_date.isoformat(),
        "end_date": samples[-1].session_date.isoformat(),
        "sessions": len({sample.session_date for sample in samples}),
        "samples": len(samples),
    }


def run_exit_backtest(request: ExitBacktestRequest, baseline: ExitTrackingParameters) -> dict[str, Any]:
    samples, excluded = _load_samples(request)
    if not samples:
        raise ValueError("没有覆盖完整观察窗口的样本，请提供 09:30 起每分钟的数据")
    training = None
    omitted_sessions = 0
    trials = 0
    optimized = None
    comparison = samples
    if request.optimize:
        sessions = sorted({sample.session_date for sample in samples})
        half = len(sessions) // 2
        if not half:
            raise ValueError("寻优至少需要两个不同交易日的完整样本，分别用于训练和验证")
        training = [sample for sample in samples if sample.session_date <= sessions[half - 1]]
        comparison = [sample for sample in samples if sample.session_date >= sessions[-half]]
        omitted_sessions = len(sessions) % 2
        grid = list(_parameter_grid(request.experiment))
        trials = len(grid)
        best = max(grid, key=lambda params: sum(_exit_outcome(sample, params)[0] for sample in training))
        optimized = _measure(comparison, best)

    return {
        "observation_minutes": request.horizon_minutes,
        "excluded_samples": excluded,
        "omitted_sessions": omitted_sessions,
        "comparison": _window(comparison),
        "training": _window(training) if training else None,
        "trials": trials,
        "baseline": _measure(comparison, baseline),
        "experiment": _measure(comparison, request.experiment),
        "optimized": optimized,
    }
