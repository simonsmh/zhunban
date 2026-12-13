"""Historical ETF region sizing. The monthly target never changes the 40% combined stock weight."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from decimal import Decimal as D, ROUND_HALF_UP
import gzip
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from statistics import fmean, median

from app.archive_io import write_csv, write_exclusive
from app.audit_lab import SYMBOLS, WEIGHTS, Market, require
from app.engine.risk_model import CUT
from app.study_savings import COLUMNS, PINS, Plan, account, check_prefix, market_from_archives, reconcile

PROTOCOL = "55a2c95f7f91da95d245e32839861cb49c78f751cb7d333e854815eb1dcdebea"
FORECAST_HASH = "ca268a4f328841e2ca97fb36d91417dac015147b667e9c310e03d8d025848cc3"
REGIONS = {"fixed": "固定分配", "ai": "AI 分配", "naive": "近月分配"}
CAPITALS = ((200_000, 0), (200_000, 3000), (10_000, 1000))
COSTS = {"standard": (2.5, 2.5), "stress": (5, 10)}
STARTS = ("2017-04", "2023-01")
HORIZONS = (36, 60)
METRICS = ("annual_pct", "xirr_pct", "drawdown_pct", "cost", "profit")


@dataclass(frozen=True)
class RegionPlan(Plan):
    region: str = "fixed"

    def __post_init__(self):
        super().__post_init__()
        require(self.mix == "cross" and self.model == "off" and self.region in REGIONS
                and self.frequency == "monthly", "两地分配仅按月调仓，不叠加总仓缩放")

    def weights_at(self, day: str, signal: dict) -> tuple[int, ...]:
        row = signal["region"]
        require(row["date"] == day and row["signal"] < day, "调整日期或信号日不一致")
        return row[self.region]


def split(pair: tuple[D, D] | None) -> tuple[int, ...]:
    if not pair:
        return WEIGHTS["cross"]
    integers = []
    for pct in pair:
        scaled = pct * 100_000_000
        require(scaled >= 0 and scaled == int(scaled), "波动率必须为非负八位小数")
        integers.append(int(scaled))
    a, b = integers
    total = a + b
    if total == 0:
        return WEIGHTS["cross"]
    cn = min(30, max(10, (80 * b + total) // (2 * total)))
    return cn, 40 - cn, 30, 30


def encode(obj: object) -> bytes:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def load_schedule(path: Path, market: Market) -> list[dict]:
    blob = path.read_bytes()
    require(sha256(blob).hexdigest() == FORECAST_HASH, "逐月预测归档摘要不符")
    frozen = json.loads(blob, parse_float=D)
    require(frozen["through"] == CUT and frozen["hashes"] == PINS and frozen["symbols"] == list(SYMBOLS),
            "逐月预测与冻结量价档不一致")
    models = [frozen["models"][k] for k in ("W6", "W3")]
    require([m["weights"] for m in models] == [[100, 0, 0, 0], [0, 100, 0, 0]], "纯股票比例不符")
    records = []
    for i, cn, us in zip(market.months.values(), *(m["records"] for m in models), strict=True):
        prior, day = market.days[i - 1:i + 1]
        active = all(r["forecast_pct"] is not None for r in (cn, us))
        for source in (cn, us):
            require(source["date"] == day and source["signal"] == prior < day, "信号日未对齐前收")
            if active:
                require(source["naive_pct"] is not None and source["train_end"] == prior
                        and 24 <= source["train_count"] <= 60, "训练标签或上月数据无效")
        row = {"date": day, "signal": prior, "active": active, "fixed": WEIGHTS["cross"]}
        for code, field in (("ai", "forecast_pct"), ("naive", "naive_pct")):
            pair = (cn[field], us[field]) if active else None
            row[code] = split(pair)
            row[code + "_pct"] = [float(x) for x in pair] if active else None
            # Independent decimal rounding at the original published precision.
            expected = 20
            if pair and sum(pair) > 0:
                unbounded = (D(40) * pair[1] / sum(pair)).to_integral_value(rounding=ROUND_HALF_UP)
                expected = int(max(10, min(30, unbounded)))
            require(row[code] == (expected, 40 - expected, 30, 30), "整数比例核验失败")
        records.append(row)
    require(next(r["date"] for r in records if r["active"]) == "2017-04-05", "首次预测日不一致")
    return records


def prepare(args: argparse.Namespace) -> tuple[Market, dict]:
    protocol = args.protocol.read_bytes()
    require(sha256(protocol).hexdigest() == PROTOCOL, "事前方案摘要不符")
    market = market_from_archives(args)
    records = load_schedule(args.forecasts, market)
    market.signals = {"cross": {r["date"]: {"region": r} for r in records}}
    out = args.output
    out.mkdir(parents=True, exist_ok=False)
    (out / "papers").mkdir()
    write_exclusive(out / "protocol.md", protocol)
    report = {"schema": "zhunban.region.weights.v1", "through": CUT, "symbols": SYMBOLS,
              "protocol": PROTOCOL, "hashes": {**PINS, "forecasts": FORECAST_HASH}, "records": records}
    write_exclusive(out / "weights.json", encode(report))
    rows = [["开盘日", "前收信号日", "启用", "AI沪深波动(%)", "AI标普波动(%)", "近月沪深波动(%)", "近月标普波动(%)",
             "固定沪深(%)", "固定标普(%)", "AI沪深(%)", "AI标普(%)", "近月沪深(%)", "近月标普(%)", "黄金(%)", "国债(%)"]]
    for r in records:
        rows.append([r["date"], r["signal"], int(r["active"]), *(r["ai_pct"] or [None, None]),
                     *(r["naive_pct"] or [None, None]), *(v for k in REGIONS for v in r[k][:2]), 30, 30])
    write_csv(out / "weights.csv", rows)
    return market, report


def make_checks() -> dict:
    return dict.fromkeys(("books", "days", "decisions", "trades", "shortfalls", "blocked", "deposits",
                          "fixed_controls", "prefixes", "max_yuan", "max_nav", "max_xnpv_yuan"), 0)


def replay_one(m: Market, p: RegionPlan, out: Path, name: str, checks: dict) -> dict:
    run = account(m, p)
    for k, err in reconcile(m, p, run).items():
        checks[k] = max(checks[k], err)
    check_prefix(m, p, run)
    checks["prefixes"] += 1
    if p.region == "fixed":
        # Require identical cash flows, positions, recorded signals and lot fills with the original fixed Plan.
        data = asdict(p)
        del data["region"]
        control = account(m, Plan(**data))
        require(all(run[k] == control[k] for k in ("daily", "flows", "trades", "decisions", "stats")),
                "固定跨市场与既有账本有差异")
        checks["fixed_controls"] += 1
    for decision in run["decisions"]:
        signal = m.signals["cross"][decision["date"]]["region"]
        require(decision["estimate_pct"] is None and decision["multiplier"] == 1
                and decision["signal"] == signal["signal"], "不应叠加总仓控制")
        decision["weights"] = signal[p.region]
        decision["regional_pct"] = signal.get(p.region + "_pct")
    s = run["stats"]
    checks["books"] += 1
    checks["days"] += s["sessions"]
    checks["trades"] += s["trades"]
    checks["decisions"] += s["decisions"]
    checks["deposits"] += s["contributions"]
    checks["blocked"] += s["blocked"]
    checks["shortfalls"] += s["cash_shortfalls"]
    cash_cost = s["commission"] + s["slippage"]
    # Report the realized stock weight as a diagnostic. It never enters an order.
    equity_share = 0.0
    last_sp = float(m.bars[1][run["daily"][0][0]][1])
    for row in run["daily"][1:]:
        day = row[0]
        if day in m.bars[1]:
            last_sp = float(m.bars[1][day][1])
        else:
            require(day == "2022-03-29", "未确认的标普收盘缺口")
            last_sp /= 2
        equity_share += (row[4] * float(m.bars[0][day][1]) + row[5] * last_sp) / row[10]
    s.update(cost=cash_cost, stock_pct=100 * equity_share / s["sessions"])
    blob = gzip.compress(encode({"id": name, **run}), compresslevel=4, mtime=0)
    file = f"papers/{name}.json.gz"
    write_exclusive(out / file, blob)
    return {"id": name, "params": run["params"], "stats": s, "file": file, "sha256": sha256(blob).hexdigest()}


def compare(a: dict, b: dict) -> dict:
    delta = {k: a[k] - b[k] for k in METRICS}
    annual, xirr, risk = delta["annual_pct"] > 0, delta["xirr_pct"] > 0, delta["drawdown_pct"] >= 0
    return {"delta": delta, "annual": annual, "xirr": xirr, "risk": risk, "cheaper": delta["cost"] < 0,
            "annual_risk": annual and risk, "joint": annual and xirr and risk}


PAIRS = (("ai", "fixed"), ("ai", "naive"), ("naive", "fixed"))


def group(m: Market, out: Path, checks: dict, common: dict, group_id: str) -> dict:
    books = {}
    for k, method in enumerate(REGIONS, 1):
        p = RegionPlan("cross", region=method, **common)
        books[method] = replay_one(m, p, out, group_id + str(k), checks)
    stats = {method: book["stats"] for method, book in books.items()}
    require(len({(s["invested"], s["start"], s["end"], s["sessions"]) for s in stats.values()}) == 1,
            "配对日期或投入不匹配")
    pairs = {f"{a}_{b}": compare(stats[a], stats[b]) for a, b in PAIRS}
    return {"id": group_id, "params": common, "books": books, "pairs": pairs,
            "both_annual_risk": all(pairs[k]["annual_risk"] for k in ("ai_fixed", "ai_naive")),
            "both_joint": all(pairs[k]["joint"] for k in ("ai_fixed", "ai_naive"))}


def distribution(values: list[float]) -> dict:
    return {"mean": fmean(values), "median": median(values), "min": min(values), "max": max(values)}


def aggregate(groups: list[dict]) -> dict:
    metrics = {}
    for method in REGIONS:
        stats = [entry["books"][method]["stats"] for entry in groups]
        metrics[method] = {k: distribution([s[k] for s in stats]) for k in METRICS}
        metrics[method]["losses"] = sum(s["profit"] < 0 for s in stats)
    pairs = {}
    for a, b in PAIRS:
        name = f"{a}_{b}"
        rows = [g["pairs"][name] for g in groups]
        counts = {k: sum(r[k] for r in rows) for k in ("annual", "xirr", "risk", "cheaper", "annual_risk", "joint")}
        pairs[name] = {**counts, "delta": {k: distribution([r["delta"][k] for r in rows]) for k in METRICS}}
    return {"n": len(groups), "metrics": metrics, "pairs": pairs,
            "both_annual_risk": sum(g["both_annual_risk"] for g in groups),
            "both_joint": sum(g["both_joint"] for g in groups)}


def primary(common: dict) -> bool:
    return (common["capital"], common["monthlyContribution"]) == CAPITALS[0] and common["funding"] == "prefunded"


def export_csv(out: Path, groups: list[dict], label: str) -> None:
    rows = [["组号", "账本", "方法", "主条件", "完整月数(整段留空)", "非重叠样本(整段留空)", "开始日", "截止日",
             "首投(元)", "月投(元)", "资金", "佣金(基点)", "滑点(基点)", "累计投入(元)", "期末资产(元)",
             "净损益(元)", "XIRR(%)", "时间加权年化(%)", "最大回撤(%)", "前高", "谷底", "修复日",
             "佣金(元)", "滑点(元)", "费用(元)", "日均股票(%)", "日均现金(%)", "成交笔数", "受阻笔数",
             "缩量笔数", "单笔最高成交占比(%)"]]
    pairs = [["组号", "研究组", "参照组", "开始日", "截止日", "主条件", "完整月数", "非重叠样本",
              "XIRR差(百分点)", "时间加权年化差(百分点)", "回撤差(百分点，正数较浅)", "费用差(元)",
              "时间加权年化提高且回撤未加深", "三项同时满足", "AI相对两组均三项同时满足"]]
    for g in groups:
        p, main = g["params"], int(primary(g["params"]))
        length = g.get("months")
        isolated = int(g["nonoverlap"]) if length else None
        for method, book in g["books"].items():
            s = book["stats"]
            rows.append([g["id"], book["id"], REGIONS[method], main, length, isolated, s["start"], s["end"],
                         p["capital"], p["monthlyContribution"], "前收加追加" if p["funding"] == "prefunded" else "含当日到账",
                         p["commissionBp"], p["slippageBp"], *(s[k] for k in (
                             "invested", "ending_value", "profit", "xirr_pct", "annual_pct", "drawdown_pct",
                             "drawdown_peak", "drawdown_bottom", "recovered", "commission", "slippage", "cost",
                             "stock_pct", "cash_pct", "trades", "blocked", "cash_shortfalls", "participation_pct"))])
        for a, b in PAIRS:
            pair = g["pairs"][f"{a}_{b}"]
            s = g["books"][a]["stats"]
            pairs.append([g["id"], REGIONS[a], REGIONS[b], s["start"], s["end"], main, length, isolated,
                          *(pair["delta"][k] for k in ("xirr_pct", "annual_pct", "drawdown_pct", "cost")),
                          int(pair["annual_risk"]), int(pair["joint"]), int(g["both_joint"])])
    write_csv(out / f"{label}.csv", rows)
    write_csv(out / f"{label}-pairs.csv", pairs)


def whole(m: Market, report: dict, out: Path) -> dict:
    checks, groups = make_checks(), []
    for start, (capital, deposit), funding, (commission, slippage) in product(
        STARTS, CAPITALS, ("prefunded", "open"), COSTS.values()
    ):
        common = dict(start=start, end=CUT[:7], capital=capital, monthlyContribution=deposit,
                      funding=funding, commissionBp=commission, slippageBp=slippage)
        groups.append(group(m, out, checks, common, f"R{len(groups)+1:02d}"))
    export_csv(out, groups, "accounts")
    main = [g for g in groups if primary(g["params"])]
    report = {k: v for k, v in report.items() if k != "records"}
    summary = {**report, "schema": "zhunban.region.v1", "checks": checks, "columns": COLUMNS,
               "primary": aggregate(main), "all": aggregate(groups),
               "runs": [r for g in groups for r in g["books"].values()],
               "comparisons": [{k: v for k, v in g.items() if k != "books"} for g in groups],
               "windows": "windows.json"}
    require(len(main) == 4 and checks["books"] == 72, "主条件或样本数量有误")
    return summary


def rolling(m: Market, report: dict, out: Path) -> dict:
    checks = make_checks()
    months = [month for month in m.months if month >= STARTS[0]]
    results, all_groups = [], []
    for length, (capital, deposit) in product(HORIZONS, CAPITALS):
        groups = []
        for i in range(len(months) - length):
            # A following month must be present for the last included month to be treated as complete.
            common = dict(start=months[i], end=months[i + length - 1], capital=capital, monthlyContribution=deposit,
                          funding="prefunded", commissionBp=2.5, slippageBp=2.5)
            item = group(m, out, checks, common, f"W{len(all_groups) + i + 1:03d}")
            item.update(months=length, nonoverlap=i % length == 0)
            groups.append(item)
        nonoverlap = [r for r in groups if r["nonoverlap"]]
        require(all(a["params"]["end"] < b["params"]["start"] for a, b in zip(nonoverlap, nonoverlap[1:])),
                "互不重叠的入场范围出现交集")
        results.append({"months": length, "capital": capital, "monthlyContribution": deposit,
                        "all": aggregate(groups), "nonoverlap": aggregate(nonoverlap)})
        all_groups.extend(groups)
        print(f"{length} months, {capital}+{deposit}, {len(groups)} starts, "
              f"{results[-1]['all']['both_joint']} joint gains against both", flush=True)
    export_csv(out, all_groups, "windows")
    return {"schema": "zhunban.region.windows.v1", "through": CUT, "protocol": PROTOCOL,
            "hashes": report["hashes"], "checks": checks, "groups": results,
            "entries": [{k: v for k, v in g.items() if k != "books"} for g in all_groups],
            "runs": [r for g in all_groups for r in g["books"].values()]}


def build(args: argparse.Namespace) -> dict:
    market, report = prepare(args)
    summary = whole(market, report, args.output)
    summary["weights_sha256"] = sha256(encode(report)).hexdigest()
    write_exclusive(args.output / "accounts.json", encode(summary))
    windows = rolling(market, report, args.output)
    body = encode(windows)
    write_exclusive(args.output / "windows.json", body)
    primary_windows = [g for g in windows["groups"] if (g["capital"], g["monthlyContribution"]) == CAPITALS[0]]
    first_gate = summary["primary"]["both_annual_risk"] == summary["primary"]["n"]
    tests = {str(g["months"]): {"n": g["all"]["n"], "joint": g["all"]["both_joint"],
                                "pass": g["all"]["both_joint"] * 2 >= g["all"]["n"]}
             for g in primary_windows}
    require(len(tests) == 2, "主条件缺少持有期")
    summary.update(windows_sha256=sha256(body).hexdigest(), window_groups=windows["groups"],
                   window_checks=windows["checks"], gates={"full": first_gate, "windows": tests,
                   "overall": first_gate and all(t["pass"] for t in tests.values())})
    write_exclusive(args.output / "summary.json", encode(summary))
    return {k: summary[k] for k in ("checks", "window_checks", "gates")}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for key in (*PINS, "forecasts", "protocol", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    print(json.dumps(build(parser.parse_args()), indent=2))


if __name__ == "__main__":
    main()
