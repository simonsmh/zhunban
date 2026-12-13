"""Reproduce a frozen four-ETF comparison without changing the registered universe.

Only executable market prices enter the replay. Announced auction halts and unit changes
are separate from closing valuations. Fund NAV is a diagnostic, never a trading signal.
"""
from __future__ import annotations

import argparse
import asyncio
from bisect import bisect_left
from copy import copy
from dataclasses import asdict
from hashlib import sha256
import json
import math
from pathlib import Path
from statistics import median

from app.archive_io import load_archive, write_csv, write_exclusive
from app.audit_research import reconcile, require, truncate
from app.db.datasets import read_dataset
from app.db.session import engine
from app.engine.annual import CAPITAL, PERIODS, Costs, Panel, replay
from app.engine.fixed import ALTERNATIVE, BASE, ETF, HALT, SPLIT_DAY, simulate
from app.services.research import DATA_KEY
from app.engine.entries import HORIZONS
from app.services.research_data import START

CUT = "2026-12-11"
PRIOR = "2014-08-29"
PLAN = "552f6040b183991ad5dd9bbf0b4c3d43f6d5c762116b2714e9dce63dad0d10db"
SOURCES = {"em": "东方财富", "qq": "腾讯", "sina": "新浪"}
CHARGES = {"standard": Costs(), "stress": Costs(5, 10)}


def validate(panel: Panel, archive: dict) -> dict:
    days = panel.days[bisect_left(panel.days, PRIOR):]
    require(days[0] == PRIOR and days[-1] == CUT, "本次研究的交易日范围不符")
    expected = set(days) - {SPLIT_DAY}
    require(archive["actions"] == {"splits": {SPLIT_DAY: 2}, "dividends": {}}, "分红或份额拆分有变")
    require(all(set(panel.assets[s]["bars"]) >= set(days) and not panel.assets[s]["splits"] for s in BASE),
            "原有三只基金出现缺口或折算")
    for source in SOURCES:
        bars = archive[source]
        require(set(bars) == expected, f"{source} 交易日不齐")
        last = None
        for d, arr in sorted(bars.items()):
            require(len(arr) == (3 if source == "em" else 2) and all(x > 0 and math.isfinite(x) for x in arr),
                    f"{source} {d} 无效量价")
            if last:
                if d == "2022-03-30":
                    last /= 2
                require(all(.75 < price / last < 1.25 for price in arr[:2]), f"{d} 涨跌异常")
            last = arr[1]
    em = archive["em"]
    feed, recent = archive["recent"]
    require(feed == "同花顺扶摇" and CUT in recent and all(em[d][:2] == r[:2] for d, r in recent.items()),
            "同花顺近期价格未核对")
    mismatch = [d for d in sorted(em) if not em[d][:2] == archive["sina"][d] == archive["qq"][d]]
    warning = {d for d, title, _ in archive["notices"] if "溢价" in title}
    halted = {d for d, title, _ in archive["notices"] if "停复牌" in title}
    schedule = {d for prior, d in zip(days, days[1:]) if prior[:7] != d[:7]}
    require(schedule & halted == {HALT}, "月初停复牌公告有变，需核实复牌时刻")
    return {"bars": len(em), "recent": len(recent), "different_days": mismatch,
            "premium_notice_days": len(warning), "halt_notice_days": len(halted),
            "month_starts": len(schedule), "monthly_warnings": len(warning & schedule),
            "skip": HALT, "split": SPLIT_DAY}


def basis(archive: dict, run: dict, output: list) -> dict:
    # A dated unit NAV is published later, often after the US close. It is NOT an auction IOPV.
    nav, em = archive["nav"], archive["em"]
    dates = sorted(set(nav) & set(em))
    gaps = {}
    for day in sorted(em):
        if day in nav:
            value = nav[day][0]
            require(math.isfinite(value) and value > 0, f"{day} 净值异常")
            gaps[day] = (em[day][1] / value - 1) * 100
        output.append([day, *em[day], *archive["qq"][day], *archive["sina"][day],
                       nav[day][0] if day in nav else None, round(gaps[day], 5) if day in gaps else None])
    latest = dates[-1]
    require(not any(e["date"] > latest for e in run["executions"]), "最近净值日后发生交易，需重算对应用量")
    units = run["positions"][ETF]
    value = dict(run["curve"])[latest] * CAPITAL
    gap = units * (em[latest][1] - nav[latest][0])
    return {"matched": len(gaps), "missing": len(em) - len(gaps), "median_pct": round(median(gaps.values()), 4),
            "above_5": sum(x >= 5 for x in gaps.values()), "above_10": sum(x >= 10 for x in gaps.values()),
            "latest": latest, "close": em[latest][1], "unit_value": nav[latest][0], "gap_pct": round(gaps[latest], 4),
            "full_units": units, "value_gap": round(gap, 2), "portfolio_pct": round(100 * gap / value, 4)}


