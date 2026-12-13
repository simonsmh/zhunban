"""Compare independently issued onshore S&P 500 trackers in the same cash-constrained book.

No optimisation or live selection. All products, entry dates and notice treatment are frozen.
The unit NAV replaces only the *last* mark. It never informs an order or a simulated fill.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
from datetime import date
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from app.archive_io import load_archive, write_csv, write_exclusive
from app.audit_research import reconcile, require, truncate
from app.db.datasets import read_dataset
from app.db.session import engine
from app.engine.annual import CAPITAL, Panel, replay
from app.services.research import DATA_KEY
from app.engine.fixed import ALTERNATIVE, BASE, ETF, simulate
from app.study_diversification import CHARGES, CUT, SOURCES

PLAN = "77b71ea2ff5c5554c74a20ca4593cf808b01e04e375cdb90de108097d6a231ac"
FIRST = "2022-12-30"
MAIN = ("159612.SZ", "159655.SZ", ETF)
LATER = "513650.SH"
FULL_DAYS = {"2025-01-10", "2025-01-24"}
AUCTIONS = frozenset({
    ("159612.SZ", "2025-01-02"), ("159612.SZ", "2025-04-01"), ("159612.SZ", "2025-05-06"),
    ("159612.SZ", "2025-06-03"), ("159612.SZ", "2025-07-01"), (ETF, "2026-12-01"),
})
REFERENCE = "765acb4a9bb3e87f3b24db4d88d67ce9533eacc5837f145d5124af223c5bc03a"


def review(panel: Panel, source: dict) -> tuple[dict, str]:
    assets = source["funds"]
    require(set(assets) == {*MAIN, LATER}, "同指数基金清单有变")
    days = [d for d in panel.days if FIRST <= d <= CUT]
    months = {d for prev, d in zip(days, days[1:]) if d[:7] != prev[:7]}
    surrounding = months | {prev for prev, d in zip(days, days[1:]) if d in months}
    docs = source["issuer_docs"]
    for key, item in docs.items():
        require(re.fullmatch(r"AN[0-9]{18}", key) and re.fullmatch(r"[a-f0-9]{64}", item["sha256"])
                and any(n[0] == item["date"] and n[2] == key for n in assets[item["symbol"]]["notices"]),
                f"{key} 原始公告记录不符")
    actions = {(r["symbol"], r["date"]): r["action"] for r in docs.values()}
    require({k for k, v in actions.items() if v == "全天停牌"} == {("159612.SZ", d) for d in FULL_DAYS}
            and actions["159612.SZ", "2025-01-13"] == "开市复牌"
            and actions[LATER, "2023-04-04"] == "上市", "全天停牌、复牌或上市时间不匹配")
    require({k for k, v in actions.items() if k[1] in months and v == "开市停牌至10:30"} == AUCTIONS,
            "首个交易日的开盘时段停牌情况有变")
    mark = max(set.intersection(*(set(assets[s]["em"]) & set(assets[s]["nav"]) for s in MAIN)))
    summary = {}
    for symbol, group in assets.items():
        profile, em = group["profile"], group["em"]
        require(profile["target"] == "标准普尔500指数" and any(
            (sym, name, result) == (symbol[:6], profile["name"], "较晚上市" if symbol == LATER else "主对照")
            for sym, name, _, result in source["selection"]), "跟踪标的或筛选记录有变")
        first = "2023-04-04" if symbol == LATER else FIRST
        excluded = FULL_DAYS if symbol == "159612.SZ" else set()
        expected = {d for d in days if d >= first} - excluded
        require(group["actions"] == {"splits": {}, "dividends": {}} and
                not any(item[1] for item in group["nav"].values()), f"{symbol} 需要另行处理分红或拆分")
        require(all(set(group[src]) == expected for src in SOURCES), f"{symbol} 多源交易日不一致")
        last = None
        for day in sorted(expected):
            o, close, amount = em[day]
            require(all(math.isfinite(v) and v > 0 for v in (o, close, amount))
                    and [o, close] == group["qq"][day] == group["sina"][day],
                    f"{symbol} {day} 不复权量价核验失败")
            require(not last or all(0.75 < x / last < 1.25 for x in (o, close)), f"{symbol} {day} 异常跳价")
            last = close
        feed, recent = group["recent"]
        require(feed == "同花顺扶摇" and CUT in recent and all(em[d][:2] == b[:2] for d, b in recent.items()),
                f"{symbol} 近期同花顺不复权价格不一致")
        for d, title, key in group["notices"]:
            if d in surrounding and re.search("停复牌|停牌|复牌", title):
                require(key in docs, f"{symbol} {d} 月初前后的公告未核实")
        nav, close = group["nav"][mark][0], em[mark][1]
        basis = group["basis"]
        require(nav > 0 and math.isfinite(nav) and basis == {"day": mark, "close": close, "nav": nav,
                "gap_pct": round(100 * (close / nav - 1), 4)}, f"{symbol} 同花顺净值或收盘价不一致")
        summary[symbol] = {
            "name": profile["name"], "first_quote": first, "bars": len(expected), "recent": len(recent),
            "basis": basis, "premium_days": len({d for d, title, _ in group["notices"] if "溢价" in title}),
            "missed_auctions": sorted(d for s, d in AUCTIONS if s == symbol), "suspensions": sorted(excluded),
        }
    return summary, mark


def mark_to_unit(run: dict, symbol: str, data: dict, mark: str) -> dict:
    """Compare annual rates on the exact same day. Cash, quantities and trades are identical."""
    initial, _ = run["curve"][0]
    elapsed = (date.fromisoformat(mark) - date.fromisoformat(initial)).days
    require(elapsed >= 365 and run["end"] == mark, "同日净值对照时段不足")
    amount = run["ending_value"]
    units = run["positions"].get(symbol, 0)
    exposure = units * (data["em"][mark][1] - data["nav"][mark][0]) if symbol != "base" else 0
    require(amount > 0 and amount > exposure, "期末估值无效")
    return {
        "mark_units": units, "mark_gap": round(exposure, 2), "mark_gap_pct": round(100 * exposure / amount, 4),
        "mark_annual_pct": run["annual_pct"],
        "unit_annual_pct": round((((amount - exposure) / CAPITAL) ** (365.2425 / elapsed) - 1) * 100, 4),
    }


def collect(source: dict, raw: dict, output: Path, pin: str) -> dict:
    require(source["schema"] == "zhunban.replication.v1" and source["through"] == CUT <= raw["end"] and
            sha256(source["protocol"].encode()).hexdigest() == PLAN, "研究方案或时间范围不符")
    raw = truncate(raw, CUT)
    require(raw["hash"] == source["base_hash"], "基础日线有修订，不能复现原对照")
    panel = Panel(raw)
    quality, mark = review(panel, source)
    previous = (Path(__file__).parent / "data/diversification.json").read_bytes()
    require(sha256(previous).hexdigest() == REFERENCE, "前一轮研究摘要不一致")
    controls = json.loads(previous)["periods"]["validation"]
    counts = {"books": 0, "days": 0, "trades": 0, "controls": 0, "max_nav_error": 0.0}
    study = {"through": CUT, "base_hash": raw["hash"], "protocol": PLAN, "archive_hash": pin, "mark": mark,
             "funds": quality, "periods": {}, "checks": counts}
    summary = [["开始", "截至", "费用", "组合或代码", "净年化(%)", "最大回撤(%)", "累计(%)", "2026年内(%)",
                "佣金(元)", "滑点(元)", "交易数", "停牌未执行次数", "最高占当日成交额(%)", "最高占比日",
                "事后估值日", "收盘估值年化(%)", "替换为同日净值年化(%)", "当日持有份额", "估值差额(元)", "占组合(%)"]]
    trades = [["开始", "费用", "组合或代码", "前收日", "执行日", "基金", "份额变化", "开盘价", "成交价", "佣金(元)",
               "成交后现金(元)", "占跨境基金当日成交额(%)"]]
    curves = [["开始", "费用", "组合或代码", "日期", "累计净值"]]
    notices = [["代码", "公告日", "核对事项", "原文", "文件摘要 SHA-256"]]
    for key, item in sorted(source["issuer_docs"].items()):
        notices.append([item["symbol"], item["date"], item["action"],
                        f"https://pdf.dfcfw.com/pdf/H2_{key}_1.pdf", item["sha256"]])
    late = min(d for prev, d in zip(panel.days, panel.days[1:])
               if prev[:7] != d[:7] and prev in source["funds"][LATER]["em"])
    periods = {"main": ("2023-01-03", MAIN), "later": (late, (ETF, LATER))}
    for period, (start, symbols) in periods.items():
        group = {"start": start, "sessions": len([d for d in panel.days if start <= d <= CUT])}
        study["periods"][period] = group
        for scenario, fees in CHARGES.items():
            rows = group[scenario] = {}
            for symbol in ("base", *symbols):
                data = source["funds"].get(symbol)
                assets = {s: panel.assets[s] for s in BASE}
                weights = BASE
                if data:
                    weights = {symbol if k == ETF else k: v for k, v in ALTERNATIVE.items()}
                    assets[symbol] = {"bars": {d: v[:2] for d, v in data["em"].items()}, "dividends": {}, "splits": {}}
                run = simulate(panel.days, assets, "validation", fees, weights, first=start, auction_halts=AUCTIONS)
                at_mark = simulate([d for d in panel.days if d <= mark], assets, "validation", fees, weights,
                                   first=start, auction_halts=AUCTIONS)
                require(at_mark["curve"] == run["curve"][:len(at_mark["curve"])] and
                        at_mark["executions"] == [e for e in run["executions"] if e["date"] <= mark],
                        "估值日截断复算不符")
                if not data:
                    matched = replay(panel, "balanced", "validation", costs=fees, first_session=start)
                    require(all(value == matched[key] for key, value in run.items() if key != "blocked"),
                            "均衡对照账本不符")
                    counts["controls"] += 1
                for sample in (run, at_mark):
                    stats = reconcile(assets, sample, int(CAPITAL), **asdict(fees))
                    counts["books"] += 1
                    counts["days"] += stats["days"]
                    counts["trades"] += stats["trades"]
                    counts["max_nav_error"] = max(counts["max_nav_error"], stats["max_nav_rounding_yuan"])
                participation = []
                for entry in run["executions"]:
                    day = entry["date"]
                    for tr in entry["trades"]:
                        pct = None
                        if tr["symbol"] == symbol:
                            require((symbol, day) not in AUCTIONS, f"{symbol} 停牌时成交")
                            pct = 100 * abs(tr["units"]) * tr["open"] / data["em"][day][2]
                            participation.append((round(pct, 6), day))
                        trades.append([start, scenario, symbol, entry["signal"], day, tr["symbol"], tr["units"],
                                       tr["open"], tr["fill"], tr["commission"], entry["cash"], pct])
                max_pct, peak_day = max(participation, default=(None, None))
                view = {key: run[key] for key in ("annual_pct", "drawdown_pct", "return_pct", "commission", "slippage",
                                                 "trades", "ending_value", "blocked")}
                view.update(ytd_pct=run["yearly"]["2026"], max_participation_pct=max_pct, max_participation_day=peak_day,
                            **mark_to_unit(at_mark, symbol, data or {}, mark))
                rows[symbol] = view
                if period == "main" and symbol in ("base", ETF):
                    original = controls[scenario]["base" if not data else "cross"]
                    require(all(original[k] == view[k] for k in ("annual_pct", "return_pct", "drawdown_pct",
                             "commission", "slippage", "trades", "ending_value", "ytd_pct")), "原组合结果未复现")
                    counts["controls"] += 1
                summary.append([start, CUT, scenario, symbol, run["annual_pct"], run["drawdown_pct"], run["return_pct"],
                                view["ytd_pct"], run["commission"], run["slippage"], run["trades"], len(run["blocked"]),
                                max_pct, peak_day, mark, view["mark_annual_pct"], view["unit_annual_pct"], view["mark_units"],
                                view["mark_gap"], view["mark_gap_pct"]])
                curves.extend([start, scenario, symbol, d, value] for d, value in run["curve"])
    main = study["periods"]["main"]
    independent = [s for s in MAIN if s != ETF]
    study["passed"] = len(independent) >= 2 and all(
        main[case][s]["annual_pct"] > main[case]["base"]["annual_pct"] and
        main[case][s]["drawdown_pct"] >= main[case]["base"]["drawdown_pct"]
        for case in CHARGES for s in independent)
    study["unit_check"] = all(main[case][s]["unit_annual_pct"] > main[case]["base"]["mark_annual_pct"]
                              for case in CHARGES for s in MAIN)
    output.mkdir(parents=True, exist_ok=False)
    for filename, table in {"summary": summary, "transactions": trades, "curves": curves, "notices": notices,
                            "selection": [["代码", "名称", "类型", "筛选结论"], *source["selection"]]}.items():
        write_csv(output / f"{filename}.csv", table)
    write_exclusive(output / "replication.json", (json.dumps(study, ensure_ascii=False, sort_keys=True,
                                                             indent=2, allow_nan=False) + "\n").encode())
    return study


async def main() -> None:
    parser = argparse.ArgumentParser(description="复算已固定的标普 500 ETF 同指数替代研究")
    parser.add_argument("--prices", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    _, archive = load_archive(args.prices, args.sha256, require_pin=True, limit=12 * 1024 * 1024)
    try:
        raw = await read_dataset(DATA_KEY)
    finally:
        await engine.dispose()
    require(bool(raw), "请先导入匹配的六只 ETF 归档")
    study = collect(archive, raw, args.output, args.sha256.lower())
    print(json.dumps({k: study[k] for k in ("checks", "passed", "unit_check")}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
