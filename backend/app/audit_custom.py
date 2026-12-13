"""Reconstruct custom ETF volatility and monthly-saving books from authenticated local archives."""
from __future__ import annotations

import argparse
from copy import copy
from dataclasses import asdict, dataclass
from decimal import Decimal as D, localcontext
import gzip
from hashlib import sha256
from itertools import product
import json
from pathlib import Path

from app.archive_io import load_archive, write_csv, write_exclusive
from app.audit_lab import HORIZONS, SYMBOLS, WEIGHTS, Market, require
from app.engine.fixed import ETF, SPLIT_DAY
from app.engine.lab import project
from app.engine.risk_model import CUT, FEATURES, fit_history
from app.study_savings import (
    AMOUNTS, COLUMNS, MODELS, PINS, Plan, account, check_prefix, market_from_archives, reconcile,
)

PROTOCOL = "46775c6f4abb722c5b216df34b4ed180a06e5663b876da769466f7d3c21e85b7"
WEIGHT_SETS = {
    "W1": (25, 25, 25, 25), "W2": (50, 0, 20, 30), "W3": (0, 100, 0, 0), "W4": (0, 0, 0, 100),
    "W5": (35, 15, 25, 25), "W6": (100, 0, 0, 0), "W7": (0, 0, 100, 0), "W8": (10, 10, 0, 80),
}


@dataclass(frozen=True)
class CustomPlan(Plan):
    weights: tuple[int, ...] = WEIGHT_SETS["W1"]

    @property
    def allocation(self) -> tuple[int, ...]:
        return self.weights

    def __post_init__(self):
        require(self.mix == "custom" and len(self.weights) == 4 and sum(self.weights) == 100
                and all(type(w) is int and w >= 0 for w in self.weights), "自定比例须为四个非负整数且合计 100")
        # Apply the existing type and range checks to all fields other than mix and weights.
        common = asdict(self)
        del common["weights"]
        Plan(**{**common, "mix": "base"})


def read_returns(args: argparse.Namespace, days: list[str]) -> list[tuple[D, ...]]:
    """Reopen original price and action rows as decimals without using the model's total-return series."""
    def load(key: str) -> dict:
        blob = getattr(args, key).read_bytes()
        require(sha256(blob).hexdigest() == PINS[key], "归档摘要不符")
        return json.loads(gzip.decompress(blob), parse_float=D)

    assets = load("research")["datasets"]["research.raw.v2"]["assets"]
    cross, panels = load("cross"), load("prices")["symbols"]
    product_returns = []
    for symbol in SYMBOLS:
        prices = panels[symbol]["east"]
        origin = cross["em"] if symbol == ETF else assets[symbol]["bars"]
        actions = cross["actions"] if symbol == ETF else assets[symbol]
        last = prices[days[0]][1]
        stream = []
        for day in days[1:]:
            if symbol == ETF and day == SPLIT_DAY:
                require(day not in prices and actions["splits"][day] == 2, "拆分日不符")
                stream.append(D(0))
                last /= 2
                continue
            require(prices[day][:2] == origin[day][:2], f"{symbol} {day} 原始开收盘不一致")
            close = prices[day][1]
            payout = actions["dividends"].get(day, [D(0)])[0]
            stream.append((close - last + payout) / last)
            last = close
        product_returns.append(stream)
    return list(zip(*product_returns, strict=True))


def q8(n: D | None) -> float | None:
    return float(n.quantize(D("0.00000001"))) if n is not None else None


def estimate(train: list, current: tuple) -> tuple[D, list[D], list[list[D]]]:
    """Fit centered raw features. Scaling the diagonal penalty by each variance is equivalent to z-scores."""
    n = len(train)
    columns = list(zip(*(row[1] for row in train), strict=True))
    mu = [sum(col) / n for col in columns]
    y = [r[2] for r in train]
    intercept = sum(y) / n
    centered = [[v - mean for v in col] for col, mean in zip(columns, mu, strict=True)]
    matrix = []
    for i, x in enumerate(centered):
        covariances = [sum(a * b for a, b in zip(x, z, strict=True)) / n for z in centered]
        covariance_y = sum(a * (b - intercept) for a, b in zip(x, y, strict=True)) / n
        matrix.append([*covariances, covariance_y])
    count = len(current)
    scales = [matrix[i][i].sqrt() for i in range(count)]
    for i in range(count):
        matrix[i][i] = matrix[i][i] * D("1.1") or D(1)

    # Gauss-Jordan with partial pivoting, independent of the historical Cholesky solver.
    for k in range(count):
        pivot = max(range(k, count), key=lambda j: abs(matrix[j][k]))
        matrix[pivot], matrix[k] = matrix[k], matrix[pivot]
        denominator = matrix[k][k]
        matrix[k] = [v / denominator for v in matrix[k]]
        for i in range(count):
            if i != k:
                m = matrix[i][k]
                matrix[i] = [a - m * b for a, b in zip(matrix[i], matrix[k], strict=True)]
    slope = [r[-1] for r in matrix]
    effects = [slope[j] * (current[j] - mu[j]) for j in range(count)]
    details = [[mu[j], scales[j], slope[j] * scales[j]] for j in range(count)]
    return intercept, effects, details


