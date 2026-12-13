"""Replay monthly deposits using pinned ETF prices, with a separate fund-unit audit."""
from __future__ import annotations

import argparse
from copy import copy
import csv
from dataclasses import asdict, dataclass, replace
from datetime import date
from decimal import Decimal as D
from hashlib import sha256
from itertools import product
import json
from math import exp, expm1, fsum, isfinite
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from app.archive_io import load_archive, write_csv, write_exclusive
from app.audit_lab import CENT, HORIZONS, SYMBOLS, WEIGHTS, Market, Scenario, metrics, replay, require
from app.engine.fixed import ETF, HALT, SPLIT_DAY
from app.engine.risk_model import CUT, PRICE_HASH, RESEARCH_HASH

PROTOCOL = "fa42ffdcdee72139b296c27abf2965f4e31dfb171da87dcda630820159f2148d"
WINDOW_PROTOCOL = "976a537bc4866dab008a016fdd1f140b9f8170c48fc6e4fc75f1c97a60840124"
CROSS_HASH = "00d8041033e0f651a28e1886014efacb50639593e86edd1f994b105e2902d609"
MODEL_HASH = "8fd0af1835b621359ea2fb51d448bfe599a3bd65ed784f204685fe03922592d7"
PINS = {"research": RESEARCH_HASH, "prices": PRICE_HASH, "cross": CROSS_HASH}
AMOUNTS = ((200_000, 3000), (10_000, 1000))
MODELS = {"off": "固定比例", "ai": "岭回归控仓", "naive": "上月波动控仓"}
MIXES = {"base": "原均衡", "cross": "跨市场"}
COLUMNS = {
    "daily": ["date", "nav", "cash", "receivable", *SYMBOLS, "contribution", "invested", "equity", "profit"],
    "trades": ["date", "symbol", "units", "open", "fill", "commission"],
    "flows": ["date", "amount"],
}


@dataclass(frozen=True)
class Plan(Scenario):
    funding: str = "prefunded"
    monthlyContribution: int = 3000

    @property
    def allocation(self) -> tuple[int, ...]:
        return WEIGHTS[self.mix]

    def weights_at(self, day: str, signal: dict) -> tuple[int, ...]:
        return self.allocation

    def __post_init__(self):
        super().__post_init__()
        require(type(self.monthlyContribution) is int and 0 <= self.monthlyContribution <= 100_000,
                "月追加应为 0 至 10 万元的整数")


def market_from_archives(args: argparse.Namespace) -> Market:
    files = {key: load_archive(getattr(args, key), digest, require_pin=True, limit=8 * 1024 * 1024)[1]
             for key, digest in PINS.items()}
    prices, cross = files["prices"], files["cross"]
    market = Market(files["research"], prices)  # Verifies decoded prices, dividends and forecast chronology.
    require(market.digest == MODEL_HASH, "重建的逐月预测与冻结预测摘要不符")
    require(cross["symbol"] == ETF and cross["through"] == CUT and cross["base_hash"] == prices["base_hash"]
            and cross["em"] == prices["symbols"][ETF]["east"]
            and cross["actions"] == {"splits": {SPLIT_DAY: 2}, "dividends": {}}, "513500 归档不一致")
    announcements = {d for d, title, _ in cross["notices"] if "停复牌" in title}
    require(announcements & set(market.signals["cross"]) == {HALT}, "开盘停复牌公告有变")
    for symbol, data in prices["symbols"].items():
        for day, quote in data["east"].items():
            require(len(quote) == 3 and all(v > 0 and isfinite(v) for v in quote), f"{symbol} {day} 量价无效")
    return market


def span(start: str, end: str) -> int:
    return (date.fromisoformat(end) - date.fromisoformat(start)).days


