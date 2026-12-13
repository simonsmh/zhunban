"""Compare lot sizes, actual turnover participation and a single quarterly schedule.

Run offline with the frozen four-ETF price file. All accounts here are separate
historical simulations. Nothing is written to the registered strategy trackers.
"""
from __future__ import annotations

import argparse
import asyncio
from bisect import bisect_left
import csv
from dataclasses import asdict
import gzip
from hashlib import sha256
from io import BytesIO, TextIOWrapper
import json
from math import isfinite
from pathlib import Path

from app.archive_io import load_archive, write_csv, write_exclusive
from app.audit_research import reconcile, require, truncate
from app.db.datasets import read_dataset
from app.db.session import engine
from app.engine.annual import BONDS, CAPITAL, LOT, PERIODS, Costs, Panel, _frozen_comparison, _metrics
from app.engine.fixed import ALTERNATIVE, BASE, ETF, HALT, SPLIT_DAY, simulate
from app.services.research import DATA_KEY
from app.study_diversification import CHARGES, CUT, PRIOR
from app.study_execution import COST_LABELS, PERIOD_LABELS

PROTOCOL = "7ffa2d10966911641fa913244fca2b687dc359dbc5ae502cb9335bb648a5da51"
PRICE_HASH = "c69113fd6e7ff91ee283084655dca2bf652e2b7841c91d91522fd19169b18b39"
PRINCIPALS = (10_000, 50_000, 100_000, 200_000, 500_000)
FREQUENCIES = {"monthly": "每月", "quarterly": "每季"}
MIXES = {"base": (BASE, "原均衡"), "cross": (ALTERNATIVE, "跨市场")}
HEADER = ["区间", "每边费用", "起始资金", "组合", "调仓"]


def validate(source: dict, panel: Panel) -> tuple[dict, dict]:
    """Use the unadjusted series for trades. Validate actual currency amounts separately."""
    require(source["schema"] == "zhunban.principal.v1" and source["through"] == CUT
            and set(source["symbols"]) == set(ALTERNATIVE)
            and sha256(source["protocol"].encode()).hexdigest() == PROTOCOL, "数据范围或方案摘要错误")
    sessions = set(panel.days[bisect_left(panel.days, PRIOR):])
    assets = {s: panel.assets[s] for s in BASE}
    fields = source["symbols"]
    assets[ETF] = {"bars": {d: v[:2] for d, v in fields[ETF]["east"].items()},
                   "dividends": {}, "splits": {"2022-03-28": 2}}
    matched, maximum = 0, 0.0
    for symbol, item in fields.items():
        bars, recent = item["east"], item["ths"]
        dates = sessions - {SPLIT_DAY} if symbol == ETF else sessions
        require(set(bars) == dates and CUT in recent and set(recent) <= dates, f"{symbol} 行情不齐")
        for day, values in bars.items():
            require(len(values) == 3 and all(isfinite(v) and v > 0 for v in values)
                    and assets[symbol]["bars"][day] == values[:2], f"{symbol} {day} 量价或复权口径不符")
        for day, values in recent.items():
            require(bars[day][:2] == values[:2] and isfinite(values[2]) and values[2] > 0, "扶摇行情不符")
            maximum = max(maximum, abs(values[2] / bars[day][2] - 1))
            matched += 1
    require(maximum < 0.0001, "近期成交额差异过大，需核对金额单位")
    return assets, {"bars": sum(len(item["east"]) for item in fields.values()),
                    "recent": matched, "max_turnover_delta_pct": round(100 * maximum, 9)}