def predictions(days: list[str], series: list[D]) -> tuple[list[dict], list]:
    """Settle a month's realized target only on encountering the next month's first trading day."""
    require(len(series) + 1 == len(days), "收益日历不一致")
    sums, squares = [D(0)], [D(0)]
    train, records, features = [], [], []

    def vol(n: int) -> D | None:
        if len(sums) <= n:
            return None
        delta = sums[-1] - sums[-n - 1]
        variance = (squares[-1] - squares[-n - 1] - delta * delta / n) / (n - 1)
        return (variance * 252).sqrt() * 100

    for i, change in enumerate(series):
        day, signal = days[i + 1], days[i]
        if day[:7] != signal[:7]:
            previous = None
            if records:
                previous = vol(i - start)
                records[-1]["realized_pct"] = q8(previous)
                if None not in x:
                    train.append((records[-1]["date"], x, previous, signal))
            start = i
            x = (vol(5), previous, vol(63), vol(126))
            window = train[-60:]
            prediction = intercept = pieces = fitted = None
            if len(window) >= 24:
                require(window[-1][3] == signal < day, "训练时间错误")
                intercept, pieces, fitted = estimate(window, x)
                prediction = max(D(0), intercept + sum(pieces))
            records.append({
                "date": day, "signal": signal, "train_count": len(window),
                "train_start": window[0][0] if window else None, "train_end": window[-1][3] if window else None,
                "forecast_pct": q8(prediction), "naive_pct": q8(previous), "realized_pct": None,
                "intercept_pct": q8(intercept), "contributions_pp": list(map(q8, pieces)) if pieces else None,
            })
            features.append((x, fitted, prediction))
        # This is the first access to the current return in the predictor.
        sums.append(sums[-1] + change)
        squares.append(squares[-1] + change * change)
    return records, features