def xirr_pct(flows: list[list]) -> float | None:
    """One terminal value and only deposits. The accumulated cost is monotone in log(1+r)."""
    end, terminal = flows[-1]
    if span(flows[0][0], end) < 365:
        return None
    costs = [(-v, span(day, end) / 365) for day, v in flows[:-1]]
    require(all(v > 0 and years >= 0 for v, years in costs)
            and terminal > sum(v for v, years in costs if years == 0), "现金流不满足唯一资金加权收益率条件")

    def future_cost(log_rate: float) -> float:
        return fsum(v * exp(years * log_rate) for v, years in costs)

    lo, hi = -1.0, 1.0
    while future_cost(lo) > terminal:
        lo *= 2
    while future_cost(hi) < terminal:
        hi *= 2
    for _ in range(72):
        mid = (lo + hi) / 2
        if future_cost(mid) < terminal:
            lo = mid
        else:
            hi = mid
    return 100 * expm1((lo + hi) / 2)


def account(market: Market, p: Plan) -> dict:
    """Decimal account. External cash arrives before returns, independently of rebalancing."""
    days = market.dates(p)
    closes = [quotes[days[0]][1] for quotes in market.bars]
    cash = equity = D(p.capital)
    invested = p.capital
    nav = anchor_nav = D(1)
    anchor_assets = equity
    units = [0] * 4
    pending: dict[str, D] = {}
    curve = [(days[0], nav)]
    daily = [[days[0], 1, invested, 0, *units, 0, invested, invested, 0]]
    flows = [[days[1], -p.capital]]
    trades, decisions, ratios = [], [], []
    rate, slip, minimum = D(str(p.commissionBp)) / 10_000, D(str(p.slippageBp)) / 10_000, D(str(p.minimum))
    income = commission = slippage = turnover = cash_share = bond_share = D(0)
    floor_trades = no_bonds = below_cost = 0
    worst_gap, worst_day = D(0), None
    for prior, day in zip(days, days[1:]):
        first = day == days[1]
        month_start = prior[:7] != day[:7]
        deposit = p.monthlyContribution if month_start and not first else 0
        prior_cash = cash
        if deposit:
            invested += deposit
            cash += deposit
            anchor_nav, anchor_assets = nav, equity + deposit
            flows.append([day, -deposit])
        base = equity + deposit
        reserved = cash  # Today's proceeds and distributions are not known at yesterday's close.
        if day == SPLIT_DAY:
            units[1] *= 2
            closes[1] /= 2
        for index, amount, due in market.dividends.get(day, ()):
            payout = (amount * units[index]).quantize(CENT)
            pending[due] = pending.get(due, D(0)) + payout
            income += payout
        for due in list(pending):
            if due <= day:
                cash += pending.pop(due)

        if first or (month_start and (p.frequency == "monthly" or day[5:7] in ("01", "04", "07", "10"))):
            estimate = market.signals[p.mix][day].get(p.model)
            scale = min(D(1), D(str(p.budgetPct)) / D(str(estimate))) if estimate else D(1)
            targets = [int(base * w * scale / (10_000 * price)) * 100
                       for w, price in zip(p.weights_at(day, market.signals[p.mix][day]), closes, strict=True)]
            changes = [target - n for target, n in zip(targets, units, strict=True)]
            blocked, missing = [], []
            spent = D(0)
            for i in sorted(range(4), key=lambda j: changes[j] > 0):
                n = changes[i]
                if not n:
                    continue
                if i == 1 and day in (HALT, SPLIT_DAY):
                    blocked.append([ETF, n])
                    continue
                opening, _, amount = market.bars[i][day]
                fill = opening * (1 + slip if n > 0 else 1 - slip)
                if n > 0:
                    available = cash if p.funding == "open" else reserved - spent
                    budget = max(D(0), min(available - minimum, available / (1 + rate)))
                    n = min(n, int(budget / (fill * 100)) * 100)
                    if n < changes[i]:
                        missing.append([SYMBOLS[i], changes[i] - n])
                    if not n:
                        continue
                gross = abs(n) * fill
                fee = max(minimum, gross * rate)
                if n > 0:
                    spent += gross + fee
                cash -= n * fill + fee
                units[i] += n
                require(cash >= 0 and units[i] >= 0 and n % 100 == 0, f"{day} 非整手、透支或卖空")
                commission += fee
                slippage += abs(n) * opening * slip
                turnover += gross
                floor_trades += gross * rate < minimum
                trades.append([day, SYMBOLS[i], n, float(opening), float(fill), float(fee)])
                ratios.append((float(abs(n) * opening * 100 / amount), day, SYMBOLS[i]))
            require(p.funding != "prefunded" or spent <= reserved, f"{day} 买入占用了当日到账资金")
            decisions.append({"date": day, "signal": prior, "estimate_pct": estimate, "multiplier": float(scale),
                              "targets": targets, "pre_cash": float(prior_cash), "contribution": deposit,
                              "cash": float(cash), "spent": float(spent),
                              "blocked": blocked, "shortfalls": missing})

        for i, quotes in enumerate(market.bars):
            if i != 1 or day != SPLIT_DAY:
                closes[i] = quotes[day][1]
        receivable = sum(pending.values(), D(0))
        equity = cash + receivable + sum(n * price for n, price in zip(units, closes, strict=True))
        # Telescope daily factors between deposits, keeping equal closing values exactly tied.
        nav = anchor_nav * (equity / anchor_assets)
        profit = equity - invested
        curve.append((day, nav))
        daily.append([day, float(nav), float(cash), float(receivable), *units,
                      deposit, invested, float(equity), float(profit)])
        cash_share += cash / equity
        bond_share += units[3] * closes[3] / equity
        no_bonds += units[3] == 0
        below_cost += profit < 0
        if profit < -worst_gap:
            worst_gap, worst_day = -profit, day

    sessions = len(curve) - 1
    participation, when, symbol = max(ratios, default=(None, None, None))
    flows.append([days[-1], float(equity)])
    stats = {
        **metrics(curve), "prior": days[0], "ending_value": float(equity), "nav": float(nav),
        "invested": invested, "profit": float(profit), "contributions": len(flows) - 2,
        "xirr_pct": xirr_pct(flows), "xirr_days": span(days[1], days[-1]), "annual_days": span(days[0], days[-1]),
        "below_cost_days": below_cost, "worst_gap": float(worst_gap), "worst_gap_day": worst_day,
        "cash": float(cash), "receivable": float(receivable),
        "positions": {s: n for s, n in zip(SYMBOLS, units, strict=True) if n},
        "traded_amount": float(turnover), "trades": len(trades), "floor_trades": floor_trades,
        "commission": float(commission), "slippage": float(slippage), "dividends": float(income),
        "cash_pct": float(100 * cash_share / sessions), "bond_pct": float(100 * bond_share / sessions),
        "no_bonds": no_bonds, "blocked": sum(len(t["blocked"]) for t in decisions),
        "cash_shortfalls": sum(len(t["shortfalls"]) for t in decisions),
        "decisions": len(decisions), "scaled_count": sum(t["multiplier"] < 1 for t in decisions),
        "used_same_day_cash": sum(t["spent"] > t["pre_cash"] + t["contribution"] + 1e-7 for t in decisions),
        "participation_pct": participation, "day": when, "fund": symbol,
        "above_one": sum(x[0] > 1 for x in ratios), "above_five": sum(x[0] > 5 for x in ratios), "unknown": 0,
    }
    return {"params": asdict(p), "stats": stats, "daily": daily, "trades": trades,
            "decisions": decisions, "flows": flows, "participation": [x[0] for x in ratios]}


