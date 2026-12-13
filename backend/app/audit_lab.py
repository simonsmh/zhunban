"""Offline decimal audit of the interactive ETF lab on the two frozen market archives."""

from __future__ import annotations

import argparse
from copy import copy
from dataclasses import asdict, dataclass, replace
from datetime import date
from decimal import Decimal as D
from hashlib import sha256
from itertools import product
import json
from math import isfinite, sqrt
from pathlib import Path
from statistics import mean, stdev

from app.archive_io import load_archive, write_exclusive
from app.engine.annual import Costs
from app.engine.fixed import ALTERNATIVE, BASE, ETF, HALT, SPLIT_DAY, simulate
from app.engine.risk_model import CUT, PRICE_HASH, PRIOR, RESEARCH_HASH, build_risk_model

SYMBOLS = ("510300.SH", "513500.SH", "518880.SH", "511010.SH")
WEIGHTS = {"base": (40, 0, 30, 30), "cross": (20, 20, 30, 30)}
HORIZONS = ("2014-09", "2017-04", "2023-01")
CAPITAL_HASH = "355100be6c5d4f39690d7356232decd296de5c1bdd9934ebebfaf64564ad2c13"
CENT = D("0.01")


def require(ok: bool, problem: str) -> None:
    if not ok:
        raise ValueError(problem)


@dataclass(frozen=True)
class Scenario:
    """Names match the JSON sent to the independent browser replay."""

    mix: str
    start: str
    end: str = CUT[:7]
    capital: int = 200_000
    frequency: str = "monthly"
    commissionBp: float = 2.5
    slippageBp: float = 2.5
    minimum: float = 5
    model: str = "off"
    budgetPct: float = 10
    funding: str = "open"

    def __post_init__(self):
        require(self.mix in WEIGHTS and self.frequency in ("monthly", "quarterly")
                and self.model in ("off", "ai", "naive") and self.funding in ("open", "prefunded"),
                "未知组合、调仓、模型或资金规则")
        require(type(self.capital) is int and 10_000 <= self.capital <= 1_000_000, "本金应为 1 万至 100 万元整数")
        for n, lo, hi in ((self.commissionBp, 0, 50), (self.slippageBp, 0, 50),
                          (self.minimum, 0, 20), (self.budgetPct, 6, 16)):
            require(type(n) in (int, float) and isfinite(n) and lo <= n <= hi, "费用或风险预算超出范围")


class Market:
    def __init__(self, research: dict, prices: dict):
        # The model builder authenticates the decoded assets, prices and common calendar.
        forecast = build_risk_model(research, prices)
        self.digest = sha256(json.dumps(forecast, allow_nan=False, separators=(",", ":")).encode()).hexdigest()
        raw = research["datasets"]["research.raw.v2"]["assets"]
        self.days = sorted(d for d in raw[SYMBOLS[0]]["bars"] if d >= PRIOR)
        self.bars = [{d: tuple(D(str(x)) for x in row) for d, row in prices["symbols"][s]["east"].items()}
                     for s in SYMBOLS]
        self.dividends: dict[str, list[tuple[int, D, str]]] = {}
        for i, symbol in enumerate(SYMBOLS):
            if symbol != ETF:
                for ex, (value, due) in raw[symbol]["dividends"].items():
                    if ex > PRIOR:
                        self.dividends.setdefault(ex, []).append((i, D(str(value)), due))
        self.reference = {s: {"bars": {d: r[:2] for d, r in prices["symbols"][s]["east"].items()},
                              "dividends": raw[s]["dividends"] if s != ETF else {}} for s in SYMBOLS}
        self.months = {d[:7]: i for i, d in enumerate(self.days) if i and self.days[i - 1][:7] != d[:7]}
        self.signals = {}
        for mix, model in forecast["models"].items():
            rows = model["records"]
            require([row["date"] for row in rows] == [self.days[i] for i in self.months.values()],
                    "模型月份与开盘日不一致")
            self.signals[mix] = {}
            for row in rows:
                day, prior = row["date"], row["signal"]
                require(prior == self.days[self.months[day[:7]] - 1] < day, "信号日未紧邻调仓日")
                ai, naive = row["forecast_pct"], row["naive_pct"]
                if ai is not None:
                    require(naive is not None and row["train_end"] == prior and 24 <= row["train_count"] <= 60
                            and all(isfinite(v) and v >= 0 for v in (ai, naive)), "训练标签或预测无效")
                # Never pass the target month's realized volatility or its error to the account.
                self.signals[mix][day] = {"ai": ai, "naive": naive} if ai is not None else {}

    def dates(self, p: Scenario) -> list[str]:
        require(p.start in self.months and p.end in self.months and p.start <= p.end, "区间超出归档或起止颠倒")
        return [d for d in self.days[self.months[p.start] - 1:] if d[:7] <= p.end]


