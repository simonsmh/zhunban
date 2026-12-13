"""Offline holding-period and recovery diagnostics for two frozen monthly ETF books."""
from __future__ import annotations

import argparse
from bisect import bisect_left
from dataclasses import asdict
from datetime import date
from hashlib import sha256
import json
from math import ceil, expm1, isclose, log
from pathlib import Path
from statistics import fmean, median

from app.archive_io import load_archive, write_csv, write_exclusive
from app.audit_research import reconcile, require
from app.engine.annual import CAPITAL, PERIODS, Costs, Panel, _frozen_comparison, _metrics, replay
from app.engine.fixed import ALTERNATIVE, BASE, ETF, HALT, SPLIT_DAY, simulate
from app.services.research import DATA_KEY
from app.study_capital import PRICE_HASH, validate as validate_prices
from app.study_diversification import CHARGES, CUT, PRIOR, validate as validate_cross
from app.study_execution import COST_LABELS

PROTOCOL = "793163be8dddebfa308b5807990f67bec81b1068df01a4afec4ef1d9944c51cf"
PINS = {
    "research": "88fa976839d8c0356b12634812edb370ae5113da8e6d6c02bb2b33493beb8417",
    "cross": "00d8041033e0f651a28e1886014efacb50639593e86edd1f994b105e2902d609",
    "prices": PRICE_HASH,
}
HORIZONS = (36, 60)
MIXES = {"base": BASE, "cross": ALTERNATIVE}
LABELS = {"base": "原均衡", "cross": "跨市场", "relative": "跨市场净值与原均衡净值之比"}


def inputs(args: argparse.Namespace) -> tuple:
    """Load only pinned local files. Do not use an active research tracker or database."""
    files = {name: load_archive(getattr(args, name), pin, require_pin=True, limit=8 * 1024 * 1024)[1]
             for name, pin in PINS.items()}
    raw = files["research"]["datasets"][DATA_KEY]
    cross, prices = files["cross"], files["prices"]
    panel = Panel(raw)
    prior = _frozen_comparison(raw)
    require(prior and prior["archive_hash"] == PINS["cross"] and prior["through"] == raw["end"] == CUT
            and cross["base_hash"] == prices["base_hash"] == raw["hash"], "冻结报告与原始数据版本不一致")
    quality = validate_cross(panel, cross)
    assets, market = validate_prices(prices, panel)
    require(cross["em"] == prices["symbols"][ETF]["east"], "两份归档中的 513500 量价不一致")
    return panel, assets, prices["symbols"], prior, {
        **market, "cross_bars": quality["bars"], "cross_other_feed_differences": quality["different_days"],
        "halt": HALT, "split": SPLIT_DAY,
    }


def audit(run: dict, assets: dict, costs: Costs, checks: dict) -> None:
    for order in run["executions"]:
        require(all(t["symbol"] != ETF or order["date"] not in (HALT, SPLIT_DAY) for t in order["trades"]),
                "开盘停牌时出现成交")
    result = reconcile(assets, run, int(CAPITAL), **asdict(costs))
    checks["books"] += 1
    checks["trades"] += result["trades"]
    checks["days"] += result["days"]
    checks["max_rounding_yuan"] = max(checks["max_rounding_yuan"], result["max_nav_rounding_yuan"])


def episodes(curve: list, label: str, side: str, output: list) -> dict:
    """Track each underwater spell. An ongoing spell is right-censored at the last close."""
    peak_day, peak = curve[0]
    bottom_day, bottom = peak_day, peak
    closed, opened = [], None
    for day, nav in curve[1:]:
        if nav < bottom:
            bottom_day, bottom = day, nav
        if bottom < peak and (nav >= peak or day == curve[-1][0]):
            days = (date.fromisoformat(day) - date.fromisoformat(peak_day)).days
            row = {"peak": peak_day, "bottom": bottom_day, "recovered": day if nav >= peak else None,
                   "days": days, "drawdown_pct": round(100 * (bottom / peak - 1), 4),
                   "current_pct": round(100 * min(0, nav / peak - 1), 4)}
            if row["recovered"]:
                closed.append(row)
            else:
                opened = row
            output.append([label, LABELS[side], peak_day, bottom_day, row["recovered"], day, days,
                           row["drawdown_pct"], row["current_pct"], peak, bottom, nav])
        if nav >= peak:
            peak_day = bottom_day = day
            peak = bottom = nav
    all_spells = closed + ([opened] if opened else [])
    return {"deepest": min(all_spells, key=lambda s: s["drawdown_pct"], default=None),
            "longest": max(closed, key=lambda s: s["days"], default=None), "open": opened}