def rebalance(day: str, capital: float, previous: dict, cash: float, holdings: dict,
              weights: dict, costs: Costs, assets: dict) -> tuple[float, list, list]:
    """Size before looking up openings. Skip only the affected leg of a documented halt."""
    target = {s: int(capital * weight / previous[s] / LOT) * LOT for s, weight in weights.items()}
    changes = {s: target[s] - holdings[s] for s in weights}
    orders, blocked = [], []
    for s in sorted(changes, key=lambda code: changes[code] > 0):
        n = changes[s]
        if not n:
            continue
        if s == ETF and day in (HALT, SPLIT_DAY):
            blocked.append({"date": day, "units": n})
            continue
        price = assets[s]["bars"][day][0]
        fill = price * (1 + (1 if n > 0 else -1) * costs.slippage_bp / 10_000)
        rate = costs.commission_bp / 10_000
        if n > 0:
            # Both the minimum and the variable commission must fit. Never finance a trade on credit.
            available = max(0, min(cash - costs.minimum, cash / (1 + rate)))
            n = min(n, int(available / fill / LOT) * LOT)
        if not n:
            continue
        fee = max(costs.minimum, abs(n) * fill * rate)
        cash -= n * fill + fee
        holdings[s] += n
        orders.append({"symbol": s, "units": n, "open": price, "fill": round(fill, 6),
                       "commission": round(fee, 2), "at_floor": abs(n) * fill * rate < costs.minimum,
                       "cost": fee, "slip": abs(n) * abs(fill - price)})
    return cash, orders, blocked


def book(days: list[str], assets: dict, capital: int, weights: dict, costs: Costs, frequency: str,
         key: list, writer) -> dict:
    """Independent variable-principal ledger, checked against the unchanged registered simulator."""
    cash = equity = float(capital)
    positions = dict.fromkeys(weights, 0)
    closes = {s: assets[s]["bars"][days[0]][1] for s in weights}
    pending, orders, blocked = [], [], []
    income = commission = slippage = cash_share = bond_share = 0.0
    no_bonds = 0
    values = [(days[0], equity)]
    for i, day in enumerate(days[1:], 1):
        prior = days[i - 1]
        if ETF in positions and day == SPLIT_DAY:
            positions[ETF] *= 2
            closes[ETF] /= 2
        for symbol, quantity in positions.items():
            dividend = assets[symbol]["dividends"].get(day)
            if dividend and quantity:
                per_share, due = dividend
                payout = round(per_share * quantity, 2)
                pending.append((due, payout))
                income += payout
        cash += sum(payout for due, payout in pending if due <= day)
        pending = [(due, payout) for due, payout in pending if due > day]
        first_month_day = prior[:7] != day[:7]
        if i == 1 or (first_month_day and (frequency == "monthly" or day[5:7] in ("01", "04", "07", "10"))):
            cash, trades, skips = rebalance(day, equity, closes, cash, positions, weights, costs, assets)
            blocked.extend(skips)
            if trades:
                commission += sum(t["cost"] for t in trades)
                slippage += sum(t["slip"] for t in trades)
                orders.append({"signal": prior, "date": day, "trades": trades, "cash": round(cash, 2)})
        for symbol in positions:
            if day in assets[symbol]["bars"]:
                closes[symbol] = assets[symbol]["bars"][day][1]
            else:
                require(symbol == ETF and day == SPLIT_DAY, "未知停牌，不得沿用前收")
        receivable = sum(v for _, v in pending)
        bond_value = positions[BONDS] * closes[BONDS]
        equity = cash + receivable + sum(n * closes[s] for s, n in positions.items())
        values.append((day, equity))
        cash_share += cash / equity
        bond_share += bond_value / equity
        no_bonds += positions[BONDS] == 0
        writer.writerow([*key, day, round(equity, 4), round(cash, 4), round(receivable, 2),
                         *(positions.get(s, 0) for s in ALTERNATIVE), round(100 * bond_value / equity, 6)])
    sessions = len(days) - 1
    return {**_metrics(values), "start": days[1], "end": days[-1], "sessions": sessions,
            "executions": orders, "trades": sum(len(o["trades"]) for o in orders), "blocked": blocked,
            "positions": positions, "cash": round(cash, 2), "receivable": round(receivable, 2),
            "commission": round(commission, 2), "slippage": round(slippage, 2), "dividends": round(income, 2),
            "curve": [[d, round(v / capital, 10)] for d, v in values],
            "cash_pct": round(100 * cash_share / sessions, 4), "bond_pct": round(100 * bond_share / sessions, 4),
            "no_bonds": no_bonds}


