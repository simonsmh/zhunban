"""Reproduce a fixed, ex-post check of the execution time and dated premium notices.

The registered simulator stays immutable. A price column holds the real close instead of
the open only for the delayed-fill check. Sizing and rebalancing still use prior closes.
"""
from __future__ import annotations

import argparse
import asyncio
from bisect import bisect_left
from dataclasses import asdict
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re

from app.archive_io import load_archive, write_csv, write_exclusive
from app.audit_research import reconcile, require, truncate
from app.db.datasets import read_dataset
from app.db.session import engine
from app.engine.annual import CAPITAL, PERIODS, Costs, Panel, _frozen_comparison, replay
from app.engine.fixed import ALTERNATIVE, BASE, ETF, HALT, SPLIT_DAY, simulate
from app.services.research import DATA_KEY
from app.study_diversification import CHARGES, CUT, validate

PROTOCOL = "7212c7e5bbb2296e00feff1414b3b87d8275ce4e979e27878ed061dc818385a3"
METHODS = {"base": "原均衡", "cross": "跨市场", "guard": "跨市场·警示后暂停新增"}
TIMES = {"open": "开盘", "close": "收盘"}
COST_LABELS = {"standard": "常规", "stress": "压力"}
PERIOD_LABELS = {"validation": "2023年起", "development": "2017–2022年", "early": "2014–2016年",
                 "since2017": "2017年起", "full": "全区间"}


def calendar(days: list[str], notices: list, windows: list) -> dict:
    """Only dated disclosures strictly earlier than the previous trading date."""
    records = sorted(notices)
    require(len({r[2] for r in records}) == len(records), "公告标识重复")
    for stamp, title, notice in records:
        require(stamp == date.fromisoformat(stamp).isoformat() and stamp <= CUT
                and "博时标普500交易型" in title and "溢价" in title
                and re.fullmatch(r"AN[0-9]{18}", notice), "警示目录不符")
    schedule = {}
    start = PERIODS["full"][0]
    for i, day in enumerate(days):
        if day < start or days[i - 1][:7] == day[:7]:
            continue
        require(i >= 6, "警示观察期不足")
        begin, stop = days[i - 6], days[i - 1]
        applicable = [r for r in records if begin <= r[0] < stop]
        schedule[day] = applicable
        windows.append([day, begin, stop, len(applicable), int(day == HALT),
                        " ".join(sorted({r[0] for r in applicable})), " ".join(r[2] for r in applicable)])
    return schedule


def reference(data: dict, timing: str) -> dict:
    if timing == "open":
        return data
    require(timing == "close", "执行时点不可用")
    return {s: {**asset, "bars": {d: (r[1], r[1]) for d, r in asset["bars"].items()}}
            for s, asset in data.items()}


def limited(days: list[str], assets: dict, period: str, costs: Costs, schedule: dict,
            halts: frozenset, original: dict) -> tuple[dict, dict]:
    """Apply the first affected buy, then recalculate later quantities before the next decision."""
    run = original
    skipped = {}
    while True:
        buy = next(((e["date"], t["units"]) for e in run["executions"] if schedule[e["date"]]
                    for t in e["trades"] if t["symbol"] == ETF and t["units"] > 0), None)
        if buy is None:
            break
        day, units = buy
        require((ETF, day) not in halts and (not skipped or day > max(skipped)), "受限交易顺序错误")
        skipped[day] = units
        halts = halts | {(ETF, day)}
        updated = simulate(days, assets, period, costs, ALTERNATIVE, auction_halts=halts)
        # Changing this event must not change any earlier position, expense or price.
        earlier = bisect_left([r[0] for r in run["curve"]], day)
        require(updated["curve"][:earlier] == run["curve"][:earlier]
                and [e for e in updated["executions"] if e["date"] < day]
                == [e for e in run["executions"] if e["date"] < day], "拦截改变了此前账本")
        run = updated
    for event in run["blocked"]:
        day = event["date"]
        require(day == HALT or (day in skipped and 0 < skipped[day] <= event["units"]),
                "不得因警示阻止减持")
    require(set(skipped) <= {e["date"] for e in run["blocked"]}, "漏记已拦截交易")
    return run, skipped