def concentration(series: dict[int, float]) -> dict:
    """Rank positive annual log contributions only, without changing any trades."""
    positive = [year for year in series if series[year] > 0]
    top = sorted(positive, key=series.get, reverse=True)[:2]
    rest = [v for year, v in series.items() if year not in top]
    gross = sum(series[y] for y in positive)
    return {"top_years": top, "share_pct": round(100 * sum(series[y] for y in top) / gross, 4) if gross else None,
            "geometric_pct": round(100 * expm1(fmean(series.values())), 4),
            "remaining_pct": round(100 * expm1(fmean(rest)), 4) if rest else None}


def annual(curves: dict, label: str, output: list) -> tuple[list, dict]:
    dates = [day for day, _ in curves["base"]]
    ends = [0] + [i for i in range(1, len(dates) - 1) if dates[i][:4] != dates[i + 1][:4]] + [len(dates) - 1]
    rows, contributions = [], {key: {} for key in LABELS}
    for start, end in zip(ends, ends[1:]):
        year = int(dates[end][:4])
        complete = start != 0 and end != ends[-1]  # September 2014 and December 2026 are partial.
        ratios = {s: c[end][1] / c[start][1] for s, c in curves.items()}
        require(isclose(ratios["cross"] / ratios["base"], ratios["relative"]), "相对收益与年度对照不符")
        if complete:
            for key in LABELS:
                contributions[key][year] = log(ratios[key])
        base, cross = (round(100 * (ratios[key] - 1), 4) for key in MIXES)
        points = round(cross - base, 4)
        rows.append({"year": year, "complete": complete, "base_pct": base, "cross_pct": cross, "points": points})
        output.append([label, year, "完整" if complete else "部分", dates[start], dates[end], base, cross,
                       points, *(round(100 * log(ratios[key]), 8) for key in LABELS)])
    require(list(contributions["base"]) == list(range(2015, 2026)), "完整年度范围有误")
    for key, values in contributions.items():
        require(isclose(sum(values.values()), log(curves[key][ends[-2]][1] / curves[key][ends[1]][1])),
                f"{key} 年度对数贡献未对平")
    return rows, {key: concentration(values) for key, values in contributions.items()}


def continuous(panel: Panel, assets: dict, prior: dict, fee: str, checks: dict, tables: dict) -> tuple[dict, dict, dict]:
    curves, orders, costs, label = {}, {}, CHARGES[fee], COST_LABELS[fee]
    for side, weights in MIXES.items():
        data = {s: assets[s] for s in weights}
        run = simulate(panel.days, data, "full", costs, weights)
        target = prior["periods"]["full"][fee][side]
        require(all(run[k] == target[k] for k in ("annual_pct", "return_pct", "drawdown_pct", "trades",
                                                  "ending_value", "commission", "slippage"))
                and sum(t["units"] for t in run["blocked"]) == target["blocked_units"], "全期冻结对照不符")
        audit(run, data, costs, checks)
        curves[side] = run["curve"]
        orders[side] = run["executions"]
    curves["relative"] = []
    for (day, a), (stamp, b) in zip(curves["base"], curves["cross"], strict=True):
        require(day == stamp, "两组合交易日不一致")
        curves["relative"].append((day, b / a))
        tables["daily"].append([label, day, a, b, b / a])
    spells = {key: episodes(c, label, key, tables["drawdowns"]) for key, c in curves.items()}
    years, shares = annual(curves, label, tables["years"])
    for side in MIXES:
        worst = spells[side]["deepest"]["drawdown_pct"]
        require(abs(worst - prior["periods"]["full"][fee][side]["drawdown_pct"]) < 0.00011,
                "连续净值回撤与冻结版本不符")
    return curves, orders, {"drawdowns": spells, "years": years, "concentration": shares}


def window(run: dict, first_pct: float, orders: list, quotes: dict) -> dict:
    sizes = [(abs(t["units"]) * t["open"] * 100 / quotes[t["symbol"]]["east"][e["date"]][2],
              e["date"], t["symbol"]) for e in orders for t in e["trades"]]
    require(bool(sizes), "长期窗口无成交记录，无法计算成交额占比")
    size, day, symbol = max(sizes)
    return {**{k: run[k] for k in ("annual_pct", "return_pct", "drawdown_pct")},
            "first_pct": first_pct, "size": size, "day": day, "symbol": symbol}


def pair(start: str, end: str, books: dict) -> dict:
    a, b = books["base"], books["cross"]
    return {"start": start, "end": end, **books, "points": round(b["annual_pct"] - a["annual_pct"], 4),
            "risk": b["drawdown_pct"] >= a["drawdown_pct"]}