def check_baseline(run: dict, reference: dict, prior: dict) -> None:
    for field in ("annual_pct", "return_pct", "drawdown_pct", "ending_value", "commission", "slippage", "trades"):
        require(run[field] == reference[field] == prior[field], "月度模拟与冻结对照不一致 " + field)
    require(run["blocked"] == reference["blocked"] and len(run["curve"]) == len(reference["curve"]),
            "停牌处理或天数偏差")
    for (d, v), (date, value) in zip(run["curve"], reference["curve"], strict=True):
        require(d == date and abs(v - value) < 0.0000000501, f"{d} 参考净值偏差")
    for a, b in zip(run["executions"], reference["executions"], strict=True):
        require(all(a[k] == b[k] for k in ("signal", "date", "cash")), "日期或调仓后资金偏差")
        for order, target in zip(a["trades"], b["trades"], strict=True):
            require(all(order[k] == v for k, v in target.items()), f"{a['date']} 交易流水不一致")


def statistics(run: dict, fields: dict, key: list, output: list) -> dict:
    ratios, floors = [], 0
    for order in run["executions"]:
        day = order["date"]
        for trade in order["trades"]:
            s, n, price = trade["symbol"], trade["units"], trade["open"]
            amount = fields[s]["east"][day][2]
            ratio = abs(n) * price / amount * 100
            floors += trade["at_floor"]
            ratios.append((ratio, day, s))
            output.append([*key, order["signal"], day, s, n, price, trade["fill"], trade["commission"],
                           int(trade["at_floor"]), order["cash"], amount, round(ratio, 8)])
    highest, when, symbol = max(ratios)
    return {**{k: run[k] for k in ("annual_pct", "return_pct", "drawdown_pct", "ending_value", "commission",
                                   "slippage", "trades", "cash_pct", "bond_pct", "no_bonds")},
            "ytd_pct": run["yearly"].get("2026"), "floor_trades": floors,
            "participation_pct": round(highest, 6), "day": when, "fund": symbol,
            "above_one": sum(r > 1 for r, *_ in ratios), "above_five": sum(r > 5 for r, *_ in ratios)}


def criteria(periods: dict) -> dict:
    counts = dict.fromkeys(("total", "annual", "drawdown", "cost", "passed"), 0)
    for period in ("validation", "full"):
        for cost in CHARGES:
            for portfolio in periods[period][cost].values():
                for side in MIXES:
                    a, b = (portfolio[frequency][side] for frequency in FREQUENCIES)
                    annual = b["annual_pct"] > a["annual_pct"]
                    risk = b["drawdown_pct"] >= a["drawdown_pct"]
                    cheaper = b["commission"] + b["slippage"] < a["commission"] + a["slippage"]
                    counts["total"] += 1
                    counts["annual"] += annual
                    counts["drawdown"] += risk
                    counts["cost"] += cheaper
                    counts["passed"] += annual and risk and cheaper
    return counts