def metrics(values: list[tuple[str, D]]) -> dict:
    first, capital = values[0]
    last, ending = values[-1]
    peak, high = capital, first
    loss, depth, underwater = D(0), D(0), 0
    top = bottom = first
    recovered = None
    years, daily, episodes = {}, [], []

    def finish(day: str, closed: bool):
        episodes.append({"peak": high, "end": day, "recovered": closed, "depth_pct": round(float(depth * 100), 4),
                         "days": (date.fromisoformat(day) - date.fromisoformat(high)).days})

    for (_, prev), (day, value) in zip(values, values[1:]):
        daily.append(float(value / prev - 1))
        years.setdefault(day[:4], [prev, value])[1] = value
        if value >= peak:
            if depth < 0:
                finish(day, True)
            if loss < 0 and recovered is None:
                recovered = day
            peak, high, depth = value, day, D(0)
        else:
            underwater += 1
            depth = min(depth, value / peak - 1)
            if depth < loss:
                loss, top, bottom, recovered = depth, high, day, None
    if depth < 0:
        finish(last, False)
    span = (date.fromisoformat(last) - date.fromisoformat(first)).days
    factor = ending / capital
    sigma = stdev(daily) if len(daily) > 1 else 0
    return {
        "start": values[1][0], "end": last, "sessions": len(daily), "ending_value": float(ending),
        "annual_pct": float(100 * (factor ** (D("365.2425") / span) - 1)) if span >= 365 else None,
        "return_pct": float(100 * (factor - 1)), "drawdown_pct": float(100 * loss),
        "drawdown_peak": top, "drawdown_bottom": bottom, "recovered": recovered,
        "high_day": high, "current_drawdown_pct": float(100 * (ending / peak - 1)),
        "underwater_days": (date.fromisoformat(last) - date.fromisoformat(high)).days,
        "underwater_pct": 100 * underwater / len(daily),
        "longest": max(episodes, key=lambda e: e["days"], default=None),
        "volatility_pct": sigma * sqrt(252) * 100, "sharpe": mean(daily) / sigma * sqrt(252) if sigma else None,
        "yearly": {y: float(100 * (end / start - 1)) for y, (start, end) in years.items()},
    }


