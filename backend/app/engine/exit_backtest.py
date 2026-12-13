from __future__ import annotations

import csv
import hmac
import io
import re
import secrets
from bisect import bisect_left, bisect_right
from collections import OrderedDict, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, time
from decimal import Decimal, InvalidOperation
from functools import cache
from itertools import accumulate, product
from operator import itemgetter, or_
from threading import Lock
from time import monotonic
from typing import Any, Literal

from cachetools import TTLCache

from app.access import current_access
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.engine.calculator import calc_limit_up_price, calc_trade_fees
from app.engine.position_tracking import ExitTrackingParameters, minutes_from_open


CSV_COLUMNS = (
    "sample_id", "stock_code", "entry_date", "session_date", "buy_price", "shares", "was_sealed",
    "prev_close", "open_price", "time", "price", "vwap",
)
STOCK_CODE = re.compile(r"(?:00[0-3]|60[0135])[0-9]{3}")
PRICE = re.compile(r"[0-9]+(?:\.[0-9]{1,4})?")
ExitPolicy = Literal["tracking", "fixed_bracket"]
FIXED_STOP_LOSS_PCT = -2
FIXED_TAKE_PROFIT_PCT = 4


def fixed_exit_parameters() -> dict[str, int]:
    return {"stop_loss_pct": FIXED_STOP_LOSS_PCT, "take_profit_pct": FIXED_TAKE_PROFIT_PCT}


def fixed_exit_signal(buy_price: Decimal, price: Decimal) -> str:
    if price * 100 <= buy_price * (100 + FIXED_STOP_LOSS_PCT):
        return "STOP_LOSS_FROM_ENTRY"
    if price * 100 >= buy_price * (100 + FIXED_TAKE_PROFIT_PCT):
        return "TAKE_PROFIT_FROM_ENTRY"
    return "HOLD"


class LimitUpSelection(BaseModel):
    model_config = ConfigDict(frozen=True)

    include_broken: bool = True
    min_streak: int = Field(default=1, ge=1)
    max_streak: int | None = Field(default=None, ge=1)
    shares: int = Field(default=100, ge=100, le=10_000_000, multiple_of=100)
    min_price: Decimal | None = Field(default=None, gt=0, le=1_000_000)
    max_price: Decimal | None = Field(default=None, gt=0, le=1_000_000)
    min_market_cap_yi: Decimal | None = Field(default=None, gt=0, le=1_000_000)
    max_market_cap_yi: Decimal | None = Field(default=None, gt=0, le=1_000_000)

    @model_validator(mode="after")
    def validate_ranges(self) -> LimitUpSelection:
        if self.max_streak is not None and self.min_streak > self.max_streak:
            raise ValueError("最高连板数不能小于最低连板数")
        for low, high, name in (
            (self.min_price, self.max_price, "股价"),
            (self.min_market_cap_yi, self.max_market_cap_yi, "总市值"),
        ):
            if low is not None and high is not None and low > high:
                raise ValueError(f"最高{name}不能小于最低{name}")
        return self


DEFENSIVE_LIMIT_UP_SELECTION = LimitUpSelection(
    min_price=5, max_price=50, min_market_cap_yi=20, max_market_cap_yi=180,
)


class ExitBacktestRequest(BaseModel):
    csv_text: str | None = Field(default=None, min_length=1, max_length=2_000_000)
    replay_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    source: Literal["positions", "limit_up"] | None = None
    limit_up: LimitUpSelection | None = None
    experiment: ExitTrackingParameters
    start_date: date | None = None
    end_date: date | None = None
    horizon_minutes: int = Field(default=30, ge=5, le=30)
    optimize: bool = False
    include_timeline: bool = False
    exit_policy: ExitPolicy = "tracking"

    @model_validator(mode="after")
    def validate_input(self) -> ExitBacktestRequest:
        if sum(value is not None for value in (self.csv_text, self.replay_id, self.source)) != 1:
            raise ValueError("请选择样本来源、CSV 或已有回测编号")
        if self.limit_up is not None and self.source != "limit_up" and self.replay_id is None:
            raise ValueError("涨停筛选参数仅适用于涨停池回测")
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("开始日期不能晚于结束日期")
        if self.exit_policy == "fixed_bracket":
            if self.source != "limit_up" and self.replay_id is None:
                raise ValueError("固定止盈止损仅适用于涨停池回测")
            if self.optimize:
                raise ValueError("固定止盈止损请使用等时长回测")
        return self