def reconcile(market: Market, p: Plan, run: dict) -> dict:
    """Infer fills from position deltas. Independently rebuild cash, P&L and portfolio units."""
    records, stats = run["daily"], run["stats"]
    dates = market.dates(p)
    require([r[0] for r in records] == dates and records[0][1:] == [1, p.capital, 0, 0, 0, 0, 0, 0,
                                                                p.capital, p.capital, 0], "日期或基准行错误")
    schedule = [market.days[i] for m, i in market.months.items() if p.start <= m <= p.end]
    flows = [[schedule[0], -p.capital]]
    if p.monthlyContribution:
        flows.extend([d, -p.monthlyContribution] for d in schedule[1:])
    require(run["flows"][:-1] == flows, "外部入金日历不一致")
    topups = {d: -v for d, v in flows[1:]}
    due_dates = {d for d in schedule if d == schedule[0] or p.frequency == "monthly" or int(d[5:7]) % 3 == 1}
    decisions = {item["date"]: item for item in run["decisions"]}
    require(due_dates == set(decisions) and len(due_dates) == len(run["decisions"]), "调仓日历有误")
    trades = iter(run["trades"])
    curves = [1.0]
    shares = equity = cash = float(p.capital)
    invested = p.capital
    last = [float(series[dates[0]][1]) for series in market.bars]
    gross = [0.0] * 4
    effects = [0.0] * 5
    obligations = []
    net_bought = commission = slippage = max_money = max_nav = 0.0
    for prior, row in zip(records, records[1:]):
        day = row[0]
        old, held = prior[4:8], row[4:8]
        amount = topups.get(day, 0)
        shares += amount / curves[-1]  # Issue portfolio units at yesterday's NAV, before market P&L.
        invested += amount
        require(row[8:10] == [amount, invested], f"{day} 追加或累计投入不一致")
        gains = [0.0] * 5
        for j, per_share, due in market.dividends.get(day, ()):
            value = round(old[j] * float(per_share), 2)
            obligations.append((due, value))
            gains[j] += value
        paid = sum(v for dt, v in obligations if dt <= day)
        unpaid = sum(v for dt, v in obligations if dt > day)
        if day == SPLIT_DAY:
            old[1] *= 2
            last[1] /= 2
        changes = [held[j] - old[j] for j in range(4)]
        if day in decisions:
            decision = decisions[day]
            signal = market.signals[p.mix][day].get(p.model)
            ratio = min(1.0, p.budgetPct / signal) if signal else 1.0
            targets = [int((equity + amount) * w * ratio / last[j] / 10_000 + 1e-10) * 100
                       for j, w in enumerate(p.weights_at(day, market.signals[p.mix][day]))]
            require(decision["targets"] == targets and decision["signal"] == prior[0]
                    and decision["estimate_pct"] == signal and decision["contribution"] == amount
                    and abs(decision["pre_cash"] - cash) < 1e-6, f"{day} 目标或信号日不一致")
            spend, blocked, missing = 0.0, [], []
            for sign, j in product((-1, 1), range(4)):
                target, n, symbol = targets[j] - old[j], changes[j], SYMBOLS[j]
                if not target:
                    require(n == 0, f"{day} 无需调仓却成交")
                if sign * target <= 0:
                    continue
                if symbol == ETF and day in (SPLIT_DAY, HALT):
                    require(n == 0, f"{day} 开盘停牌却成交")
                    blocked.append([symbol, target])
                    continue
                opening = float(market.bars[j][day][0])
                price = opening * (1 + sign * p.slippageBp / 10_000)
                expected = target
                if sign == 1:
                    available = invested + paid - net_bought - commission - slippage
                    if p.funding == "prefunded":
                        available = cash + amount - spend
                    # Check the order one lot at a time, independently of the decimal budget inversion.
                    while expected:
                        order = expected * price
                        if order + max(p.minimum, order * p.commissionBp / 10_000) <= available + 1e-7:
                            break
                        expected -= 100
                    if expected < target:
                        missing.append([symbol, target - expected])
                require(n == expected, f"{day} {symbol} 成交与资金或目标不一致")
                if not n:
                    continue
                fee = max(p.minimum, abs(n) * price * p.commissionBp / 10_000)
                slip = abs(n) * abs(price - opening)
                event = next(trades, None)
                require(event is not None and event[:4] == [day, symbol, n, opening]
                        and abs(event[4] - price) < 1e-9 and abs(event[5] - fee) < 1e-7, f"{day} 成交记录不一致")
                net_bought += n * opening
                commission += fee
                slippage += slip
                gains[4] -= fee + slip
                if n > 0:
                    spend += n * price + fee
            require(decision["blocked"] == blocked and decision["shortfalls"] == missing
                    and abs(decision["spent"] - spend) < 1e-6, f"{day} 停牌、缩量或买款不一致")
        else:
            require(not any(changes), f"{day} 非调仓日持仓变化")
        for j, series in enumerate(market.bars):
            if j == 1 and day == SPLIT_DAY:
                continue
            opening, close = map(float, series[day][:2])
            gains[j] += old[j] * (opening - last[j]) + held[j] * (close - opening)
            last[j] = close
        for i, gain in enumerate(gains):
            effects[i] += 100 * gain * curves[-1] / (equity + amount)
            if i < 4:
                gross[i] += gain
        cash = invested + paid - net_bought - commission - slippage
        profit = fsum(gross) - commission - slippage
        equity = invested + profit
        curves.append(equity / shares)
        max_nav = max(max_nav, abs(curves[-1] - row[1]))
        max_money = max(max_money, abs(cash - row[2]), abs(unpaid - row[3]),
                        abs(equity - row[10]), abs(profit - row[11]))
    require(max_nav < 1e-10 and max_money < 1e-6 and next(trades, None) is None, "单位净值、现金或持仓未对平")
    require(abs(sum(effects) - stats["return_pct"]) < 1e-8 and abs(commission - stats["commission"]) < 1e-6
            and abs(slippage - stats["slippage"]) < 1e-6 and abs(profit - stats["profit"]) < 1e-6,
            "累计收益或费用归因不一致")
    peak, loss = 1.0, 0.0
    for nav in curves:
        peak = max(peak, nav)
        loss = min(loss, nav / peak - 1)
    period = span(dates[0], dates[-1])
    require(abs(100 * loss - stats["drawdown_pct"]) < 1e-8, "回撤不一致")
    if period >= 365:
        require(abs(100 * (curves[-1] ** (365.2425 / period) - 1) - stats["annual_pct"]) < 1e-8, "年化不符")
    else:
        require(stats["annual_pct"] is None, "短期收益不年化")
    rate = stats["xirr_pct"]
    residual = 0.0
    if span(dates[1], dates[-1]) >= 365:
        flows.append([dates[-1], equity])
        residual = abs(fsum(v / (1 + rate / 100) ** (span(dates[1], day) / 365) for day, v in flows))
        require(residual < 1e-6, "XIRR 折现余额超限")
    else:
        require(rate is None, "短期资金收益不年化")
    run.update(pnl=gross, effects=effects)
    return {"max_nav": max_nav, "max_yuan": max_money, "max_xnpv_yuan": residual}