def replay(market: Market, p: Scenario) -> dict:
    """Settle signed lots and cash in decimal yuan. No registered trading functions are used here."""
    days = market.dates(p)
    closes = [quotes[days[0]][1] for quotes in market.bars]
    cash = equity = D(p.capital)
    units = [0] * 4
    pending = {}
    values = [(days[0], equity)]
    daily = [[days[0], 1, p.capital, 0, *units]]
    trades, decisions, ratios = [], [], []
    income = commission = slippage = turnover = cash_weight = bond_weight = D(0)
    floor_trades = no_bonds = shortfalls = halted = 0
    rate, slip, minimum = D(str(p.commissionBp)) / 10_000, D(str(p.slippageBp)) / 10_000, D(str(p.minimum))

    for prior, day in zip(days, days[1:]):
        pre_cash = cash
        if day == SPLIT_DAY:
            units[1] *= 2
            closes[1] /= 2
        for index, per_share, due in market.dividends.get(day, ()):
            payout = (per_share * units[index]).quantize(CENT)
            pending[due] = pending.get(due, D(0)) + payout
            income += payout
        for due in list(pending):
            if due <= day:
                cash += pending.pop(due)
        if day == days[1] or (prior[:7] != day[:7] and
                              (p.frequency == "monthly" or day[5:7] in ("01", "04", "07", "10"))):
            estimate = market.signals[p.mix][day].get(p.model)
            scale = min(D(1), D(str(p.budgetPct)) / D(str(estimate))) if estimate else D(1)
            # Each weight is expressed as a percentage and one lot contains 100 units.
            targets = [int(equity * w * scale / (100 * price * 100)) * 100
                       for w, price in zip(WEIGHTS[p.mix], closes, strict=True)]
            changes = [target - n for target, n in zip(targets, units, strict=True)]
            blocked, missing = [], []
            spent = D(0)
            # Stable sort preserves the four-fund priority on both sides.
            for i in sorted(range(4), key=lambda j: changes[j] > 0):
                n = changes[i]
                if not n:
                    continue
                if i == 1 and day in (HALT, SPLIT_DAY):
                    blocked.append([ETF, n])
                    halted += 1
                    continue
                opening, _, amount = market.bars[i][day]
                fill = opening * (1 + slip if n > 0 else 1 - slip)
                if n > 0:
                    available = cash if p.funding == "open" else pre_cash - spent
                    # Both fee constraints must hold, including when the order shrinks to a single lot.
                    budget = max(D(0), min(available - minimum, available / (1 + rate)))
                    n = min(n, int(budget / (fill * 100)) * 100)
                    if n < changes[i]:
                        missing.append([SYMBOLS[i], changes[i] - n])
                        shortfalls += 1
                    if not n:
                        continue
                gross = abs(n) * fill
                fee = max(minimum, gross * rate)
                floor_trades += gross * rate < minimum
                if n > 0:
                    spent += gross + fee
                cash -= n * fill + fee
                units[i] += n
                require(cash >= 0 and units[i] >= 0 and n % 100 == 0, f"{day} 非整手、透支或卖空")
                commission += fee
                slippage += abs(n) * opening * slip
                turnover += gross
                trades.append([day, SYMBOLS[i], n, float(opening), float(fill), float(fee)])
                ratios.append((float(abs(n) * opening * 100 / amount), day, SYMBOLS[i]))
            require(p.funding != "prefunded" or spent <= pre_cash, f"{day} 买入占用了当日到账资金")
            decisions.append({"date": day, "signal": prior, "estimate_pct": estimate, "multiplier": float(scale),
                              "targets": targets, "pre_cash": float(pre_cash), "cash": float(cash),
                              "spent": float(spent), "blocked": blocked, "shortfalls": missing})
        for i, bars in enumerate(market.bars):
            if i != 1 or day != SPLIT_DAY:
                closes[i] = bars[day][1]
        receivable = sum(pending.values(), D(0))
        equity = cash + receivable + sum(n * price for n, price in zip(units, closes, strict=True))
        values.append((day, equity))
        daily.append([day, float(equity / p.capital), float(cash), float(receivable), *units])
        cash_weight += cash / equity
        bond_weight += units[3] * closes[3] / equity
        no_bonds += units[3] == 0

    sessions = len(daily) - 1
    participation, when, symbol = max(ratios, default=(None, None, None))
    stats = {
        **metrics(values), "cash": float(cash), "receivable": float(receivable),
        "positions": {s: n for s, n in zip(SYMBOLS, units, strict=True) if n},
        "traded_amount": float(turnover), "trades": len(trades), "floor_trades": floor_trades,
        "commission": float(commission), "slippage": float(slippage), "dividends": float(income),
        "cash_pct": float(100 * cash_weight / sessions), "bond_pct": float(100 * bond_weight / sessions),
        "no_bonds": no_bonds, "blocked": halted, "cash_shortfalls": shortfalls,
        "decisions": len(decisions), "scaled_count": sum(t["multiplier"] < 1 for t in decisions),
        "used_same_day_cash": sum(t["spent"] > t["pre_cash"] for t in decisions),
        "participation_pct": participation, "day": when, "fund": symbol,
        "above_one": sum(x[0] > 1 for x in ratios), "above_five": sum(x[0] > 5 for x in ratios),
    }
    return {"params": asdict(p), "stats": stats, "daily": daily, "trades": trades, "decisions": decisions}