@dataclass(frozen=True, slots=True)
class SimulatedEntry:
    order_at: time
    filled_at: time
    market_price: Decimal
    minute_shares: Decimal


@dataclass(frozen=True, slots=True)
class Entry:
    code: str
    entry_date: date
    session_date: date
    buy_price: Decimal
    shares: int
    was_sealed: bool
    prev_close: Decimal
    open_price: Decimal
    name: str = ""
    simulated_entry: SimulatedEntry | None = None


@dataclass(frozen=True, slots=True)
class Sample:
    entry: Entry
    open_pct: float
    entry_cost: Decimal
    prices: tuple[Decimal, ...]
    vwaps: tuple[Decimal, ...]
    below_vwap_mask: int
    strong_minute: int
    negative_mask: int
    pct_levels: tuple[float, ...]
    pct_masks: tuple[int, ...]
    _net_cents: dict[Decimal, int] = field(default_factory=dict, init=False, repr=False, compare=False)

    @property
    def session_date(self) -> date:
        return self.entry.session_date

    def below_target_mask(self, target: float) -> int:
        return self.pct_masks[bisect_left(self.pct_levels, target)]

    def net_cents_at(self, minute: int) -> int:
        return self.net_cents_at_price(self.prices[minute])

    def net_cents_at_price(self, price: Decimal) -> int:
        net = self._net_cents.get(price)
        if net is None:
            net = int(calc_trade_fees(self.entry.buy_price, price, self.entry.shares).net_pnl * 100)
            self._net_cents[price] = net
        return net


@dataclass(slots=True)
class SampleRows:
    fields: tuple[str, ...]
    entry: Entry
    points: dict[int, tuple[Decimal, Decimal]] = field(default_factory=dict)


class ReplayExpired(ValueError):
    pass


PositionExclusionReason = Literal[
    "demo", "invalid_entry", "ambiguous_close", "unavailable_session", "missing_market", "incomplete_window",
    "missing_entry_market", "unfilled_entry", "outside_price_range", "outside_market_cap_range", "missing_market_cap",
]


class ExcludedPosition(BaseModel):
    position_id: int | None = None
    stock_code: str
    stock_name: str
    buy_date: date
    session_date: date
    reason: PositionExclusionReason
    order_at: time | None = None
    limit_price: Decimal | None = None


class PositionBacktestCoverage(BaseModel):
    available_sessions: list[date]
    included_samples: int
    included_sessions: int
    excluded: list[ExcludedPosition]


class LimitUpDayCoverage(BaseModel):
    buy_date: date
    session_date: date | None
    source: Literal["fuyao", "eastmoney"] | None = None
    status: Literal["loaded", "missing_pool", "missing_break_pool", "unavailable_session"]
    break_source: Literal["fuyao", "eastmoney"] | None = None
    broken_matches: int = 0
    matched: int | None = None
    missing_minutes: Literal["entry", "exit", "pending_exit"] | None = None


class LimitUpBacktestCoverage(PositionBacktestCoverage):
    available_entry_dates: list[date]
    entry_days: list[LimitUpDayCoverage]
    requested_start_date: date | None = None
    requested_end_date: date | None = None
    archived_sessions: list[date] = Field(default_factory=list)
    archived_samples: int = 0
    include_broken: bool = True
    broken_samples: int = 0


class InsufficientMarketSamples(ValueError):
    def __init__(
        self, message: str, coverage: PositionBacktestCoverage, replay_id: str | None, timeline_id: str | None = None,
    ):
        super().__init__(message)
        self.coverage = coverage
        self.replay_id = replay_id
        self.timeline_id = timeline_id


@dataclass(frozen=True, slots=True)
class BacktestReplay:
    samples: tuple[Sample, ...]
    excluded: int
    expires_at: float
    coverage: PositionBacktestCoverage | LimitUpBacktestCoverage | None = None


@dataclass(frozen=True, slots=True)
class TimelineRun:
    samples: tuple[Sample, ...]
    training: tuple[Sample, ...]
    comparison: tuple[Sample, ...]
    unfilled: tuple[ExcludedPosition, ...]
    baseline: ExitTrackingParameters
    experiment: ExitTrackingParameters
    best: ExitTrackingParameters | None
    shares: int | None
    experiment_exit_policy: ExitPolicy = "tracking"