def plans() -> list[Plan]:
    return [Plan(mix, start, capital=capital, monthlyContribution=deposit, frequency=frequency,
                 model=model, funding=funding, commissionBp=fees[0], slippageBp=fees[1])
            for frequency, fees, funding, start, (capital, deposit), model, mix in product(
                ("monthly", "quarterly"), ((2.5, 2.5), (5, 10)), ("prefunded", "open"),
                HORIZONS, AMOUNTS, MODELS, MIXES)]


def principal(p: Plan) -> bool:
    return p.frequency == "monthly" and p.commissionBp == p.slippageBp == 2.5 and p.funding == "prefunded"


def check_control(market: Market, p: Plan) -> None:
    plain = replace(p, monthlyContribution=0)
    base = replay(market, plain)
    run = account(market, plain)
    require(base["trades"] == run["trades"] and [row[:8] for row in run["daily"]] == base["daily"],
            "零追加与原交互账本的逐日数据或逐笔流水不一致")
    for key, expected in base["stats"].items():
        value = run["stats"][key]
        require(value == expected or (isinstance(value, float) and abs(value - expected) < 1e-9),
                f"零追加与原交互账本的 {key} 不一致")


def check_prefix(market: Market, p: Plan, run: dict) -> None:
    months = [d for d in market.months if p.start <= d <= p.end]
    stop = months[len(months) // 2 - 1]
    bounded = copy(market)
    bounded.days = [d for d in market.days if d[:7] <= stop]
    bounded.months = {d: i for d, i in market.months.items() if d <= stop}
    bounded.bars = [{d: v for d, v in series.items() if d[:7] <= stop} for series in market.bars]
    bounded.dividends = {d: v for d, v in market.dividends.items() if d[:7] <= stop}
    bounded.signals = {p.mix: {d: v for d, v in market.signals[p.mix].items() if d[:7] <= stop}}
    bounded.reference = {}
    partial = account(bounded, replace(p, end=stop))
    for key in ("daily", "trades", "decisions"):
        rows = [r for r in run[key] if (r["date"] if key == "decisions" else r[0])[:7] <= stop]
        require(partial[key] == rows, f"{stop} 截断前后的 {key} 不一致")


def write_book(output: Path, key: str, run: dict) -> dict:
    payload = json.dumps({"id": key, **run}, allow_nan=False, separators=(",", ":")).encode()
    name = f"papers/{key}.json"
    write_exclusive(output / name, payload)
    return {"id": key, "params": run["params"], "stats": run["stats"], "file": name,
            "sha256": sha256(payload).hexdigest()}


def boundaries(market: Market, output: Path) -> list[dict]:
    result = []
    for i, p in enumerate((Plan("cross", "2022-02", "2022-05", frequency="quarterly", model="ai"),
                           Plan("cross", "2025-12", "2026-11", model="naive", monthlyContribution=1000),
                           Plan("cross", "2026-12", capital=10_000, monthlyContribution=1000)), 1):
        run = account(market, p)
        reconcile(market, p, run)
        result.append(write_book(output, f"boundary-{i}", run))
    return result


def comparisons(runs: list[dict]) -> tuple[dict, list[list]]:
    """Match all parameters except the one being compared. Count using unrounded results."""
    index = {Plan(**run["params"]): run for run in runs}
    require(len(index) == len(runs), "情景参数重复")
    counts = {"principal": {}, "all": {}}
    rows = [["对照", "主情景", "研究组编号", "参照组编号", "净损益差(元)", "XIRR差(百分点)",
             "时间加权年化差(百分点)", "最大回撤差(百分点，正数更浅)", "三项同时改善"]]
    for p, trial in index.items():
        peers = []
        if p.mix == "cross":
            peers.append(("跨市场对原均衡", replace(p, mix="base")))
        if p.model != "off":
            peers.append((MODELS[p.model] + "对固定比例", replace(p, model="off")))
        if p.model == "ai":
            peers.append(("岭回归控仓对上月波动控仓", replace(p, model="naive")))
        for label, q in peers:
            ref = index[q]
            keys = ("profit", "xirr_pct", "annual_pct", "drawdown_pct")
            delta = [trial["stats"][k] - ref["stats"][k] for k in keys]
            better = [delta[1] > 0, delta[2] > 0, delta[3] >= 0]
            for scope in ("principal", "all") if principal(p) else ("all",):
                count = counts[scope].setdefault(label, dict.fromkeys(("pairs", "xirr", "twr", "risk", "joint"), 0))
                for key, ok in zip(count, (True, *better, all(better)), strict=True):
                    count[key] += int(ok)
            rows.append([label, int(principal(p)), trial["id"], ref["id"], *delta, int(all(better))])
    return counts, rows


def summary_table(runs: list[dict]) -> list[list]:
    rows = [["编号", "主情景", "组合", "仓位", "首次入金日", "期末收盘日", "基准收盘日", "初始本金(元)",
             "每月追加(元)", "追加次数", "累计投入(元)", "期末总资产(元)", "净损益(元)", "XIRR(%)",
             "时间加权年化(%)", "时间加权累计(%)", "单位净值最大回撤(%)", "回撤前高", "谷底", "收复日",
             "低于累计投入天数", "低于累计投入最大缺口(元)", "最大缺口日", "调仓频率", "买款来源",
             "佣金(基点)", "滑点(基点)", "单笔最低佣金(元)", "佣金合计(元)", "滑点合计(元)", "分红(元)",
             "期末现金(元)", "期末应收(元)", "日均现金(%)", "日均国债(%)", "未持有国债天数", "调仓次数",
             "成交笔数", "触发最低佣金笔数", "开盘受阻笔数", "资金不足笔数", "使用当日到账资金天数",
             "单笔占全天成交额最大值(%)", "最大占比日", "最大占比基金", "占比超5%笔数"]]
    for run in runs:
        p, s = Plan(**run["params"]), run["stats"]
        rows.append([run["id"], int(principal(p)), MIXES[p.mix], MODELS[p.model], s["start"], s["end"], s["prior"],
                     p.capital, p.monthlyContribution, s["contributions"], s["invested"], round(s["ending_value"], 2),
                     round(s["profit"], 2), s["xirr_pct"], s["annual_pct"], s["return_pct"], s["drawdown_pct"],
                     s["drawdown_peak"], s["drawdown_bottom"], s["recovered"], s["below_cost_days"],
                     round(s["worst_gap"], 2), s["worst_gap_day"], "每月" if p.frequency == "monthly" else "每季",
                     "前收现金加追加" if p.funding == "prefunded" else "可含当日到账股息与卖款",
                     p.commissionBp, p.slippageBp, p.minimum, round(s["commission"], 2), round(s["slippage"], 2),
                     round(s["dividends"], 2), round(s["cash"], 2), s["receivable"], s["cash_pct"], s["bond_pct"],
                     s["no_bonds"], s["decisions"], s["trades"], s["floor_trades"], s["blocked"], s["cash_shortfalls"],
                     s["used_same_day_cash"], s["participation_pct"], s["day"], s["fund"], s["above_five"]])
    return rows


def export(market: Market, output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    (output / "papers").mkdir()
    checks = dict.fromkeys(("books", "days", "trades", "controls", "prefixes", "deposits",
                             "max_yuan", "max_nav", "max_xnpv_yuan"), 0)
    summary = {"schema": "zhunban.savings.v1", "through": CUT, "symbols": SYMBOLS, "protocol": PROTOCOL,
               "hashes": {**PINS, "model": market.digest}, "columns": COLUMNS,
               "checks": checks, "runs": [], "boundaries": boundaries(market, output)}
    flows = [["编号", "日期", "事项", "投资人现金流(元)"]]
    trades = [["编号", "日期", "基金", "成交份额(买正卖负)", "开盘价", "含滑点价", "佣金(元)", "占全天成交额(%)"]]
    effects = [["编号", "项目", "净损益分项(元)", "时间加权累计收益贡献(百分点)"]]
    with (output / "逐日账本.csv").open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["编号", "日期", "单位净值", "可用现金(元)", "应收(元)", *[s + "份额" for s in SYMBOLS],
                         "当日追加(元)", "累计投入(元)", "总资产(元)", "净损益(元)"])
        for i, p in enumerate(plans(), 1):
            key = f"S{i:03d}"
            run = account(market, p)
            for name, error in reconcile(market, p, run).items():
                checks[name] = max(checks[name], error)
            if principal(p):
                check_control(market, p)
                checks["controls"] += 1
            check_prefix(market, p, run)
            checks["prefixes"] += 1
            s = run["stats"]
            checks["books"] += 1
            checks["trades"] += s["trades"]
            checks["days"] += s["sessions"]
            checks["deposits"] += s["contributions"]
            summary["runs"].append(write_book(output, key, run))
            writer.writerows([key, *row] for row in run["daily"])
            trades.extend([key, *t, size] for t, size in zip(run["trades"], run["participation"], strict=True))
            for j, (day, amount) in enumerate(run["flows"]):
                flows.append([key, day, "初始投入" if not j else "追加" if amount < 0 else "期末估值", amount])
            amounts = [*run["pnl"], -s["commission"] - s["slippage"]]
            effects.extend([key, symbol, amount, effect] for symbol, amount, effect in
                           zip((*SYMBOLS, "佣金和滑点"), amounts, run["effects"], strict=True))
    summary["comparisons"], pairs = comparisons(summary["runs"])
    write_csv(output / "长期按月投入-288组对照.csv", summary_table(summary["runs"]))
    write_csv(output / "配对差值.csv", pairs)
    write_csv(output / "外部现金流.csv", flows)
    write_csv(output / "逐笔成交.csv", trades)
    write_csv(output / "累计收益归因.csv", effects)
    write_exclusive(output / "summary.json", (json.dumps(summary, allow_nan=False, indent=2) + "\n").encode())
    # The spreadsheet bundle is self-contained. Keep unrounded JSON books separate for application audits.
    with ZipFile(output / "长期按月投入-核账明细-20261211.zip", "x", ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(output.glob("*.csv")):
            archive.write(path, arcname=path.name)
        audit = {k: v for k, v in summary.items() if k not in ("runs", "boundaries")}
        archive.writestr("复核摘要.json", json.dumps(audit, ensure_ascii=False, allow_nan=False, indent=2))
    return checks


def rolling(market: Market, output: Path) -> dict:
    """Post-study comparison. Each start is a new cash account, never a slice of another path."""
    output.mkdir(parents=True, exist_ok=False)
    months = list(market.months)
    checks = dict.fromkeys(("books", "days", "trades", "max_yuan", "max_nav", "max_xnpv_yuan"), 0)
    groups = []
    fields = ("profit", "xirr_pct", "annual_pct", "drawdown_pct", "participation_pct")
    labels = ("净损益(元)", "XIRR(%)", "时间加权年化(%)", "最大回撤(%)", "最高成交额占比(%)")
    table = [["持有月数", "初始本金(元)", "每月追加(元)", "仓位", "首笔入金日", "期末收盘日", "累计投入(元)",
              "非重叠样本", *(name + key for name in MIXES.values() for key in labels),
              "跨市场XIRR差(百分点)", "跨市场时间加权年化差(百分点)", "跨市场回撤差(百分点)", "三项同时改善"]]
    for length, (capital, deposit), model in product((36, 60), AMOUNTS, MODELS):
        rows = []
        # Require the next month's first trading day to confirm the previous month's last close.
        for i in range(len(months) - length):
            stats = []
            for mix in MIXES:
                p = Plan(mix, months[i], months[i + length - 1], capital=capital,
                         monthlyContribution=deposit, model=model)
                run = account(market, p)
                for name, error in reconcile(market, p, run).items():
                    checks[name] = max(checks[name], error)
                s = run["stats"]
                require(s["invested"] == capital + (length - 1) * deposit, "持有月数与累计投入不符")
                stats.append(s)
                checks["books"] += 1
                checks["days"] += s["sessions"]
                checks["trades"] += s["trades"]
            a, b = stats
            diff = [b[key] - a[key] for key in fields[1:4]]
            joint = diff[0] > 0 and diff[1] > 0 and diff[2] >= 0
            rows.append((a["start"], a["end"], diff[0], joint, a["profit"] < 0, b["profit"] < 0))
            table.append([length, capital, deposit, MODELS[model], a["start"], a["end"], a["invested"],
                          int(i % length == 0), *(s[k] for s in stats for k in fields), *diff, int(joint)])
        worst = min(rows, key=lambda r: r[2])
        nonoverlap = rows[::length]
        require(all(x[1] < y[0] for x, y in zip(nonoverlap, nonoverlap[1:])), "非重叠样本日期交叠")
        groups.append({"months": length, "capital": capital, "monthlyContribution": deposit, "model": model,
                       "pairs": len(rows), "xirr": sum(r[2] > 0 for r in rows), "joint": sum(r[3] for r in rows),
                       "base_losses": sum(r[4] for r in rows), "cross_losses": sum(r[5] for r in rows),
                       "worst_start": worst[0], "worst_end": worst[1], "worst_xirr_pp": worst[2],
                       "nonoverlap": {"pairs": len(nonoverlap), "xirr": sum(r[2] > 0 for r in nonoverlap),
                                      "joint": sum(r[3] for r in nonoverlap)}})
    result = {"schema": "zhunban.savings.windows.v1", "through": CUT, "protocol": WINDOW_PROTOCOL,
              "hashes": {**PINS, "model": market.digest}, "checks": checks, "groups": groups}
    write_csv(output / "长期按月投入-逐月建仓.csv", table)
    write_exclusive(output / "windows.json", (json.dumps(result, allow_nan=False, indent=2) + "\n").encode())
    return checks


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for key in PINS:
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="写入尚未存在的新目录")
    parser.add_argument("--windows", action="store_true", help="单独复算逐月建仓的三年及五年追加观察")
    args = parser.parse_args()
    run = rolling if args.windows else export
    print(json.dumps(run(market_from_archives(args), args.output), indent=2))


if __name__ == "__main__":
    main()