def summary(rows: list, horizon: int) -> dict:
    changes = [r["points"] for r in rows]
    bad = [r for r in rows if r["base"]["first_pct"] < 0]
    worst = min(rows, key=lambda r: r["points"])
    separate = rows[::horizon]
    require(all(a["end"] < b["start"] for a, b in zip(separate, separate[1:])), "分段样本重叠")
    result = {
        "count": len(rows), "first": rows[0]["start"], "last": rows[-1]["start"],
        "wins": sum(x > 0 for x in changes), "ties": changes.count(0), "underperform": sum(x < 0 for x in changes),
        "joint": sum(r["points"] > 0 and r["risk"] for r in rows),
        "nonoverlap": {"count": len(separate), "wins": sum(r["points"] > 0 for r in separate)},
        "mean_points": round(fmean(changes), 4), "median_points": round(median(changes), 4),
        "worst_points": worst["points"], "worst_start": worst["start"], "worst_end": worst["end"],
        "bad_start": {"count": len(bad), "wins": sum(r["points"] > 0 for r in bad),
                      **{f"{s}_losses": sum(r[s]["return_pct"] < 0 for r in bad) for s in MIXES}},
    }
    for side in MIXES:
        rates = sorted(r[side]["annual_pct"] for r in rows)
        weakest = min(rows, key=lambda r: r[side]["annual_pct"])
        largest = max((r[side] for r in rows), key=lambda r: r["size"])
        result[side] = {
            "mean_pct": round(fmean(rates), 4), "median_pct": round(median(rates), 4),
            "worst_pct": rates[0], "worst_start": weakest["start"], "worst_end": weakest["end"],
            "tail_pct": round(fmean(rates[:ceil(len(rates) / 10)]), 4),
            "losses": sum(r[side]["return_pct"] < 0 for r in rows),
            "above_five": sum(r[side]["size"] > 5 for r in rows), "max_participation_pct": round(largest["size"], 6),
            "max_day": largest["day"], "max_fund": largest["symbol"],
        }
    return result


def check_previous(rows: list, previous: dict) -> None:
    """The original study reports cumulative differences, not the new annualized differences."""
    diff = [round(r["cross"]["return_pct"] - r["base"]["return_pct"], 4) for r in rows]
    worst = rows[diff.index(min(diff))]
    require(previous == {"count": len(rows), "wins": sum(d > 0 for d in diff),
                         "losses": sum(r["cross"]["return_pct"] < 0 for r in rows),
                         "median_points": round(median(diff), 4), "worst_points": min(diff),
                         "worst_start": worst["start"], "worst_end": worst["end"]},
            "逐月建仓 36 个月的累计结果与冻结对照不符")


def export_rows(table: list, label: str, mode: str, months: int, rows: list) -> None:
    for i, row in enumerate(rows):
        fields = [label, mode, months, row["start"], row["end"], int(i % months == 0),
                  int(row["base"]["first_pct"] < 0), row["points"], int(row["risk"])]
        for side in MIXES:
            part = row[side]
            fields.extend([part["annual_pct"], part["return_pct"], part["drawdown_pct"], part["first_pct"],
                           round(part["size"], 6), part["day"], part["symbol"]])
        table.append(fields)