REPLAY_TTL_SECONDS = 300
MAX_REPLAYS = 2
_replay_secret = secrets.token_bytes(32)
_replay_lock = Lock()
ReplayKey = tuple[str, str, date | None, date | None, int, LimitUpSelection | None]
_replays: OrderedDict[ReplayKey, BacktestReplay] = OrderedDict()
_timeline_runs: TTLCache[tuple[str, str], TimelineRun] = TTLCache(maxsize=8, ttl=1800)


def store_timeline_run(run: TimelineRun) -> str:
    timeline_id = secrets.token_hex(16)
    with _replay_lock:
        _timeline_runs[current_access.get().account, timeline_id] = run
    return timeline_id


def get_timeline_run(timeline_id: str) -> TimelineRun:
    with _replay_lock:
        run = _timeline_runs.get((current_access.get().account, timeline_id))
    if run is None:
        raise ReplayExpired("时间轴已过期，请重新运行回测")
    return run


def _price(raw: str) -> Decimal:
    if len(raw) > 20 or not PRICE.fullmatch(raw):
        raise ValueError("价格须为最多四位小数的正数")
    value = Decimal(raw)
    if not 0 < value <= 1_000_000:
        raise ValueError("价格超出有效范围")
    return value


def _minute(raw: str) -> int:
    at = time.fromisoformat(raw)
    if at.second or at.microsecond or at.tzinfo is not None:
        raise ValueError("time 须为北京时间整分钟 HH:MM")
    return minutes_from_open(at)


def _replay_key(request: ExitBacktestRequest, replay_id: str) -> ReplayKey:
    return current_access.get().account, replay_id, request.start_date, request.end_date, request.horizon_minutes, request.limit_up


def _store_replay(request: ExitBacktestRequest, replay_id: str, replay: BacktestReplay) -> None:
    key = _replay_key(request, replay_id)
    with _replay_lock:
        _replays[key] = replay
        _replays.move_to_end(key)
        if len(_replays) > MAX_REPLAYS:
            _replays.popitem(last=False)


def _load_replay(request: ExitBacktestRequest) -> tuple[BacktestReplay, str]:
    csv_text = request.csv_text
    replay_id = request.replay_id
    if replay_id is None:
        # Content identity is scoped to this process and window, with no raw CSV retained in the cache.
        assert csv_text is not None
        digest = hmac.new(_replay_secret, f"{_replay_key(request, '')}\n".encode(), "sha256")
        digest.update(csv_text.encode())
        replay_id = digest.hexdigest()
    key = _replay_key(request, replay_id)
    with _replay_lock:
        now = monotonic()
        for expired in [key for key, value in _replays.items() if value.expires_at <= now]:
            del _replays[expired]
        cached = _replays.get(key)
        if cached is not None:
            _replays.move_to_end(key)
            return cached, replay_id
    if csv_text is None:
        raise ReplayExpired("回测样本已过期，请重新获取")

    samples, excluded = _parse_samples(csv_text, request.start_date, request.end_date, request.horizon_minutes)
    replay = BacktestReplay(samples, excluded, monotonic() + REPLAY_TTL_SECONDS)
    if samples:
        _store_replay(request, replay_id, replay)
    return replay, replay_id