def export_ledger(run: dict, key: list, schedule: dict, skipped: dict, books: dict, data: dict, timing: str) -> None:
    changes = {}
    for order in run["executions"]:
        day = order["date"]
        for trade in order["trades"]:
            symbol, n = trade["symbol"], trade["units"]
            index = 0 if timing == "open" else 1
            require(trade["open"] == data[symbol]["bars"][day][index], "成交参照价非当日真实价格")
            if symbol == ETF:
                require(day != SPLIT_DAY and (day != HALT or timing == "close"), "停牌时不可成交")
                if key[-1] == METHODS["guard"]:
                    require(n < 0 or not schedule[day], "警示窗口内增加了持仓")
                changes[day] = n
            books["trades"].append([*key, order["signal"], day, symbol, n, trade["open"],
                                    trade["fill"], trade["commission"], order["cash"]])
    shares = 0
    for day, value in run["curve"]:
        if day == SPLIT_DAY:
            shares *= 2
        shares += changes.get(day, 0)
        books["daily"].append([*key, day, value, shares, changes.get(day, 0), skipped.get(day, 0)])
    require(shares == run["positions"].get(ETF, 0), "513500 份额不符")


def results(periods: dict) -> dict:
    timing = []
    protection = []
    for period in ("development", "validation", "full"):
        for cost in CHARGES:
            for time in TIMES:
                block = periods[period][cost][time]
                cross, base, guard = (block[k] for k in ("cross", "base", "guard"))
                if time == "close":
                    timing.append(cross["annual_pct"] > base["annual_pct"])
                    if period != "development":
                        timing.append(cross["drawdown_pct"] >= base["drawdown_pct"])
                if period != "development":
                    protection.append((guard["drawdown_pct"] - cross["drawdown_pct"],
                                       guard["annual_pct"] - cross["annual_pct"]))
    return {"delay": all(timing), "delay_met": sum(timing), "delay_checks": len(timing),
            "warning": all(d >= 0 and a >= -.50000001 for d, a in protection) and any(d > 0 for d, _ in protection),
            "warning_met": sum(d >= 0 and a >= -.50000001 for d, a in protection),
            "warning_checks": len(protection), "reduced_drawdown": sum(d > 0 for d, _ in protection)}