def fixed_control(market: Market, p: Scenario, run: dict) -> None:
    days = market.dates(p)
    original = simulate(days, market.reference, "full", Costs(p.commissionBp, p.slippageBp, p.minimum),
                        BASE if p.mix == "base" else ALTERNATIVE, first=days[1])
    for (day, nav), row in zip(original["curve"], run["daily"], strict=True):
        require(row[0] == day and abs(row[1] - nav) <= 5.001e-8, f"{day} 原始日净值未复现")
    planned = {row["date"]: row for row in run["decisions"]}
    trades = iter(run["trades"])
    for event in original["executions"]:
        actual = planned[event["date"]]
        require(actual["signal"] == event["signal"] and abs(actual["cash"] - event["cash"]) <= 0.005001,
                f"{event['date']} 原调仓后余额或信号有差异")
        for t in event["trades"]:
            row = next(trades)
            require(row[:4] == [event["date"], t["symbol"], t["units"], t["open"]]
                    and abs(row[4] - t["fill"]) <= 0.000000501 and abs(row[5] - t["commission"]) <= 0.005001,
                    f"{event['date']} 原始整手流水未复现")
    require(next(trades, None) is None and original["positions"] == run["stats"]["positions"], "笔数或期末份额有差异")
    skips = [{"date": row["date"], "units": n} for row in run["decisions"] for _, n in row["blocked"]]
    require(skips == original["blocked"], "开盘停牌记录不一致")


def controls(market: Market) -> dict:
    """Match all 200 existing published accounts and the 20 registered-size monthly books."""
    body = (Path(__file__).parent / "data/capital.json").read_bytes()
    require(sha256(body).hexdigest() == CAPITAL_HASH, "本金复核历史结果摘要不符")
    frozen = json.loads(body)
    counts = {"published": 0, "fixed_books": 0, "fixed_days": 0, "fixed_trades": 0}
    precision = {"commission": 2, "slippage": 2, "ending_value": 2, "participation_pct": 6}
    for block in frozen["periods"].values():
        for cost, fees in (("standard", (2.5, 2.5)), ("stress", (5, 10))):
            for capital, samples in block[cost].items():
                for frequency, sides in samples.items():
                    for mix, target in sides.items():
                        p = Scenario(mix, block["start"][:7], block["end"][:7], int(capital), frequency, *fees)
                        run = replay(market, p)
                        stats = run["stats"]
                        require((stats["start"], stats["end"], stats["sessions"])
                                == (block["start"], block["end"], block["sessions"]), "冻结区间不一致")
                        for key, expected in target.items():
                            actual = stats["yearly"].get("2026") if key == "ytd_pct" else stats[key]
                            tolerance = 0.5001 * 10 ** -precision.get(key, 4)
                            same = (abs(expected - actual) <= tolerance if isinstance(expected, float)
                                    else actual == expected)
                            require(same, f"{p} 旧结果 {key} 有差异，复算 {actual}，存档 {expected}")
                        counts["published"] += 1
                        if p.capital == 200_000 and frequency == "monthly":
                            fixed_control(market, p, run)
                            counts["fixed_books"] += 1
                            counts["fixed_days"] += stats["sessions"]
                            counts["fixed_trades"] += stats["trades"]
    require(counts["published"] == frozen["checks"]["books"]
            and counts["fixed_books"] == frozen["checks"]["controls"], "历史参照数量不符")
    return counts


def cases() -> list[Scenario]:
    samples = []
    for start, mix, funding, model in product(HORIZONS, WEIGHTS, ("open", "prefunded"), ("off", "ai", "naive")):
        p = Scenario(mix, start, funding=funding, model=model)
        samples.append(p)
        if start != HORIZONS[0]:
            samples.append(replace(p, commissionBp=5, slippageBp=10))
    # Historical boundaries include the fund split, the auction halt, a partial year and a partial month.
    samples.extend([
        Scenario("base", "2014-09", "2016-12", 10_000, "quarterly", 5, 10),
        Scenario("cross", "2023-01", capital=500_000, frequency="quarterly", commissionBp=5, slippageBp=10),
        Scenario("cross", "2022-02", "2022-05", 100_000, "quarterly", 5, 10, 5, "ai", 6, "prefunded"),
        Scenario("cross", "2022-03", "2022-04", 1_000_000, "monthly", 0, 0, 0, "naive", 16),
        Scenario("base", "2025-08", "2026-02", 123_456, "quarterly", 3, 6, 3, "ai", 8, "open"),
        Scenario("base", "2025-12", "2025-12", 50_000, "monthly", 0, 0, 0, "naive", 12, "prefunded"),
        Scenario("cross", "2026-12", "2026-12", 10_000, "monthly", 50, 50, 20, "ai", 6, "prefunded"),
        Scenario("cross", "2024-05", capital=1_000_000, frequency="quarterly", commissionBp=50,
                 slippageBp=50, minimum=20, model="naive", budgetPct=16, funding="prefunded"),
    ])
    return samples


