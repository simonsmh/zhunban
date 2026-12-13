"""Long-only, cash-constrained ETF replay. No data fetching and no future price in a signal."""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import json
import math
from pathlib import Path
from statistics import stdev

from app.services.fund_events import EVENTS, SUSPENSIONS, split_units, verified_splits
from app.services.research_data import DEVELOPMENT, START, UNIVERSE, VALIDATION, data_digest

BENCHMARK = "510300.SH"
BONDS = "511010.SH"
GOLD = "518880.SH"
SYMBOLS = tuple(UNIVERSE)
CAPITAL = 200_000.0
LOT = 100
STRATEGIES = {
    "momentum": "双 ETF 动量",
    "balanced": "股债金均衡",
    "trend": "分散趋势",
    "defensive": "均衡加趋势过滤",
    "hive": "Hive 趋势防守",
    "benchmark": "沪深300持有",
}
PERIODS = {
    "validation": (VALIDATION, None),
    "full": (START, None),
    "development": (DEVELOPMENT, VALIDATION),
    "early": (START, DEVELOPMENT),
    "since2017": (DEVELOPMENT, None),
}


@dataclass(frozen=True)
class Costs:
    commission_bp: float = 2.5
    slippage_bp: float = 2.5
    minimum: float = 5


class Panel:
    def __init__(self, dataset: dict) -> None:
        self.assets = dataset["assets"]
        if data_digest(self.assets) != dataset["hash"]:
            raise ValueError("研究原始数据校验不通过，请重新采集")
        if set(self.assets) != set(SYMBOLS):
            raise ValueError("研究基金清单与登记范围不同")
        self.days = sorted(self.assets[BENCHMARK]["bars"])
        self.total_return: dict[str, list[float]] = {}
        self.missing = []
        if self.days[-1] != dataset["end"] or bisect_left(self.days, START) < 253:
            raise ValueError("样本缺少预热期或最近收盘")
        sessions = set(self.days)
        for symbol in SYMBOLS:
            item = self.assets[symbol]
            bars = item["bars"]
            if item["splits"] != verified_splits(symbol, item["splits"], self.days[0], self.days[-1]):
                raise ValueError(f"{symbol} 缺少公告精确比例")
            if any(code == symbol and d in bars for code, d in SUSPENSIONS):
                raise ValueError(f"{symbol} 停牌期间发现未核实的行情")
            if set(bars) - sessions or set(item["dividends"]) - sessions or set(item["splits"]) - sessions:
                raise ValueError(f"{symbol} 交易日或公司行动日不一致")
            values = [1.0]
            last = bars[self.days[0]][1]
            for i, day in enumerate(self.days[1:], 1):
                if day not in bars:
                    # A suspension with a dated notice can carry the last close for valuation.
                    # An unexpected gap must never be treated as a zero-return day.
                    notice = SUSPENSIONS.get((symbol, day))
                    if not notice or day in item["dividends"] or self.days[i-1] in item["splits"] or day == self.days[-1]:
                        raise ValueError(f"{symbol} {day} 缺失行情，需核实停牌或数据源")
                    self.missing.append({"day": day, "symbol": symbol, "url": notice["url"]})
                    values.append(values[-1])
                    continue
                opening, close = bars[day]
                multiplier = item["splits"].get(self.days[i-1], 1)
                dividend = item["dividends"].get(day, (0, None))[0]
                daily = (close * multiplier + dividend) / last
                if not 0.75 < daily < 1.25 or not 0.75 < opening * multiplier / last < 1.25:
                    raise ValueError(f"{symbol} {day} 价格跳变异常，需核对拆分")
                values.append(values[-1] * daily)
                last = close
            self.total_return[symbol] = values

    @staticmethod
    def falling_trend(values: list[float], i: int) -> bool:
        """Hive's ER(10) and MA(60), applied to daily total returns as a long-only risk filter."""
        path = sum(abs(values[j] - values[j - 1]) for j in range(i - 9, i + 1))
        move = values[i] - values[i - 10]
        efficiency = abs(move) / path if path else 0
        return move < 0 and efficiency >= 0.3 and values[i] < sum(values[i - 59:i + 1]) / 60

    def weights(self, rule: str, i: int, lookback: int) -> dict[str, float]:
        """At index i (previous close) the newest observations read have index i."""
        if rule == "benchmark":
            return {BENCHMARK: 1.0}
        if rule in {"balanced", "defensive", "hive", "no_gold"}:
            if rule == "no_gold":
                return {BENCHMARK: 0.4, BONDS: 0.6}
            targets = {BENCHMARK: 0.40, GOLD: 0.30, BONDS: 0.30}
            if rule in {"defensive", "hive"}:
                for s in (BENCHMARK, GOLD):
                    values = self.total_return[s]
                    defensive = (self.falling_trend(values, i) if rule == "hive" else
                                 values[i] < sum(values[i - 199:i + 1]) / 200)
                    if defensive:
                        targets[BONDS] += targets[s] / 2
                        targets[s] /= 2
            return targets
        if rule == "trend":
            return {s: 1 / len(SYMBOLS) for s, v in self.total_return.items()
                    if self.days[i] in self.assets[s]["bars"] and v[i] > sum(v[i-199:i+1]) / 200}
        if rule != "momentum" or i < lookback:
            raise ValueError("未支持的策略或预热期不足")
        ranks = []
        for s, values in self.total_return.items():
            if self.days[i] in self.assets[s]["bars"] and self.days[i - lookback] in self.assets[s]["bars"]:
                ranks.append((values[i] / values[i - lookback] - 1, s))
        return {s: 0.5 for score, s in sorted(ranks, reverse=True)[:2] if score > 0}