def compare(panel: Panel, assets: dict, quotes: dict, prior: dict, fee: str, checks: dict, tables: dict) -> dict:
    curves, held_orders, result = continuous(panel, assets, prior, fee, checks, tables)
    costs = CHARGES[fee]
    days = panel.days[bisect_left(panel.days, PRIOR):]
    starts = [i for i in range(1, len(days)) if days[i - 1][:7] != days[i][:7]]
    require(days[starts[0]] == PERIODS["full"][0] and [d for d, _ in curves["base"]] == days, "回放日期有误")
    rows = {mode: {h: [] for h in HORIZONS} for mode in ("entries", "holding")}
    for i, begin in enumerate(starts[:-min(HORIZONS)]):
        start = days[begin]
        first_stop = starts[i + 12]
        # Close a separate 12-month book to avoid double-rounding the seven-decimal NAV.
        first_year = {s: simulate(days[begin - 1:first_stop], assets, "full", costs, weights, first=start)
                      for s, weights in MIXES.items()}
        # Keep uncut books only for prefix checks. The measured entries have no post-window prices.
        reference = {"base": replay(panel, "balanced", "full", costs=costs, first_session=start),
                     "cross": simulate(days, assets, "full", costs, ALTERNATIVE, first=start)}
        for h in HORIZONS:
            if i + h >= len(starts):
                continue
            stop = starts[i + h]
            end = days[stop - 1]
            require(len({d[:7] for d in days[begin:stop]}) == h and end[:7] != days[stop][:7],
                    "持有期未覆盖完整自然月")
            clipped = {s: {col: {d: v for d, v in field.items() if days[begin - 1] <= d <= end}
                           for col, field in asset.items()} for s, asset in assets.items()}
            fresh, held = {}, {}
            for side, weights in MIXES.items():
                data = {s: clipped[s] for s in weights}
                run = simulate(days[begin - 1:stop], data, "full", costs, weights, first=start)
                extended = reference[side]
                require(first_year[side]["curve"] == run["curve"][:first_stop - begin + 1]
                        and run["curve"] == extended["curve"][:stop - begin + 1]
                        and run["executions"] == [e for e in extended["executions"] if e["date"] <= end],
                        f"{start} 至 {end} 的净值或调仓受后续数据影响")
                checks["prefixes"] += 1
                audit(run, data, costs, checks)
                fresh[side] = window(run, first_year[side]["return_pct"], run["executions"], quotes)
                curve = curves[side][begin - 1:stop]
                trades = [e for e in held_orders[side] if start <= e["date"] <= end]
                first_pct = round(100 * (curve[first_stop - begin][1] / curve[0][1] - 1), 4)
                held[side] = window(_metrics(curve), first_pct, trades, quotes)
            rows["entries"][h].append(pair(start, end, fresh))
            rows["holding"][h].append(pair(start, end, held))
    if fee == "standard":
        check_previous(rows["entries"][36], prior["periods"]["full"]["entries"]["36"])
    for mode, horizons in rows.items():
        result[mode] = {}
        for months, items in horizons.items():
            require(len(items) == len(starts) - months, "建仓月份有遗漏")
            result[mode][str(months)] = summary(items, months)
            export_rows(tables["windows"], COST_LABELS[fee], "逐月建仓" if mode == "entries" else "连续持有",
                        months, items)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="仅用三份已冻结的真实归档复算长期建仓与回撤修复")
    for name in (*PINS, "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--protocol", type=Path, default=Path(__file__).resolve().parents[2] / "docs/durability.md",
                        help="默认读取仓库方案，独立后端容器可指定已挂载的原版方案文件")
    args = parser.parse_args()
    require(not args.output.exists(), "请指定尚未存在的输出目录")
    protocol = args.protocol.read_bytes()
    require(sha256(protocol).hexdigest() == PROTOCOL, "长期持有期方案摘要不符")
    panel, assets, quotes, prior, quality = inputs(args)
    fields = ["扣费年化(%)", "累计(%)", "最大回撤(%)", "首12个月累计(%)", "单笔最高占当日成交额(%)", "最高占比日", "基金"]
    tables = {
        "windows": [["费用", "口径", "月数", "首个交易日", "期末", "不重叠分段", "原均衡首年亏损", "年化差(百分点)",
                     "跨市场回撤未加深", *(LABELS[s] + f for s in MIXES for f in fields)]],
        "drawdowns": [["费用", "序列", "前高日", "最低日", "修复日", "观察至", "自然日数", "最深回撤(%)",
                       "观察末日尚未修复(%)", "前高值", "最低值", "观察末值"]],
        "years": [["费用", "年份", "完整性", "期初收盘日", "期末收盘日", "原均衡(%)", "跨市场(%)", "收益差(百分点)",
                   "原均衡对数收益×100", "跨市场对数收益×100", "相对对数收益×100"]],
        "daily": [["费用", "日期", "原均衡单位净值", "跨市场单位净值", "跨市场净值与原均衡净值之比"]],
    }
    checks = {"books": 0, "days": 0, "trades": 0, "prefixes": 0, "max_rounding_yuan": 0.0}
    report = {"through": CUT, "base_hash": prior["base_hash"], "protocol": PROTOCOL, "archives": PINS,
              "quality": quality, "checks": checks}
    for fee in CHARGES:
        report[fee] = compare(panel, assets, quotes, prior, fee, checks, tables)
    payload = json.dumps(report, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n"
    args.output.mkdir(parents=True, exist_ok=False)
    for name, table in tables.items():
        write_csv(args.output / f"{name}.csv", table)
    write_exclusive(args.output / "protocol.md", protocol)
    write_exclusive(args.output / "durability.json", payload.encode())
    print(json.dumps({"checks": checks, "sha256": sha256(payload.encode()).hexdigest()}, ensure_ascii=False))


if __name__ == "__main__":
    main()
