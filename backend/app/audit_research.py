"""Read-only reconciliation of real archived prices, trade logs and daily research NAVs.

Run with python -m app.audit_research from the same environment as the server.
No sample portfolios, writes, synthetic ticks or broker traffic.
"""
from __future__ import annotations

import argparse
import asyncio
from copy import copy
from datetime import date, datetime, time
from decimal import Decimal as D, ROUND_CEILING
import json
from typing import Any

import httpx

from app.db.datasets import read_dataset
from app.engine import paired
from app.engine.annual import CAPITAL, STRATEGIES, Panel, replay, research_report
from app.engine.fixed import BASE, ETF
from app.engine.forward import advance_tracker, check_plans
from app.services.fuyao import SHANGHAI
from app.services import opening_check
from app.services.research import DATA_KEY, PLAN_KEY, TRACK_KEY
from app.services.research_data import data_digest

CENT = D("0.01")


def require(ok: bool, failure: str) -> None:
    if not ok:
        raise ValueError(failure)


def reconcile(assets: dict, run: dict, capital: int, *, commission_bp: float = 2.5,
              slippage_bp: float = 2.5, minimum: float = 5) -> dict:
    """Derive holdings and the cash account independently using decimal amounts and provider opens."""
    days = sorted(d for d in assets["510300.SH"]["bars"] if run["curve"][0][0] <= d <= run["end"])
    orders = {row["date"]: row for row in run["executions"]}
    require(len(orders) == len(run["executions"]) and set(orders) <= set(days[1:]), "调仓日期重复或越界")
    require([d for d, _ in run["curve"]] == days and days[1] == run["start"] and run["curve"][0][1] == 1,
            "净值序列与基准交易日不一致")
    commission = D(str(commission_bp)) / 10000
    friction = D(str(slippage_bp)) / 10000
    cash = initial = D(capital)
    pending: dict[str, D] = {}
    qty = dict.fromkeys(assets, 0)
    closes: dict[str, D] = {}
    total_fees = total_slip = dividends = D(0)
    # A separate per-fund cash book includes receivables from the ex-date.
    account = dict.fromkeys(assets, D(0))
    receipts = account.copy()
    expenses = account.copy()
    intervals = run.get("attribution", {})
    marks = {block[field] for block in intervals.values() for field in ("start_close", "end")}
    snapshots = {days[0]: (initial, account.copy(), receipts.copy(), expenses.copy(), account.copy())}
    peak = initial
    lowest = D(0)
    trading_count = 0
    gap = D(0)
    for i, day in enumerate(days[1:], 1):
        prior = days[i - 1]
        for s, item in assets.items():
            if prior in item["splits"]:
                converted = D(qty[s]) * D(str(item["splits"][prior]))
                if s == "510500.SH" and prior == "2022-08-26":
                    require(item["splits"][prior] == 1.14539, "2022 份额拆分比例不符")
                    qty[s] = int(converted.to_integral_value(rounding=ROUND_CEILING))
                elif s == "510500.SH" and prior == "2015-04-14":
                    require(item["splits"][prior] == 0.28032483, "2015 份额折算比例不符")
                    qty[s] = int(converted)
                elif s == "513500.SH" and prior == "2022-03-28":
                    require(converted == 2 * qty[s] and item["splits"][prior] == 2, "标普 ETF 拆分比例不符")
                    qty[s] *= 2
                    closes[s] /= 2  # No quote on the split day. Keep the prior market value.
                else:
                    raise ValueError(f"未复核的拆分 {s} {prior}")
            if day in item["dividends"]:
                per_unit, due = item["dividends"][day]
                income = (D(str(per_unit)) * qty[s]).quantize(CENT)
                dividends += income
                receipts[s] += income
                account[s] += income
                pending[due] = pending.get(due, D(0)) + income
        for pay in list(pending):
            if pay <= day:
                cash += pending.pop(pay)
        order = orders.get(day)
        if order:
            require(order["signal"] == prior and (i == 1 or prior[:7] != day[:7]), f"{day} 信号与开盘不相邻")
            bought = False
            for tr in order["trades"]:
                s, units = tr["symbol"], tr["units"]
                require(day in assets[s]["bars"] and prior in assets[s]["bars"], f"{s} {day} 无有效前收或开盘")
                require(units != 0 and (units > 0 or not bought), f"{s} {day} 调仓顺序异常")
                if units > 0:
                    require(units % 100 == 0, f"{s} {day} 非整手买入")
                    bought = True
                elif units % 100:
                    require((qty[s] + units) % 100 == 0, f"{s} {day} 零碎份额未一次卖出")
                raw = assets[s]["bars"][day][0]
                require(raw == tr["open"], f"{s} {day} 开盘价不一致")
                opening = D(str(raw))
                executed = opening * (1 + (friction if units > 0 else -friction))
                cost = max(D(str(minimum)), abs(units) * executed * commission)
                require(abs(D(str(tr["fill"])) - executed) <= D("0.00000051"), f"{s} {day} 成交价不一致")
                require(abs(D(str(tr["commission"])) - cost) <= D("0.005001"), f"{s} {day} 佣金不一致")
                total_fees += cost
                total_slip += abs(units * (executed - opening))
                expenses[s] += cost + abs(units * (executed - opening))
                account[s] -= units * executed + cost
                cash -= units * executed + cost
                qty[s] += units
                trading_count += 1
                require(cash >= 0 and qty[s] >= 0, f"{s} {day} 透支或卖空")
            require(abs(D(str(order["cash"])) - cash) <= CENT, f"{day} 现金流水不一致")
        for s, item in assets.items():
            if day in item["bars"]:
                closes[s] = D(str(item["bars"][day][1]))
        value = cash + sum(pending.values()) + sum(closes[s] * units for s, units in qty.items() if units)
        if day in marks:
            values = {s: closes.get(s, D(0)) * n for s, n in qty.items()}
            balance = {s: amount + values[s] for s, amount in account.items()}
            snapshots[day] = (value, balance, receipts.copy(), expenses.copy(), values)
        peak = max(peak, value)
        lowest = min(lowest, value / peak - 1)
        gap = max(gap, abs(value - initial * D(str(run["curve"][i][1]))))
        require(gap <= D("0.01001"), f"{day} 逐日净值差额超过允许的展示精度")
    require(qty == {s: run["positions"].get(s, 0) for s in assets} and trading_count == run["trades"], "份额或笔数不符")
    for field, actual in (("ending_value", value), ("commission", total_fees), ("slippage", total_slip),
                          ("cash", cash), ("receivable", sum(pending.values())), ("dividends", dividends)):
        require(abs(actual - D(str(run[field]))) <= CENT, f"{field} 期末金额不符")
    require(abs(100 * lowest - D(str(run["drawdown_pct"]))) < D("0.000051"), "最大回撤不符")
    elapsed = (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days
    if elapsed >= 365:
        annual = ((value / initial) ** (D("365.2425") / elapsed) - 1) * 100
        require(abs(annual - D(str(run["annual_pct"]))) < D("0.000051"), "年化收益不符")
    else:
        require(run["annual_pct"] is None, "不足一年不应外推年化")
    rows_checked = 0
    for label, summary in intervals.items():
        start_value, opening, old_div, old_cost, old_mv = snapshots[summary["start_close"]]
        final, closing, div, fees, mv = snapshots[summary["end"]]
        expected = {s for s in assets if mv[s] or old_mv[s] or old_cost[s] != fees[s]}
        require(len(summary["rows"]) == len(expected) and {r["symbol"] for r in summary["rows"]} == expected,
                f"{label} 归因成分与持有记录不一致")
        require(abs(start_value - D(str(summary["initial"]))) <= CENT, f"{label} 期初资产不符")
        require(abs(final - start_value - D(str(summary["net"]))) <= CENT, f"{label} 净损益不符")
        require(abs(100 * (final / start_value - 1) - D(str(summary["return_pct"]))) < D("0.000051"),
                f"{label} 区间收益不符")
        require(abs(100 * (1 - sum(mv.values()) / final) - D(str(summary["cash_pct"]))) < D("0.000051"),
                f"{label} 现金及应收比例不符")
        for row in summary["rows"]:
            s = row["symbol"]
            pnl = closing[s] - opening[s]
            income, cost = div[s] - old_div[s], fees[s] - old_cost[s]
            for key, actual in (("price_pnl", pnl - income + cost), ("dividends", income), ("cost", cost),
                                ("net", pnl), ("points", 100 * pnl / start_value), ("weight_pct", 100 * mv[s] / final)):
                tolerance = D("0.000051") if key in ("points", "weight_pct") else CENT
                require(abs(D(str(row[key])) - actual) <= tolerance, f"{label} {s} {key} 归因不符")
            rows_checked += 1
    return {"days": len(days) - 1, "trades": trading_count, "max_nav_rounding_yuan": float(gap),
            "contribution_periods": len(intervals), "contribution_rows": rows_checked}


def audit_paired(data: dict, plans: list[dict], pair: dict) -> dict:
    paired.verify(data, plans, pair)
    checks = {}
    for name, run in pair["runs"].items():
        assets = {s: data["assets"][s] for s in BASE}
        if name == "cross":
            assets[ETF] = {"bars": {d: row[:2] for d, row in pair["bars"].items()}, "dividends": {}, "splits": {}}
        checks[name] = reconcile(assets, run, int(CAPITAL))
    return {"contract": pair["plan"]["hash"], "through": pair["through"], "hash": pair["hash"],
            "sessions": pair["sessions"], "verified_opens": len(pair["openings"]),
            "unconfirmed": sorted(pair["misses"]), "books": checks}


def truncate(data: dict, day: str) -> dict:
    part = {s: {col: {d: v for d, v in records.items() if d <= day} for col, records in entry.items()}
            for s, entry in data["assets"].items()}
    return {"assets": part, "end": day, "hash": data_digest(part)}


def prefix_check(data: dict, report: dict) -> dict:
    # Re-run using only sessions available at each quarter end. The ledger up to then must not change.
    days = [d for d, _ in report["periods"]["full"]["runs"]["benchmark"]["curve"]]
    cutoffs = [x for x, y in zip(days[1:], days[2:]) if x[:7] != y[:7] and x[5:7] in {"03", "06", "09", "12"}]
    checks = 0
    for end in cutoffs:
        panel = Panel(truncate(data, end))
        for period, comparisons in report["periods"].items():
            for rule, original in comparisons["runs"].items():
                if not original["start"] <= end < original["end"]:
                    continue
                restricted = replay(panel, rule, period)
                require(restricted["curve"] == [p for p in original["curve"] if p[0] <= end]
                        and restricted["executions"] == [e for e in original["executions"] if e["date"] <= end],
                        f"{end} {rule} 截断后，历史收益或成交不一致")
                checks += 1
    # Walk the registration logic over existing real sessions in memory only. It must recover the
    # separately funded 2023+ results exactly without ingesting the validation interval in one go.
    validation = report["periods"]["validation"]["runs"]
    rows = validation["benchmark"]["curve"]
    start = rows[0][0]
    def as_close(day: str) -> datetime:
        return datetime.combine(date.fromisoformat(day), time(15), SHANGHAI)
    state = advance_tracker(truncate(data, start), None, as_close(start))
    require(not state["runs"] and state["sessions"] == 0, "登记前有交易")
    checkpoints = sorted({rows[1][0], *[d for d in cutoffs if d > start], rows[-1][0]})
    for day in checkpoints:
        state = advance_tracker(truncate(data, day), state, as_close(day))
        for rule, run in state["runs"].items():
            expected = validation[rule]
            require(run["curve"] == [p for p in expected["curve"] if p[0] <= day] and
                    run["executions"] == [p for p in expected["executions"] if p["date"] <= day],
                    f"{day} {rule} 逐次追加与一次回放不一致")
            if run["sessions"] == 1:
                require(run["annual_pct"] is None, "首日不应计算年化")
    return {"cutoffs": len(cutoffs), "comparisons": checks, "incremental_checkpoints": len(checkpoints),
            "incremental_comparisons": len(checkpoints) * len(STRATEGIES)}


def audit_entries(data: dict, report: dict) -> dict:
    """Re-run each window with an explicit end, including exits and cash moves, independent of later data."""
    source = Panel(data)
    audited = {}
    for horizon, entries in report["entries"]["windows"].items():
        seen = set()
        for entry in entries:
            begin, end = entry["start"], entry["end"]
            dates = [d for d in source.days if d <= end]
            days = [d for d in dates if d >= begin]
            months = {d[:7] for d in days}
            require(len(months) == int(horizon) and len(days) == entry["days"], "入场区间长度不符")
            require(dates[-len(days) - 1][:7] != begin[:7] and source.days[len(dates)][:7] != end[:7],
                    "入场区间未覆盖完整月份")
            require(begin not in seen, "重复入场日")
            seen.add(begin)
            panel = copy(source)
            panel.days = dates
            for rule in STRATEGIES:
                revalued = replay(panel, rule, "full", first_session=begin)
                selected = entry["runs"][rule]
                require(all(abs(revalued[k] - selected[k]) < 0.00015 for k in ("return_pct", "drawdown_pct")),
                        f"{begin} {end} {rule} 独立截止日回放不一致")
        audited[horizon] = len(seen)
    return {"starts": audited, "comparisons": sum(audited.values()) * len(STRATEGIES)}


def audit_allocation(data: dict, report: dict) -> dict:
    """Recompute each selection with every later trading day removed, then reconcile the continuous book."""
    from app.engine.allocation import BASE, GRID, ROLL, _evaluate, train

    grid = report["allocation"]
    panel = Panel(data)
    schedule = {}
    for row in grid["choices"]:
        year = row["year"]
        end = max(d for d in panel.days if d < f"{year}-01-01")
        chosen, prior = train(Panel(truncate(data, end)), year)
        require(row == prior and prior["end"] == end, f"{year} 年使用了不同时点的行情")
        schedule[year] = chosen
    results = []
    for start, period in grid["periods"].items():
        first = int(start)
        require(len(period["runs"]) == len(GRID) + 1, "配置组合不完整")
        for mix in (*GRID, schedule):
            run = _evaluate(panel, mix, first)
            key = ROLL if isinstance(mix, dict) else mix.name
            summary = period["runs"][key]
            require(all(run[k] == v for k, v in summary.items() if k != "stress_annual_pct"), "配置表与流水不同")
            if mix == BASE:
                standard = replay(panel, "balanced", "full", first_session=f"{start}-01-01")
                require(run["curve"] == standard["curve"] and run["executions"] == standard["executions"],
                        "固定基线和股债金均衡执行结果不同")
            if key == ROLL:
                for trade in run["executions"]:
                    require(trade["targets"] == schedule[int(trade["date"][:4])].targets(), "配置目标年份错误")
            results.append(reconcile(data["assets"], run, int(report["capital"])))
    return {"years": len(schedule), "training_comparisons": len(schedule) * len(GRID), "runs": len(results),
            "days": sum(r["days"] for r in results), "trades": sum(r["trades"] for r in results),
            "max_nav_rounding_yuan": max(r["max_nav_rounding_yuan"] for r in results)}


async def audit(url: str | None, prefixes: bool = True) -> dict[str, Any]:
    data = await read_dataset(DATA_KEY)
    if not data:
        raise ValueError("没有已采集的研究数据，请先连接包含真实行情的数据库")
    require(data_digest(data["assets"]) == data["hash"], "归档校验失败")
    if url:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(url.rstrip("/") + "/api/research")
            resp.raise_for_status()
            report = resp.json()["report"]
    else:
        report = research_report(data)
    require(report and report["hash"] == data["hash"] and report["as_of"] == data["end"], "页面数据与归档不同步")
    result = {"as_of": data["end"], "hash": data["hash"], "checked": report["checked"], "periods": {}}
    for period, block in report["periods"].items():
        for rule in STRATEGIES:
            run = block["runs"][rule]
            expected = {"total", *run["yearly"]}
            if run["drawdown_peak"] < run["drawdown_bottom"]:
                expected.add("drawdown")
            if run["high_day"] < run["end"]:
                expected.add("underwater")
            require(set(run.get("attribution", {})) == expected, f"{period} {rule} 归因区间不完整")
        result["periods"][period] = {rule: reconcile(data["assets"], block["runs"][rule], int(report["capital"]))
                                     for rule in STRATEGIES}
    forward = await read_dataset(TRACK_KEY)
    if forward:
        require(data_digest(data["assets"], forward["through"]) == forward["data_hash"], "登记之后原始数据有修订")
        result["forward_sessions"] = forward["sessions"]
        decisions = (await read_dataset(PLAN_KEY) or {}).get("items", [])
        recorded = check_plans(data, forward, decisions)
        if url:
            require(report.get("plans", []) == recorded and report["forward"] == forward, "盘前目标或登记记录不同步")
        result["plans"] = [{"session": row["session"], "hash": row["hash"]} for row in recorded]
        openings = (await read_dataset(opening_check.OPEN_KEY) or {}).get("items", [])
        opening_check.validate(data, decisions, openings)
        if url:
            require(report.get("openings", []) == openings, "开盘核验记录与页面不一致")
        if openings:
            result["openings"] = [{"session": row["session"], "hash": row["hash"]} for row in openings]
        pair = await read_dataset(paired.KEY)
        if pair:
            if url:
                require(pair == report.get("paired"), "跨市场观察页面与归档不一致")
            result["paired"] = audit_paired(data, recorded, pair)
        for run in forward["runs"].values():
            require(run["start"] >= forward["not_before"], "跟踪早于登记日期")
            reconcile(data["assets"], run, int(report["capital"]))
    if prefixes:
        result["truncation"] = prefix_check(data, report)
        result["entries"] = audit_entries(data, report)
        if report.get("allocation"):
            result["allocation"] = audit_allocation(data, report)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="按真实归档核对资金、持仓、费用、回撤和收益")
    parser.add_argument("--url", help="可选，直接校验指定工作台的公开研究报告")
    parser.add_argument("--skip-prefixes", action="store_true", help="只对账，跳过逐季度截断检查")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(audit(args.url, not args.skip_prefixes)), ensure_ascii=False, indent=2))