def _metrics(curve: list[tuple[str, float]]) -> dict:
    first, last = curve[0], curve[-1]
    elapsed = (date.fromisoformat(last[0]) - date.fromisoformat(first[0])).days
    factor = last[1] / first[1]
    peak = first[1]
    high_day = peak_day = trough_day = first[0]
    recovered = None
    drawdown = 0.0
    daily = []
    years: dict[str, float] = {}
    for (_, prior), (day, nav) in zip(curve, curve[1:]):
        if nav >= peak:
            if drawdown < 0 and recovered is None:
                recovered = day
            peak, high_day = nav, day
        drop = nav / peak - 1
        if drop < drawdown:
            drawdown, peak_day, trough_day, recovered = drop, high_day, day, None
        daily.append(nav / prior - 1)
        year = day[:4]
        years[year] = years.get(year, 1.0) * nav / prior
    sigma = stdev(daily) if len(daily) > 1 else 0
    return {
        "annual_pct": round(100 * (factor ** (365.2425 / elapsed) - 1), 4) if elapsed >= 365 else None,
        "return_pct": round(100 * (factor - 1), 4), "drawdown_pct": round(drawdown * 100, 4),
        "drawdown_peak": peak_day, "drawdown_bottom": trough_day, "recovered": recovered,
        "current_drawdown_pct": round(100 * (last[1] / peak - 1), 4),
        "high_day": high_day,
        "underwater_days": (date.fromisoformat(last[0]) - date.fromisoformat(high_day)).days,
        "volatility_pct": round(sigma * math.sqrt(252) * 100, 4),
        "sharpe": round((sum(daily) / len(daily)) * math.sqrt(252) / sigma, 3) if sigma else None,
        "yearly": {k: round(100 * (v - 1), 4) for k, v in years.items()}, "ending_value": round(last[1], 2),
    }