def _parse_samples(
    csv_text: str, start_date: date | None, end_date: date | None, horizon_minutes: int,
) -> tuple[tuple[Sample, ...], int]:
    reader = csv.reader(io.StringIO(csv_text.removeprefix("\ufeff")))
    columns = {name: index for index, name in enumerate(next(reader, []))}
    if not set(CSV_COLUMNS).issubset(columns):
        raise ValueError("CSV 缺少必要列，请使用分时回测模板")
    read_fields = itemgetter(*(columns[name] for name in CSV_COLUMNS))
    width = max(columns[name] for name in CSV_COLUMNS) + 1
    parse_date = cache(date.fromisoformat)
    parse_minute = cache(_minute)
    parse_price = cache(_price)
    groups: dict[str, SampleRows] = {}
    for raw in reader:
        if not raw:
            continue
        try:
            if len(raw) < width:
                raw.extend([""] * (width - len(raw)))
            sample_id, code, entry_day, day, buy, qty, sealed, prev, opened, at, price, vwap = map(
                str.strip, read_fields(raw)
            )
            session_date = parse_date(day)
            if (start_date and session_date < start_date) or (
                end_date and session_date > end_date
            ):
                continue
            fields = (code, entry_day, day, buy, qty, sealed, prev, opened)
            group = groups.get(sample_id)
            if group is None or group.fields != fields:
                if not sample_id or not STOCK_CODE.fullmatch(code):
                    raise ValueError("缺少样本编号，或股票代码不属于沪深主板")
                entry_date = parse_date(entry_day)
                if entry_date >= session_date or session_date.weekday() >= 5:
                    raise ValueError("离场数据须属于买入之后的交易日")
                if sealed not in {"0", "1"}:
                    raise ValueError("was_sealed 须为 0 或 1")
                shares = int(qty)
                if not 0 < shares <= 10_000_000:
                    raise ValueError("股数超出有效范围")
                minute = parse_minute(at)
                entry = Entry(
                    code, entry_date, session_date, parse_price(buy), shares, sealed == "1",
                    parse_price(prev), parse_price(opened),
                )
                if group is None:
                    group = groups[sample_id] = SampleRows(fields, entry)
                elif group.entry != entry:
                    raise ValueError("同一样本的交易字段不一致")
            else:
                minute = parse_minute(at)
            if 0 <= minute <= horizon_minutes:
                if minute in group.points:
                    raise ValueError("同一样本的分钟重复")
                group.points[minute] = (parse_price(price), parse_price(vwap))
        except (ValueError, InvalidOperation) as exc:
            raise ValueError(f"CSV 第 {reader.line_num} 行：{exc}") from exc

    samples = [
        _compile_sample(group.entry, [group.points[i] for i in range(horizon_minutes + 1)])
        for group in groups.values()
        if len(group.points) == horizon_minutes + 1
    ]
    samples.sort(key=lambda sample: sample.session_date)
    return tuple(samples), len(groups) - len(samples)


def _compile_sample(entry: Entry, points: Sequence[tuple[Decimal, Decimal]]) -> Sample:
    cap = calc_limit_up_price(entry.prev_close)
    prices = []
    below_vwap = strong = 0
    masks_by_pct: dict[float, int] = {}
    for minute, (price, vwap) in enumerate(points):
        prices.append(price)
        bit = 1 << minute
        if price < vwap:
            below_vwap |= bit
            if price < cap:
                strong |= bit
        pct = float((price - entry.prev_close) / entry.prev_close * 100)
        masks_by_pct[pct] = masks_by_pct.get(pct, 0) | bit
    # Each prefix mask contains minutes strictly below the next observed return.
    pct_levels = tuple(sorted(masks_by_pct))
    pct_masks = tuple(accumulate((masks_by_pct[pct] for pct in pct_levels), or_, initial=0))
    return Sample(
        entry, float((entry.open_price - entry.prev_close) / entry.prev_close * 100),
        entry.buy_price * entry.shares, tuple(prices), tuple(vwap for _, vwap in points), below_vwap, _first_minute(strong),
        pct_masks[bisect_left(pct_levels, 0)], pct_levels, pct_masks,
    )


def _exit_outcome(sample: Sample, parameters: ExitTrackingParameters) -> tuple[int, bool]:
    # These minute masks implement the comparisons in position_tracking.decide_exit.
    if not sample.entry.was_sealed or sample.open_pct <= parameters.weak_open_pct:
        minute = _first_minute(sample.below_vwap_mask & (-1 << parameters.weak_wait_minutes))
    elif sample.open_pct >= parameters.strong_open_pct:
        minute = sample.strong_minute
    else:
        after_wait = sample.below_target_mask(parameters.flat_target_pct) & (-1 << parameters.flat_wait_minutes)
        minute = _first_minute(sample.negative_mask | after_wait)
    return sample.net_cents_at(minute), minute >= 0


def _fixed_exit_outcome(sample: Sample) -> tuple[int, bool]:
    for minute, price in enumerate(sample.prices):
        if fixed_exit_signal(sample.entry.buy_price, price) != "HOLD":
            return sample.net_cents_at(minute), True
    return sample.net_cents_at(-1), False