def prefix_check(market: Market, p: Scenario, run: dict) -> bool:
    months = [m for m in market.months if p.start <= m <= p.end]
    if len(months) == 1:
        return False
    stop = months[(len(months) - 1) // 2]
    # Remove later records from the replay inputs, even when a caller could ignore the end date.
    bounded = copy(market)
    bounded.days = [d for d in market.days if d[:7] <= stop]
    bounded.months = {m: i for m, i in market.months.items() if m <= stop}
    bounded.bars = [{d: row for d, row in bars.items() if d[:7] <= stop} for bars in market.bars]
    bounded.dividends = {d: row for d, row in market.dividends.items() if d[:7] <= stop}
    bounded.signals = {p.mix: {d: row for d, row in market.signals[p.mix].items() if d[:7] <= stop}}
    bounded.reference = {}
    part = replay(bounded, replace(p, end=stop))
    for key in ("daily", "decisions", "trades"):
        rows = [row for row in run[key] if (row["date"] if key == "decisions" else row[0])[:7] <= stop]
        require(rows == part[key], f"{p} 截至 {stop} 的 {key} 随后续区间变化")
    return True


def save(market: Market, output: Path, scenarios: list[Scenario]) -> dict:
    checks = controls(market)
    checks.update(prefixes=0, books=0, days=0, trades=0)
    summary = {
        "schema": "zhunban.lab.audit.v1", "through": CUT, "symbols": SYMBOLS,
        "research_sha256": RESEARCH_HASH, "prices_sha256": PRICE_HASH, "model_sha256": market.digest,
        "columns": {"daily": ["date", "nav", "cash", "receivable", *SYMBOLS],
                    "trades": ["date", "symbol", "units", "open", "fill", "commission"]},
        "checks": checks, "runs": [],
    }
    output.mkdir(parents=True, exist_ok=False)
    (output / "papers").mkdir()
    for i, p in enumerate(scenarios, 1):
        key = f"{i:03d}-{p.mix}-{p.start}-{p.model}-{p.funding}"
        run = {"id": key, **replay(market, p)}
        checks["prefixes"] += prefix_check(market, p, run)
        stats = run["stats"]
        checks["books"] += 1
        checks["days"] += stats["sessions"]
        checks["trades"] += stats["trades"]
        name = f"papers/{key}.json"
        payload = json.dumps(run, allow_nan=False, separators=(",", ":")).encode()
        write_exclusive(output / name, payload)
        summary["runs"].append({"id": key, "params": run["params"], "stats": stats,
                                "file": name, "sha256": sha256(payload).hexdigest()})
    write_exclusive(output / "summary.json", (json.dumps(summary, allow_nan=False, indent=2) + "\n").encode())
    return checks


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research", type=Path, required=True)
    parser.add_argument("--prices", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="新建审计结果目录，不覆盖现有文件")
    parser.add_argument("--cases", type=Path, help="可选。用 JSON 参数数组替代默认历史区间")
    args = parser.parse_args()
    _, research = load_archive(args.research, RESEARCH_HASH, require_pin=True, limit=8 * 1024 * 1024)
    _, prices = load_archive(args.prices, PRICE_HASH, require_pin=True, limit=8 * 1024 * 1024)
    scenarios = cases() if args.cases is None else [Scenario(**v) for v in json.loads(args.cases.read_bytes())]
    require(bool(scenarios), "无回放参数")
    print(json.dumps(save(Market(research, prices), args.output, scenarios), indent=2))


if __name__ == "__main__":
    main()