def replay(panel: Panel, rule: str, period: str, *, lookback: int = 126, costs: Costs = Costs(),
           first_session: str | None = None) -> dict:
    """Form targets at month-end, execute sells then buys on the next session's open."""
    start, stop = PERIODS[period]
    days, assets = panel.days, panel.assets
    begin = bisect_left(days, first_session or start)
    end = bisect_left(days, stop) if stop else len(days)
    if begin < 253 or end - begin < 1:
        raise ValueError("没有足够的交易日")
    cash = CAPITAL
    holdings = dict.fromkeys(SYMBOLS, 0)
    last_close = {s: assets[s]["bars"][days[begin - 1]][1] for s in SYMBOLS}
    curve = [(days[begin - 1], CAPITAL)]
    pending: list[tuple[str, float]] = []
    execution_log = []
    charges, slippage, income, traded = 0.0, 0.0, 0.0, 0.0

    for i in range(begin, end):
        day, prior = days[i], days[i - 1]
        for s in SYMBOLS:
            # The split is registered AFTER the close of its record date.
            if prior in assets[s]["splits"]:
                split = assets[s]["splits"][prior]
                holdings[s] = split_units(holdings[s], s, prior, split)
                last_close[s] /= split
            if day in assets[s]["dividends"] and holdings[s]:
                per_unit, paid_at = assets[s]["dividends"][day]
                dividend = round(holdings[s] * per_unit, 2)
                income += dividend
                pending.append((paid_at, dividend))
        cash += sum(value for pay, value in pending if pay <= day)
        pending = [(pay, value) for pay, value in pending if pay > day]
        receivable = sum(value for _, value in pending)

        if i == begin or day[:7] != prior[:7]:
            weights = panel.weights(rule, i - 1, lookback)
            # The previous close fixes the initial target. No use of today's high/low/close.
            targets = {s: math.floor(curve[-1][1] * weights.get(s, 0) / last_close[s] / LOT) * LOT
                       for s in SYMBOLS}
            if rule == "benchmark":
                # Buy and hold, reinvesting available dividends in whole lots each month. Never churn or sell.
                targets[BENCHMARK] = holdings[BENCHMARK] + math.floor(cash / last_close[BENCHMARK] / LOT) * LOT
            trades = []
            for buying in (False, True):
                for s in SYMBOLS:
                    difference = targets[s] - holdings[s]
                    if (difference > 0) != buying or difference == 0:
                        continue
                    if day not in assets[s]["bars"] or prior not in assets[s]["bars"]:
                        continue
                    opening = assets[s]["bars"][day][0]
                    fill = opening * (1 + (1 if buying else -1) * costs.slippage_bp / 10000)
                    units = abs(difference)
                    if buying:
                        # Corporate actions may leave odd lots. Buy only round lots, even after a split.
                        units = min(units // LOT, math.floor(cash / fill / LOT)) * LOT
                        while units > 0 and units * fill + max(costs.minimum, units * fill * costs.commission_bp / 10000) > cash:
                            units -= LOT
                    if units <= 0:
                        continue
                    amount = units * fill
                    fee = max(costs.minimum, amount * costs.commission_bp / 10000)
                    cash += (-amount if buying else amount) - fee
                    charges += fee
                    slippage += units * abs(fill - opening)
                    traded += amount
                    holdings[s] += units if buying else -units
                    trades.append({"symbol": s, "units": int(units if buying else -units),
                                   "open": opening, "fill": round(fill, 6), "commission": round(fee, 2)})
            if trades:
                execution_log.append({"signal": prior, "date": day, "targets": weights, "trades": trades,
                                      "cash": round(cash, 2)})
        if cash < -1e-5 or min(holdings.values()) < 0:
            raise ValueError("回测出现透支或卖空")
        for s in SYMBOLS:
            if day in assets[s]["bars"]:
                last_close[s] = assets[s]["bars"][day][1]
        nav = cash + receivable + sum(last_close[s] * holdings[s] for s in SYMBOLS)
        curve.append((day, nav))

    return {
        "id": rule, "label": STRATEGIES.get(rule, "移除黄金"), **_metrics(curve),
        "start": days[begin], "end": days[end - 1], "sessions": end - begin,
        "commission": round(charges, 2), "slippage": round(slippage, 2), "dividends": round(income, 2),
        "traded_amount": round(traded, 2), "trades": sum(len(r["trades"]) for r in execution_log),
        "curve": [[d, round(v / CAPITAL, 7)] for d, v in curve], "executions": execution_log,
        "positions": {s: int(n) for s, n in holdings.items() if n > 0}, "cash": round(cash, 2),
        "receivable": round(receivable, 2),
    }


def _frozen_comparison(dataset: dict) -> dict | None:
    """Keep the supplemental study dated. A revised history invalidates the comparison."""
    file = Path(__file__).parents[1] / "data/diversification.json"
    if not file.is_file():
        return None
    contents = file.read_bytes()
    if sha256(contents).hexdigest() != "765acb4a9bb3e87f3b24db4d88d67ce9533eacc5837f145d5124af223c5bc03a":
        return None
    report = json.loads(contents)
    if dataset["end"] < report["through"] or data_digest(dataset["assets"], report["through"]) != report["base_hash"]:
        return None
    for name, digest in {
        "replication": "848462de66246fed29ef8ba6bf9475aa17fdb37d7dbeae03b5cd2b61060ec3e0",
        "execution": "280204c7980563cf693651d1ea70ef2a89c3a114885a0729e088eb47be21d541",
        "capital": "355100be6c5d4f39690d7356232decd296de5c1bdd9934ebebfaf64564ad2c13",
    }.items():
        sibling = file.with_name(name + ".json")
        if not sibling.is_file():
            continue
        raw = sibling.read_bytes()
        if sha256(raw).hexdigest() != digest:
            continue
        check = json.loads(raw)
        if check["through"] == report["through"] and check["base_hash"] == report["base_hash"]:
            report[name] = check
    return report


def research_report(dataset: dict, *, completed: dict | None = None) -> dict:
    from app.engine.allocation import study
    from app.engine.attribution import attribution
    from app.engine.entries import entry_windows

    panel = Panel(dataset)
    periods = {}
    for period, (_, stop) in PERIODS.items():
        if completed and stop and stop <= completed["as_of"] and period in completed.get("periods", {}):
            periods[period] = completed["periods"][period]
            continue
        runs = {key: replay(panel, key, period) for key in STRATEGIES}
        momentum = {}
        for rule, run in runs.items():
            costly = replay(panel, rule, period, costs=Costs(5, 10))
            if rule == "momentum":
                momentum = {Costs(): run, Costs(5, 10): costly}
            run["stress_annual_pct"] = costly["annual_pct"]
            run["attribution"] = attribution(panel, run)
            # Overlapping one-year windows measured at month ends using the same funded portfolio.
            dates = [r[0] for r in run["curve"]]
            base = runs["benchmark"]["curve"]
            windows = []
            for j, (day, value) in enumerate(run["curve"]):
                if j + 1 < len(dates) and dates[j + 1][:7] == day[:7]:
                    continue
                year_ago = str(int(day[:4]) - 1) + day[4:]
                if year_ago < dates[0]:
                    continue
                k = bisect_left(dates, year_ago)
                if dates[k] != year_ago:
                    k -= 1
                excess = value / run["curve"][k][1] - base[j][1] / base[k][1]
                windows.append(excess)
            run["rolling_wins"] = sum(x > 0 for x in windows)
            run["rolling_count"] = len(windows)
            run["rolling_worst_pct"] = round(min(windows) * 100, 2) if windows else None
        stress = []
        for horizon, costs in [(63, Costs()), (126, Costs()), (189, Costs()), (126, Costs(5, 10))]:
            result = momentum.get(costs) if horizon == 126 else None
            if result is None:
                result = replay(panel, "momentum", period, lookback=horizon, costs=costs)
            stress.append({"lookback": horizon, "cost_bp": costs.commission_bp + costs.slippage_bp,
                           "annual_pct": result["annual_pct"], "drawdown_pct": result["drawdown_pct"]})
        no_gold = replay(panel, "no_gold", period)
        periods[period] = {"runs": runs, "stress": stress, "no_gold_annual_pct": no_gold["annual_pct"],
                           "no_gold_drawdown_pct": no_gold["drawdown_pct"]}
    return {
        "hash": dataset["hash"], "checked": dataset["checked"], "checked_open": dataset.get("checked_open", []),
        "as_of": dataset["end"],
        "fetched_at": dataset["fetched_at"], "capital": CAPITAL, "universe": UNIVERSE, "periods": periods,
        "missing": panel.missing, "entries": entry_windows(panel, (completed or {}).get("entries")),
        "allocation": study(panel, ((completed or {}).get("allocation") or {}).get("choices")),
        "diversification": _frozen_comparison(dataset),
        "actions": {k: EVENTS[k] for k in ("splits", "suspensions")},
        "dividend_count": sum(len(row["dividends"]) for row in panel.assets.values()),
        "split_count": sum(len(row["splits"]) for row in panel.assets.values()),
    }