def entry_check(panel: Panel, assets: dict, output: list) -> dict:
    """Post-study checks only. Each month starts with new cash and identical commissions."""
    days = panel.days
    starts = [i for i in range(bisect_left(days, START), len(days)) if days[i-1][:7] != days[i][:7]]
    results = {p: {} for p in PERIODS}
    for horizon in HORIZONS:
        rows = []
        for start, end in zip(starts, starts[horizon:]):
            sample = copy(panel)
            sample.days = days[:end]
            control = replay(sample, "balanced", "full", first_session=days[start])
            trial = simulate(sample.days, assets, "full", Costs(), ALTERNATIVE, first=days[start])
            reconcile(assets, trial, int(CAPITAL))
            excess = round(trial["return_pct"] - control["return_pct"], 4)
            rows.append((days[start], days[end - 1], excess, trial["return_pct"]))
            output.append([horizon, days[start], days[end - 1], control["return_pct"], trial["return_pct"],
                           excess, control["drawdown_pct"], trial["drawdown_pct"]])
        for p, (begin, stop) in PERIODS.items():
            sample_rows = [row for row in rows if begin <= row[0] and (not stop or row[1] < stop)]
            if sample_rows:
                changes = [row[2] for row in sample_rows]
                worst = min(sample_rows, key=lambda r: r[2])
                results[p][str(horizon)] = {
                    "count": len(changes), "wins": sum(d > 0 for d in changes),
                    "losses": sum(row[3] < 0 for row in sample_rows),
                    "median_points": round(median(changes), 4), "worst_points": worst[2],
                    "worst_start": worst[0], "worst_end": worst[1],
                }
    return results