def _measure(
    samples: Sequence[Sample], parameters: ExitTrackingParameters, exit_policy: ExitPolicy = "tracking",
) -> dict[str, Any]:
    if exit_policy == "fixed_bracket":
        outcomes = [_fixed_exit_outcome(sample) for sample in samples]
    else:
        outcomes = [_exit_outcome(sample, parameters) for sample in samples]
    pnl = Decimal(sum(net for net, _ in outcomes)) / 100
    triggered = sum(signal for _, signal in outcomes)
    metrics = {
        "parameters": parameters.model_dump(),
        "net_pnl": float(pnl),
        "return_pct": round(float(pnl / sum(sample.entry_cost for sample in samples) * 100), 4),
        "win_rate": round(sum(net > 0 for net, _ in outcomes) / len(outcomes) * 100, 2),
        "triggered": triggered,
        "valued_at_end": len(outcomes) - triggered,
    }
    if exit_policy == "fixed_bracket":
        metrics["fixed_exit"] = fixed_exit_parameters()
    return metrics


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


def _first_minute(mask: int) -> int:
    # With no trigger, minute -1 values the position at the end of the window.
    return (mask & -mask).bit_length() - 1


def _find_best_parameters(
    samples: Sequence[Sample], grid: list[ExitTrackingParameters], milestones: list[dict[str, Any]] | None = None,
) -> ExitTrackingParameters:
    weak_opens = sorted({p.weak_open_pct for p in grid})
    strong_opens = sorted({p.strong_open_pct for p in grid})
    weak_wait_masks = {p.weak_wait_minutes: -1 << p.weak_wait_minutes for p in grid}
    flat_wait_masks = {p.flat_wait_minutes: -1 << p.flat_wait_minutes for p in grid}
    flat_targets = sorted({p.flat_target_pct for p in grid})
    groups: dict[tuple[int, int], list[Sample]] = defaultdict(list)
    for sample in samples:
        if sample.entry.was_sealed:
            weak_start = bisect_left(weak_opens, sample.open_pct)
            strong_end = bisect_right(strong_opens, sample.open_pct)
        else:
            weak_start, strong_end = 0, 0
        groups[weak_start, strong_end].append(sample)

    totals = []
    for (weak_start, strong_end), group in groups.items():
        # All samples in a group enter the same branch for any given pair of open thresholds.
        weak_pnl: dict[int, int] = defaultdict(int)
        flat_pnl: dict[tuple[int, float], int] = defaultdict(int)
        strong_pnl = 0
        for sample in group:
            if weak_start < len(weak_opens):
                for wait, wait_mask in weak_wait_masks.items():
                    minute = _first_minute(sample.below_vwap_mask & wait_mask)
                    weak_pnl[wait] += sample.net_cents_at(minute)
            if weak_start == 0:
                continue
            if strong_end:
                strong_pnl += sample.net_cents_at(sample.strong_minute)
            if strong_end < len(strong_opens):
                # Any negative minute triggers regardless of wait. Earlier target checks may also trigger.
                for target in flat_targets:
                    below_target = sample.below_target_mask(target)
                    for wait, wait_mask in flat_wait_masks.items():
                        minute = _first_minute(sample.negative_mask | (below_target & wait_mask))
                        flat_pnl[wait, target] += sample.net_cents_at(minute)
        totals.append((
            frozenset(weak_opens[weak_start:]), frozenset(strong_opens[:strong_end]),
            weak_pnl, strong_pnl, flat_pnl,
        ))

    def score(parameters: ExitTrackingParameters) -> int:
        net = 0
        for weak_thresholds, strong_thresholds, weak_pnl, strong_pnl, flat_pnl in totals:
            if parameters.weak_open_pct in weak_thresholds:
                net += weak_pnl[parameters.weak_wait_minutes]
            elif parameters.strong_open_pct in strong_thresholds:
                net += strong_pnl
            else:
                net += flat_pnl[parameters.flat_wait_minutes, parameters.flat_target_pct]
        return net

    if milestones is None:
        return max(grid, key=score)
    best = grid[0]
    high_score = None
    for trial, parameters in enumerate(grid, 1):
        net_cents = score(parameters)
        if high_score is None or net_cents > high_score:
            milestones.append({
                "trial": trial,
                "net_pnl": net_cents / 100,
                "parameters": parameters.model_dump(),
            })
            best, high_score = parameters, net_cents
    return best


def _window(samples: Sequence[Sample]) -> dict[str, Any]:
    return {
        "start_date": samples[0].session_date.isoformat(),
        "end_date": samples[-1].session_date.isoformat(),
        "sessions": len({sample.session_date for sample in samples}),
        "samples": len(samples),
    }


def run_exit_backtest(request: ExitBacktestRequest, baseline: ExitTrackingParameters) -> dict[str, Any]:
    replay, replay_id = _load_replay(request)
    return _run_replay(request, baseline, replay, replay_id)