def collect(source: dict, raw: dict, output: Path) -> dict:
    raw = truncate(raw, CUT)
    prior = _frozen_comparison(raw)
    require(prior and source["base_hash"] == raw["hash"], "需同一版本的长期研究与跨市场对照")
    panel = Panel(raw)
    assets, quality = validate(source, panel)
    checks = {"books": 0, "trades": 0, "days": 0, "controls": 0, "max_nav_error": 0.0}
    report = {"through": CUT, "protocol": PROTOCOL, "archive_hash": PRICE_HASH, "base_hash": raw["hash"],
              "periods": {}, "quality": quality, "checks": checks, "principals": PRINCIPALS}
    summary = [[*HEADER, "建仓日", "末日", "扣费年化(%)", "最大回撤(%)", "累计(%)", "2026年内(%)",
                "期末资产(元)", "佣金(元)", "滑点(元)", "成交笔数", "适用最低佣金笔数", "日均现金占比(%)",
                "日均国债占比(%)", "未持有国债天数", "交易日数", "最大成交占比(%)", "最大占比日", "对应基金",
                "超过1%笔数", "超过5%笔数"]]
    trades = [[*HEADER, "前收日", "开盘日", "基金", "份额变化", "开盘价", "含滑点价格", "佣金(元)",
               "适用最低佣金", "调仓后现金(元)", "当日成交额(元)", "占当日成交额(%)"]]
    daily = BytesIO()
    with gzip.GzipFile(fileobj=daily, mode="wb", mtime=0, compresslevel=6) as stream, \
            TextIOWrapper(stream, encoding="utf-8-sig", newline="") as text:
        writer = csv.writer(text)
        writer.writerow([*HEADER, "收盘日", "资产(元)", "可用现金(元)", "应收(元)",
                         *(s + "份额" for s in ALTERNATIVE), "国债市值占比(%)"])
        for period, (first, stop) in PERIODS.items():
            begin = bisect_left(panel.days, first)
            end = bisect_left(panel.days, stop) if stop else len(panel.days)
            days = panel.days[begin - 1:end]
            block = report["periods"][period] = {"start": days[1], "end": days[-1], "sessions": len(days) - 1}
            for charge, fees in CHARGES.items():
                results = block[charge] = {}
                for capital in PRINCIPALS:
                    for freq, label in FREQUENCIES.items():
                        pair = results.setdefault(str(capital), {})[freq] = {}
                        for side, (weights, name) in MIXES.items():
                            data = {s: assets[s] for s in weights}
                            key = [PERIOD_LABELS[period], COST_LABELS[charge], capital, name, label]
                            run = book(days, data, capital, weights, fees, freq, key, writer)
                            if capital == CAPITAL and freq == "monthly":
                                control = simulate(panel.days, data, period, fees, weights)
                                check_baseline(run, control, prior["periods"][period][charge][side])
                                checks["controls"] += 1
                            audit = reconcile(data, run, capital, **asdict(fees))
                            checks["books"] += 1
                            checks["days"] += audit["days"]
                            checks["trades"] += audit["trades"]
                            checks["max_nav_error"] = max(checks["max_nav_error"], audit["max_nav_rounding_yuan"])
                            row = pair[side] = statistics(run, source["symbols"], key, trades)
                            summary.append([*key, days[1], days[-1], row["annual_pct"], row["drawdown_pct"],
                                            row["return_pct"], row["ytd_pct"], row["ending_value"],
                                            row["commission"], row["slippage"], row["trades"], row["floor_trades"],
                                            row["cash_pct"], row["bond_pct"], row["no_bonds"], run["sessions"],
                                            row["participation_pct"], row["day"], row["fund"],
                                            row["above_one"], row["above_five"]])
    report["criteria"] = criteria(report["periods"])
    output.mkdir(parents=True, exist_ok=False)
    write_csv(output / "summary.csv", summary)
    write_csv(output / "trades.csv", trades)
    write_exclusive(output / "daily.csv.gz", daily.getvalue())
    write_exclusive(output / "capital.json", (json.dumps(report, ensure_ascii=False, sort_keys=True,
                                                          separators=(",", ":"), allow_nan=False) + "\n").encode())
    return report


async def main() -> None:
    parser = argparse.ArgumentParser(description="复核本金、整手、成交额与季度调仓的影响")
    parser.add_argument("--prices", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    _, source = load_archive(args.prices, PRICE_HASH, require_pin=True, limit=8 * 1024 * 1024)
    try:
        raw = await read_dataset(DATA_KEY)
    finally:
        await engine.dispose()
    require(raw and raw["end"] >= CUT, "需要完整长期研究数据")
    report = collect(source, raw, args.output)
    print(json.dumps({key: report[key] for key in ("quality", "checks", "criteria")}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