def collect(archive: dict, raw: dict, output: Path, pin: str) -> dict:
    raw = truncate(raw, CUT)
    original = _frozen_comparison(raw)
    require(original and archive["base_hash"] == raw["hash"] and original["archive_hash"] == pin,
            "缺少相同的六只 ETF 基线及 513500 价格包")
    panel = Panel(raw)
    quality = validate(panel, archive)
    header = ["研究区间", "费用", "时点", "组合"]
    books = {
        "summary": [[*header, "起始日", "截止日", "扣费年化(%)", "最大回撤(%)", "累计收益(%)", "2026年内(%)",
                     "佣金(元)", "滑点(元)", "笔数", "期末资产(元)", "期末513500份额", "市场警示窗口数",
                     "模拟暂停新增次数", "当时可新增的份额合计", "开盘停牌日数"]],
        "trades": [[*header, "前收日", "交易日", "基金", "份额变化", "执行参照价", "含滑点价", "佣金(元)", "调仓后现金(元)"]],
        "daily": [[*header, "日期", "组合单位净值", "513500持有份额", "513500交易份额", "受警示暂停新增份额"]],
        "windows": [["调仓日", "检索开始(含)", "检索结束(不含)", "警示份数", "开盘停牌", "警示日期", "公告编号"]],
        "notices": [["日期", "标题", "公告编号", "原文"]] + [
            [d, t, c, f"https://pdf.dfcfw.com/pdf/H2_{c}_1.pdf"] for d, t, c in sorted(archive["notices"])],
    }
    schedule = calendar(panel.days, archive["notices"], books["windows"])
    require(quality["month_starts"] == len(schedule), "调仓日历缺失")
    counts = {"books": 0, "days": 0, "trades": 0, "controls": 0, "max_nav_error": 0.0, "prefixes": 0}
    report = {"through": CUT, "base_hash": raw["hash"], "protocol": PROTOCOL, "archive_hash": pin,
              "notices": len(archive["notices"]), "notice_days": quality["premium_notice_days"],
              "checks": counts, "periods": {}}
    prices = {s: panel.assets[s] for s in BASE}
    prices[ETF] = {"bars": {d: row[:2] for d, row in archive["em"].items()}, "dividends": {},
                   "splits": {"2022-03-28": 2}}
    for period in PERIODS:
        prior = original["periods"][period]
        begin, end = prior["start"], prior["end"]
        alerts = [d for d, records in schedule.items() if begin <= d <= end and records]
        block = {"start": begin, "end": end, "warnings": len(alerts),
                 "months": sum(begin <= d <= end for d in schedule)}
        report["periods"][period] = block
        for charge, costs in CHARGES.items():
            block[charge] = {}
            for timing in TIMES:
                scope = block[charge][timing] = {}
                data = reference(prices, timing)
                halts = frozenset({(ETF, SPLIT_DAY), (ETF, HALT)} if timing == "open" else {(ETF, SPLIT_DAY)})
                runs = {}
                for method in METHODS:
                    mix = BASE if method == "base" else ALTERNATIVE
                    assets = {s: data[s] for s in mix}
                    skipped = {}
                    if method == "guard":
                        run, skipped = limited(panel.days, assets, period, costs, schedule, halts, runs["cross"])
                        counts["prefixes"] += len(skipped)
                    else:
                        run = simulate(panel.days, assets, period, costs, mix, auction_halts=halts)
                    runs[method] = run
                    if timing == "open" and method != "guard":
                        if method == "base":
                            control = replay(panel, "balanced", period, costs=costs)
                            require(all(run[k] == control[k] for k in run if k != "blocked"), "原均衡不一致")
                        source = prior[charge][method]
                        require(all(run[k] == source[k] for k in ("annual_pct", "return_pct", "drawdown_pct",
                                "ending_value", "trades", "commission", "slippage"))
                                and run["yearly"].get("2026") == source["ytd_pct"]
                                and sum(r["units"] for r in run["blocked"]) == source["blocked_units"], "开盘复核未通过")
                        counts["controls"] += 1
                    check = reconcile(assets, run, int(CAPITAL), **asdict(costs))
                    counts["books"] += 1
                    counts["days"] += check["days"]
                    counts["trades"] += check["trades"]
                    counts["max_nav_error"] = max(counts["max_nav_error"], check["max_nav_rounding_yuan"])
                    key = [PERIOD_LABELS[period], COST_LABELS[charge], TIMES[timing], METHODS[method]]
                    export_ledger(run, key, schedule, skipped, books, prices, timing)
                    fields = {k: run[k] for k in ("annual_pct", "drawdown_pct", "return_pct", "ending_value",
                                                 "commission", "slippage", "trades")}
                    fields.update(ytd_pct=run["yearly"].get("2026"), skips=len(skipped),
                                  skipped_units=sum(skipped.values()), units=run["positions"].get(ETF, 0),
                                  halts=int(method != "base" and timing == "open" and begin <= HALT <= end))
                    scope[method] = fields
                    books["summary"].append([*key, begin, end, run["annual_pct"], run["drawdown_pct"],
                                             run["return_pct"], fields["ytd_pct"], run["commission"], run["slippage"],
                                             run["trades"], run["ending_value"], fields["units"], len(alerts),
                                             fields["skips"], fields["skipped_units"], fields["halts"]])
    report["criteria"] = results(report["periods"])
    output.mkdir(parents=True, exist_ok=False)
    for name, table in books.items():
        write_csv(output / f"{name}.csv", table)
    write_exclusive(output / "execution.json", (json.dumps(report, ensure_ascii=False, sort_keys=True,
                                                            indent=2, allow_nan=False) + "\n").encode())
    return report


async def main() -> None:
    parser = argparse.ArgumentParser(description="用固定 513500 归档复核执行时点和历史风险提示")
    parser.add_argument("--prices", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    _, archive = load_archive(args.prices, args.sha256, require_pin=True, limit=8 * 1024 * 1024)
    try:
        raw = await read_dataset(DATA_KEY)
    finally:
        await engine.dispose()
    require(raw and raw["end"] >= CUT, "需要完整的长期行情归档")
    study = collect(archive, raw, args.output, args.sha256.lower())
    print(json.dumps({k: study[k] for k in ("checks", "criteria")}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