def run_market_backtest(
    request: ExitBacktestRequest,
    baseline: ExitTrackingParameters,
    histories: Sequence[tuple[Entry, Sequence[tuple[Decimal, Decimal]]]],
    coverage: PositionBacktestCoverage | LimitUpBacktestCoverage,
) -> dict[str, Any]:
    samples = tuple(_compile_sample(entry, points) for entry, points in sorted(
        histories, key=lambda history: history[0].session_date,
    ))
    replay_id = secrets.token_hex(32)
    replay = BacktestReplay(samples, len(coverage.excluded), monotonic() + REPLAY_TTL_SECONDS, coverage)
    if samples:
        _store_replay(request, replay_id, replay)
    return _run_replay(request, baseline, replay, replay_id)


def _run_replay(
    request: ExitBacktestRequest, baseline: ExitTrackingParameters, replay: BacktestReplay, replay_id: str,
) -> dict[str, Any]:
    if request.exit_policy == "fixed_bracket" and not isinstance(replay.coverage, LimitUpBacktestCoverage):
        raise ValueError("固定止盈止损仅适用于涨停池回测")
    samples = replay.samples
    training: tuple[Sample, ...] = ()
    comparison = samples
    best = None
    want_timeline = request.include_timeline and isinstance(replay.coverage, LimitUpBacktestCoverage)
    milestones = [] if want_timeline and request.optimize else None

    def prepare_timeline() -> str | None:
        if not want_timeline:
            return None
        assert replay.coverage is not None
        return store_timeline_run(TimelineRun(
            samples, training, comparison,
            tuple(row for row in replay.coverage.excluded if row.reason == "unfilled_entry"),
            baseline, request.experiment, best, (request.limit_up or LimitUpSelection()).shares,
            experiment_exit_policy=request.exit_policy,
        ))

    if not samples:
        if replay.coverage is not None:
            label = "涨停板" if isinstance(replay.coverage, LimitUpBacktestCoverage) else "持仓"
            raise InsufficientMarketSamples(
                f"所选范围内没有可回测的完整{label}样本", replay.coverage, None, prepare_timeline(),
            )
        raise ValueError("没有覆盖完整观察窗口的样本，请提供 09:30 起每分钟的数据")
    omitted_sessions = 0
    trials = 0
    optimized = None
    if request.optimize:
        sessions = sorted({sample.session_date for sample in samples})
        half = len(sessions) // 2
        if not half:
            message = "寻优至少需要两个不同交易日的完整样本，分别用于训练和验证"
            if replay.coverage is not None:
                raise InsufficientMarketSamples(message, replay.coverage, replay_id, prepare_timeline())
            raise ValueError(message)
        training = tuple(sample for sample in samples if sample.session_date <= sessions[half - 1])
        comparison = tuple(sample for sample in samples if sample.session_date >= sessions[-half])
        omitted_sessions = len(sessions) % 2
        grid = list(_parameter_grid(request.experiment))
        trials = len(grid)
        best = _find_best_parameters(training, grid, milestones)
        optimized = _measure(comparison, best)

    result = {
        "replay_id": replay_id,
        "observation_minutes": request.horizon_minutes,
        "excluded_samples": replay.excluded,
        "omitted_sessions": omitted_sessions,
        "comparison": _window(comparison),
        "training": _window(training) if training else None,
        "trials": trials,
        "baseline": _measure(comparison, baseline),
        "experiment": _measure(comparison, request.experiment, request.exit_policy),
        "optimized": optimized,
    }
    if isinstance(replay.coverage, LimitUpBacktestCoverage):
        # Conditioning entry on the eventual close would exclude failed attempts. Show this bias
        # explicitly for the same comparison interval and with both exit methods.
        groups = []
        for sealed in (True, False):
            group = [sample for sample in comparison if sample.entry.was_sealed == sealed]
            if group:
                groups.append({
                    "sealed": sealed, "samples": len(group),
                    "baseline": _measure(group, baseline),
                    "experiment": _measure(group, request.experiment, request.exit_policy),
                })
        result["by_close"] = groups
    if replay.coverage is not None:
        result["coverage"] = replay.coverage
    if want_timeline:
        result["timeline_id"] = prepare_timeline()
    if milestones is not None:
        result["optimization_progress"] = milestones
    return result