def collect(archive: dict, raw: dict, output: Path, pin: str) -> dict:
    require(archive["through"] == CUT <= raw["end"] and archive["symbol"] == ETF
            and archive["schema"] == "zhunban.diversification.v1"
            and sha256(archive["protocol"].encode()).hexdigest() == PLAN, "研究方案或数据范围不一致")
    raw = truncate(raw, CUT)
    require(archive["base_hash"] == raw["hash"], "六只 ETF 基础数据有修订，停止复算")
    panel = Panel(raw)
    result = {"through": CUT, "base_hash": raw["hash"], "archive_hash": pin, "protocol": PLAN,
              "quality": validate(panel, archive), "periods": {}}
    rows = [["区间", "开始日", "截止日", "组合", "513500价格来源", "每边费用", "年化(%)", "最大回撤(%)",
             "累计(%)", "期末资产(元)", "佣金(元)", "滑点(元)", "分红(元)", "交易笔数", "2026年内(%)",
             "账面误差上限(元)", "513500最高占当日成交额(%)", "最高占比日", "开盘停牌未执行目标差(份)"]]
    log = [["区间", "费用", "组合", "前收日", "开盘日", "基金", "份额变化", "开盘价", "含滑点价",
            "佣金(元)", "调仓后现金(元)", "513500当日成交额(元)", "占当日成交额(%)"]]
    ref = [["日期", "东财开", "东财收", "成交额(元)", "腾讯开", "腾讯收", "新浪开", "新浪收", "同日单位净值", "事后价差(%)"]]
    daily = [["区间", "日期", "均衡单位净值", "跨市场单位净值", "均衡压力费率", "跨市场压力费率"]]
    counts = {"books": 0, "days": 0, "trades": 0, "controls": 0, "rounding_yuan": 0.0}
    base_assets = {s: panel.assets[s] for s in BASE}
    alternatives = {source: {**base_assets, ETF: {"bars": {d: v[:2] for d, v in archive[source].items()},
        "dividends": {}, "splits": {"2022-03-28": 2}}} for source in SOURCES}
    for period in PERIODS:
        block, paths = {}, []
        for scenario, costs in CHARGES.items():
            label = "基准费用" if scenario == "standard" else "压力费用"
            block[scenario] = {}
            for source, assets in {"base": base_assets, **alternatives}.items():
                mix = BASE if source == "base" else ALTERNATIVE
                name = "股债金均衡" if source == "base" else "跨市场分散"
                run = simulate(panel.days, assets, period, costs, mix)
                if source == "base":
                    control = replay(panel, "balanced", period, costs=costs)
                    for key in run.keys() - {"blocked"}:
                        require(control[key] == run[key], f"{period} 对照组 {key} 不一致")
                    counts["controls"] += 1
                check = reconcile(assets, run, int(CAPITAL), **asdict(costs))
                counts["books"] += 1
                counts["days"] += check["days"]
                counts["trades"] += check["trades"]
                counts["rounding_yuan"] = max(check["max_nav_rounding_yuan"], counts["rounding_yuan"])
                participation = []
                for entry in run["executions"]:
                    day = entry["date"]
                    for tr in entry["trades"]:
                        amount = ratio = None
                        if tr["symbol"] == ETF:
                            require(day != HALT, "停牌时段存在成交")
                            amount = archive["em"][day][2]
                            ratio = round(100 * abs(tr["units"]) * tr["open"] / amount, 6)
                            participation.append((ratio, day))
                        if source in {"base", "em"}:
                            log.append([period, label, name, entry["signal"], day, tr["symbol"], tr["units"],
                                        tr["open"], tr["fill"], tr["commission"], entry["cash"], amount, ratio])
                top = max(participation, default=(None, None))
                skip = sum(t["units"] for t in run["blocked"])
                rows.append([period, run["start"], run["end"], name, SOURCES.get(source, "无"), label,
                             run["annual_pct"], run["drawdown_pct"], run["return_pct"], run["ending_value"],
                             run["commission"], run["slippage"], run["dividends"], run["trades"],
                             run["yearly"].get("2026"), check["max_nav_rounding_yuan"], *top, skip])
                if source in {"base", "em"}:
                    paths.append(run["curve"])
                    block[scenario]["base" if source == "base" else "cross"] = {
                        k: run[k] for k in ("annual_pct", "drawdown_pct", "return_pct", "commission", "slippage",
                                            "ending_value", "trades")
                    } | {"ytd_pct": run["yearly"].get("2026"), "blocked_units": skip,
                         "max_participation_pct": top[0], "max_participation_day": top[1]}
                    if source == "em" and period == "full" and scenario == "standard":
                        result["basis"] = basis(archive, run, ref)
        for points in zip(*paths, strict=True):
            require(len({p[0] for p in points}) == 1, "净值日期不同步")
            daily.append([period, points[0][0], *(p[1] for p in points)])
        block.update(start=run["start"], end=run["end"], sessions=run["sessions"])
        result["periods"][period] = block
    windows = [["月数", "建仓日", "期末", "均衡累计(%)", "跨市场累计(%)", "相对均衡(百分点)", "均衡回撤(%)", "跨市场回撤(%)"]]
    entries = entry_check(panel, alternatives["em"], windows)
    for period, intervals in entries.items():
        result["periods"][period]["entries"] = intervals
    result["checks"] = counts
    gates = {}
    for period in ("development", "validation", "full"):
        block = result["periods"][period]
        for scenario in CHARGES:
            pair = block[scenario]
            gates[f"{period}_{scenario}_annual"] = pair["cross"]["annual_pct"] > pair["base"]["annual_pct"]
        if period != "development":
            pair = block["standard"]
            gates[f"{period}_drawdown"] = pair["cross"]["drawdown_pct"] >= pair["base"]["drawdown_pct"]
    result["conditions"] = gates
    result["passed"] = all(gates.values())
    output.mkdir(parents=True, exist_ok=False)
    for filename, contents in (("summary", rows), ("executions", log), ("quotes", ref), ("curves", daily), ("entries", windows)):
        write_csv(output / f"{filename}.csv", contents)
    serialized = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True) + "\n"
    write_exclusive(output / "diversification.json", serialized.encode())
    write_exclusive(output / "protocol.md", archive["protocol"].encode())
    return result


async def main() -> None:
    parser = argparse.ArgumentParser(description="复算冻结的跨市场分散对照及交易可行性")
    parser.add_argument("--prices", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--output", type=Path, required=True, help="新建输出目录，已有文件不覆盖")
    args = parser.parse_args()
    _, archive = load_archive(args.prices, args.sha256, require_pin=True, limit=8 * 1024 * 1024)
    try:
        raw = await read_dataset(DATA_KEY)
    finally:
        await engine.dispose()
    require(bool(raw), "请先导入匹配的六只 ETF 归档")
    report = collect(archive, raw, args.output, args.sha256.lower())
    print(json.dumps({"checks": report["checks"], "passed": report["passed"]}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