def encoded(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def forecast_report(args: argparse.Namespace, market: Market, out: Path) -> dict:
    report = {"through": CUT, "symbols": SYMBOLS, "protocol": PROTOCOL, "hashes": PINS,
              "features": FEATURES, "min_train": 24, "window": 60, "penalty": 0.1, "models": {}}
    feature_table = [["组别", "开盘日", "特征", "波动率(%)", "训练均值(%)", "训练总体标准差(%)",
                      "标准化系数(百分点)", "预测贡献(百分点)"]]
    forecast_table = [["组别", *SYMBOLS, "开盘日", "信号日", "训练起始月首日", "最晚训练标签日", "训练月数",
                       "预测波动率(%)", "上月波动率(%)", "当月实现波动率(%)", "截距(%)"]]
    returns_table = [["日期", *SYMBOLS, *WEIGHT_SETS]]
    checks = {"reference_records": 0, "custom_records": 0, "forecasts": 0, "prefixes": 0,
              "maximum_rounding_pp": 0.0, "decimal_places": 8}
    days = market.days
    with localcontext(prec=48):
        daily = read_returns(args, days)
        streams = {name: [sum(w * v for w, v in zip(row, weights, strict=True)) / 100 for row in daily]
                   for name, weights in {**WEIGHT_SETS, **WEIGHTS}.items()}
        for i, row in enumerate(daily):
            returns_table.append([days[i + 1], *row, *(streams[key][i] for key in WEIGHT_SETS)])
        # Float control reuses the old solver, but the exported forecasts use decimal fits above.
        controls = fit_history({key: dict(zip(days[1:], map(float, arr), strict=True))
                                for key, arr in streams.items()}, CUT)
        for key, series in streams.items():
            rows, features = predictions(days, series)
            require(rows == controls["models"][key]["records"], f"{key} 与既有浮点求解器结果不一致")
            if key in WEIGHTS:
                for r in rows:
                    actual = market.signals[key][r["date"]]
                    expected = {"ai": r["forecast_pct"], "naive": r["naive_pct"]} if r["forecast_pct"] is not None else {}
                    require(actual == expected, "对照组合未复现冻结预测")
                checks["reference_records"] += len(rows)
                continue
            for month in ("2017-04", "2022-03", "2026-11"):
                end = market.months[month]
                bounded, _ = predictions(days[:end + 1], series[:end])
                prior = [{**r} for r in rows[:len(bounded)]]
                prior[-1]["realized_pct"] = None
                require(bounded == prior, f"{month} 预测依赖后续信息")
                checks["prefixes"] += 1
            checks["custom_records"] += len(rows)
            for r, (x, fit, prediction) in zip(rows, features, strict=True):
                if prediction is not None:
                    delta = float(abs(prediction - D(str(r["forecast_pct"]))))
                    checks["maximum_rounding_pp"] = max(checks["maximum_rounding_pp"], delta)
                    checks["forecasts"] += 1
                forecast_table.append([key, *WEIGHT_SETS[key], *(r[field] for field in (
                    "date", "signal", "train_start", "train_end", "train_count", "forecast_pct",
                    "naive_pct", "realized_pct", "intercept_pct"))])
                for i, label in enumerate(FEATURES):
                    feature_table.append([key, r["date"], label, x[i], *(fit[i] if fit else [None] * 3),
                                          r["contributions_pp"][i] if fit else None])
            report["models"][key] = {"weights": WEIGHT_SETS[key], "records": rows}
    report["checks"] = checks
    write_csv(out / "forecasts.csv", forecast_table)
    write_csv(out / "features.csv", feature_table)
    write_csv(out / "returns.csv", returns_table)
    write_exclusive(out / "forecasts.json", encoded(report))
    return report


def cases():
    for start, (capital, monthly), frequency, fees, funding, model, (key, weights) in product(
        HORIZONS, AMOUNTS, ("monthly", "quarterly"), ((2.5, 2.5), (5, 10)),
        ("prefunded", "open"), MODELS, WEIGHT_SETS.items()
    ):
        yield key, CustomPlan("custom", start, capital=capital, monthlyContribution=monthly,
                              frequency=frequency, commissionBp=fees[0], slippageBp=fees[1],
                              funding=funding, model=model, weights=weights)


def boundaries():
    # Real previous closes make an exact whole-lot target appear one ULP too small in binary arithmetic.
    for key, start, capital in (("W6", "2026-10", 13_296), ("W3", "2026-09", 10_848),
                                ("W7", "2020-03", 14_492), ("W4", "2025-02", 70_748)):
        yield key, "前收整手临界", CustomPlan("custom", start, start, capital=capital, monthlyContribution=0,
                                           commissionBp=0, slippageBp=0, minimum=0, weights=WEIGHT_SETS[key])
    variants = [
        ("W6", "现金与最低佣金恰好用尽", "2017-04", "2017-04", dict(capital=13_901, monthlyContribution=0,
                                                           commissionBp=0, slippageBp=0)),
        ("W4", "目标不足一手", "2023-01", CUT[:7], dict(capital=10_000, monthlyContribution=0)),
        ("W3", "首日开盘暂停", "2026-12", CUT[:7], dict(capital=10_000, monthlyContribution=1000)),
        ("W3", "拆分与季调", "2022-02", "2022-05", dict(frequency="quarterly", model="ai", budgetPct=6)),
        ("W8", "两种年化门槛", "2025-12", "2026-11", dict(model="naive", budgetPct=16)),
        ("W1", "大额月投与压力费用", "2023-01", CUT[:7], dict(capital=1_000_000, monthlyContribution=100_000,
                                                         commissionBp=50, slippageBp=50, minimum=20, budgetPct=6,
                                                         model="ai", frequency="quarterly", funding="open")),
        ("W5", "模型预热边界", "2017-03", "2017-05", dict(capital=123_456, monthlyContribution=1789, model="naive")),
        ("W2", "无手续费和追加", "2014-09", CUT[:7], dict(capital=100_000, monthlyContribution=0, commissionBp=0,
                                                      slippageBp=0, minimum=0, model="ai", budgetPct=16)),
    ]
    for key, reason, start, end, options in variants:
        yield key, reason, CustomPlan("custom", start, end, weights=WEIGHT_SETS[key], **options)


def local_market(market: Market, records: list[dict]) -> Market:
    result = copy(market)
    result.signals = {"custom": {
        r["date"]: ({"ai": r["forecast_pct"], "naive": r["naive_pct"]} if r["forecast_pct"] is not None else {})
        for r in records
    }}
    return result


def write_book(out: Path, name: str, key: str, run: dict) -> dict:
    blob = gzip.compress(encoded({"id": name, "weight_id": key, **run}), compresslevel=4, mtime=0)
    path = f"papers/{name}.json.gz"
    write_exclusive(out / path, blob)
    return {"id": name, "weight_id": key, "params": run["params"], "stats": run["stats"],
            "file": path, "sha256": sha256(blob).hexdigest()}


def boundary_report(markets: dict[str, Market], out: Path) -> list[dict]:
    records = []
    for i, (key, label, p) in enumerate(boundaries(), 1):
        m = markets[key]
        run = account(m, p)
        checks = reconcile(m, p, run)
        rec = write_book(out, f"B{i:02d}", key, run)
        records.append({**rec, "label": label, "checks": checks})
    return records


def build(args: argparse.Namespace) -> dict:
    out, m = args.output, market_from_archives(args)
    (out / "papers").mkdir(parents=True, exist_ok=False)
    # Supply exactly the frozen public lab inputs even after the live service
    # has advanced. This projection is never used by the Decimal audit below.
    raw = load_archive(args.research, PINS["research"], require_pin=True, limit=8 * 1024 * 1024)[1]["datasets"]["research.raw.v2"]
    prices = load_archive(args.prices, PINS["prices"], require_pin=True, limit=8 * 1024 * 1024)[1]["symbols"]
    study = project(raw, {s: prices[s]["east"] for s in SYMBOLS}, None, [])
    write_exclusive(out / "study.json", encoded(study))
    risk = forecast_report(args, m, out)
    markets = {k: local_market(m, v["records"]) for k, v in risk["models"].items()}
    checks = dict.fromkeys(("books", "days", "trades", "deposits", "decisions", "prefixes", "blocked", "shortfalls",
                             "max_yuan", "max_nav", "max_xnpv_yuan"), 0)
    summary = {"schema": "zhunban.custom.audit.v1", "through": CUT, "protocol": PROTOCOL, "symbols": SYMBOLS,
               "hashes": {**PINS, "forecasts": sha256(encoded(risk)).hexdigest()}, "columns": COLUMNS,
               "weights": WEIGHT_SETS, "forecast_checks": risk["checks"], "checks": checks, "runs": [],
               "boundaries": boundary_report(markets, out)}
    write_exclusive(out / "boundaries.json", encoded(summary["boundaries"]))
    rows = [["编号", "权重组", *SYMBOLS, "开始日", "截止日", "本金", "每月追加", "控仓", "风险预算(%)", "频率", "资金",
             "佣金(基点)", "滑点(基点)", "单笔最低佣金", "累计投入", "期末总资产", "净损益", "时间加权年化(%)",
             "XIRR(%)", "最大回撤(%)", "交易笔数", "佣金", "滑点", "分红", "缩量笔数", "受阻笔数",
             "日均现金占比(%)", "单笔最高成交占比(%)"]]
    for i, (key, p) in enumerate(cases(), 1):
        market = markets[key]
        run = account(market, p)
        for metric, value in reconcile(market, p, run).items():
            checks[metric] = max(checks[metric], value)
        check_prefix(market, p, run)
        checks["prefixes"] += 1
        stats = run["stats"]
        checks["books"] += 1
        checks["deposits"] += stats["contributions"]
        checks["shortfalls"] += stats["cash_shortfalls"]
        checks["days"] += stats["sessions"]
        for field in ("trades", "decisions", "blocked"):
            checks[field] += stats[field]
        name = f"C{i:04d}"
        summary["runs"].append(write_book(out, name, key, run))
        rows.append([name, key, *p.weights, stats["start"], stats["end"], p.capital, p.monthlyContribution,
                     MODELS[p.model], p.budgetPct, p.frequency, p.funding, p.commissionBp, p.slippageBp, p.minimum,
                     *(stats[k] for k in ("invested", "ending_value", "profit", "annual_pct", "xirr_pct",
                                          "drawdown_pct", "trades", "commission", "slippage", "dividends",
                                          "cash_shortfalls", "blocked", "cash_pct", "participation_pct"))])
        if i % 192 == 0:
            print(f"{i} books checked", flush=True)
    write_csv(out / "accounts.csv", rows)
    write_exclusive(out / "summary.json", encoded(summary))
    return checks


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for key in PINS:
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    print(json.dumps(build(parser.parse_args()), indent=2))


if __name__ == "__main__":
    main()
