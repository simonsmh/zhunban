"""Offline monthly risk forecasts. Only observations before the issue date enter a fit."""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass
from hashlib import sha256
import json
from math import fsum, isfinite, sqrt, sumprod
from pathlib import Path
from statistics import fmean, pstdev, stdev

from app.archive_io import load_archive, write_csv, write_exclusive
from app.engine.annual import BENCHMARK
from app.engine.fixed import ALTERNATIVE, BASE, ETF, SPLIT_DAY
from app.services.research_data import data_digest

PROTOCOL = "d48bd9e0bd63217c30bcedf0b1f30650b6ecf28d112eff7a951cc8827f6b95d4"
RESEARCH_HASH = "88fa976839d8c0356b12634812edb370ae5113da8e6d6c02bb2b33493beb8417"
PRICE_HASH = "c69113fd6e7ff91ee283084655dca2bf652e2b7841c91d91522fd19169b18b39"
PRICE_CONTENT = "b09db82582c5d197084683e396753fd18e390460f6aa36329a5f2f27eb7e34aa"
PRIOR, CUT = "2014-08-29", "2026-12-11"
MIXES = {"base": BASE, "cross": ALTERNATIVE}
FEATURES = ("week", "month", "quarter", "half_year")
MIN_TRAIN, WINDOW, PENALTY, TARGET_PCT = 24, 60, 0.1, 10.0


def _require(condition: bool, problem: str) -> None:
    if not condition:
        raise ValueError(problem)


def _returns(research: dict, prices: dict) -> dict[str, dict[str, float]]:
    """Gross total return on a constant-weight risk proxy, independent of execution."""
    raw = research["datasets"]["research.raw.v2"] if "datasets" in research else research
    assets = raw["assets"]
    # Also verify decoded inputs when this is called without the command-line archive loader.
    price_body = json.dumps(prices, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    _require(sha256(price_body).hexdigest() == PRICE_CONTENT and prices["schema"] == "zhunban.principal.v1"
             and prices["through"] == raw["end"] == CUT
             and prices["base_hash"] == raw["hash"] == data_digest(assets), "冻结量价与分红归档不匹配")
    bars = {s: data["east"] for s, data in prices["symbols"].items()}
    return price_returns(assets, bars, CUT)


def price_returns(assets: dict, bars: dict, through: str) -> dict[str, dict[str, float]]:
    """Risk series for a verified history, optionally extended by checked paired observations."""
    days = sorted(d for d in assets[BENCHMARK]["bars"] if PRIOR <= d <= through)
    _require(days and days[0] == PRIOR and days[-1] == through and set(bars) == set(ALTERNATIVE), "行情范围不符")
    for symbol, quotes in bars.items():
        expected = set(days) - ({SPLIT_DAY} if symbol == ETF else set())
        _require(set(quotes) == expected, f"{symbol} 日线日期不符")
        if symbol != ETF:
            _require(not assets[symbol]["splits"]
                     and all(assets[symbol]["bars"][d] == row[:2] for d, row in quotes.items()),
                     f"{symbol} 存在未处理的折算或行情差异")
    last = {s: quotes[PRIOR][1] for s, quotes in bars.items()}
    result = {name: {} for name in MIXES}
    for day in days[1:]:
        returns = {}
        for symbol, quotes in bars.items():
            if symbol == ETF and day == SPLIT_DAY:
                # 2-for-1 on the suspended session. No new quote or loss of economic value.
                last[symbol] /= 2
                returns[symbol] = 0.0
                continue
            close = quotes[day][1]
            event = assets[symbol]["dividends"].get(day) if symbol != ETF else None
            dividend = 0.0
            if event is not None:
                dividend, pay_day = event
                _require(isfinite(dividend) and dividend > 0 and pay_day >= day, "分红日期或金额异常")
            change = (close + dividend) / last[symbol] - 1
            _require(-0.25 < change < 0.25, f"{symbol} {day} 收盘跳变，需核对公司行动")
            returns[symbol], last[symbol] = change, close
        for name, weights in MIXES.items():
            result[name][day] = fsum(weight * returns[s] for s, weight in weights.items())
    return result


def _volatility_pct(daily: list[float]) -> float:
    return stdev(daily) * sqrt(252) * 100


@dataclass(frozen=True)
class _Month:
    start: str
    end: str
    features: tuple[float, ...]
    realized: float


@dataclass(frozen=True)
class _Fit:
    intercept: float
    means: list[float]
    scales: list[float]
    slopes: list[float]
    contributions: list[float]


def _ridge(train: deque[_Month], current: tuple[float, ...]) -> _Fit:
    """Centered features and response leave the intercept unpenalized."""
    columns = list(zip(*(row.features for row in train), strict=True))
    means, scales = [fmean(x) for x in columns], [pstdev(x) for x in columns]
    z = [[(value - mu) / sd if sd else 0.0 for value in col]
         for col, mu, sd in zip(columns, means, scales, strict=True)]
    intercept = fmean(row.realized for row in train)
    y = [row.realized - intercept for row in train]

    # Solve (Z'Z + n * penalty * I) b = Z'y via Cholesky. The ridge term makes
    # this four-dimensional matrix positive definite even for collinear features.
    size = len(columns)
    lower = [[0.0] * size for _ in range(size)]
    intermediate = []
    for i in range(size):
        for j in range(i + 1):
            dot = sumprod(z[i], z[j]) - sumprod(lower[i][:j], lower[j][:j])
            lower[i][j] = sqrt(dot + len(train) * PENALTY) if i == j else dot / lower[j][j]
        intermediate.append((sumprod(z[i], y) - sumprod(lower[i][:i], intermediate)) / lower[i][i])
    slopes = [0.0] * size
    for i in reversed(range(size)):
        upper = fsum(lower[j][i] * slopes[j] for j in range(i + 1, size))
        slopes[i] = (intermediate[i] - upper) / lower[i][i]
    contributions = [b * (x - mu) / sd if sd else 0.0
                     for x, mu, sd, b in zip(current, means, scales, slopes, strict=True)]
    return _Fit(intercept, means, scales, slopes, contributions)


def _round(x: float | None) -> float | None:
    return None if x is None else round(x, 8)


def _walk_forward(returns: dict[str, float], audit: list | None = None) -> list[dict]:
    """At a month boundary, settle last month's label before issuing the next forecast."""
    history, records = [], []
    train: deque[_Month] = deque(maxlen=WINDOW)
    prior, month_start, features = PRIOR, 0, None
    for day, change in returns.items():
        _require(prior < day, "交易日顺序错误")
        if prior[:7] != day[:7]:
            previous = _volatility_pct(history[month_start:]) if records else None
            if records:
                records[-1]["realized_pct"] = _round(previous)
                if features is not None:
                    train.append(_Month(records[-1]["date"], prior, features, previous))
            month_start = len(history)
            values = (_volatility_pct(history[-5:]) if len(history) >= 5 else None, previous,
                      _volatility_pct(history[-63:]) if len(history) >= 63 else None,
                      _volatility_pct(history[-126:]) if len(history) >= 126 else None)
            features = values if None not in values else None
            fit = None
            if features is not None and len(train) >= MIN_TRAIN:
                _require(train[-1].end == prior < day, "训练标签超出信号日")
                fit = _ridge(train, features)
            forecast = max(0.0, fit.intercept + fsum(fit.contributions)) if fit else None
            records.append({
                "date": day, "signal": prior, "train_count": len(train),
                "train_start": train[0].start if train else None, "train_end": train[-1].end if train else None,
                "forecast_pct": _round(forecast), "naive_pct": _round(previous), "realized_pct": None,
                "intercept_pct": _round(fit.intercept) if fit else None,
                "contributions_pp": [_round(x) for x in fit.contributions] if fit else None,
            })
            if audit is not None:
                audit.append((values, fit))
        # Even the first return in the target month is unavailable to its own predictor.
        history.append(change)
        prior = day
    return records


def _summary(records: list[dict], since: str = "") -> dict:
    rows = [r for r in records if r["date"] >= since and r["forecast_pct"] is not None
            and r["naive_pct"] is not None and r["realized_pct"] is not None]
    ai = [r["forecast_pct"] - r["realized_pct"] for r in rows]
    naive = [r["naive_pct"] - r["realized_pct"] for r in rows]

    def errors(values: list[float]) -> dict:
        return {
            "mae_pp": _round(fmean(abs(x) for x in values)),
            "rmse_pp": _round(sqrt(fmean(x * x for x in values))),
            "bias_pp": _round(fmean(values)),
        }

    return {
        "count": len(rows), "first": rows[0]["date"] if rows else None, "last": rows[-1]["date"] if rows else None,
        "ai": errors(ai) if rows else None, "naive": errors(naive) if rows else None,
        "wins": sum(abs(a) < abs(b) for a, b in zip(ai, naive, strict=True)),
    }


def build_risk_model(research: dict, prices: dict, *, audit: dict | None = None) -> dict:
    """Small browser export. The CLI separately retains the unrounded fit details."""
    return fit_history(_returns(research, prices), CUT, audit=audit)


def fit_history(history: dict[str, dict[str, float]], through: str, *, audit: dict | None = None) -> dict:
    models = {}
    for name, returns in history.items():
        details = [] if audit is not None else None
        records = _walk_forward(returns, details)
        models[name] = {"records": records, "summary": _summary(records),
                        "since2023": _summary(records, "2023-01-01")}
        if audit is not None:
            audit[name] = details
    return {
        "schema": "zhunban.risk.v1", "through": through, "protocol": PROTOCOL,
        "target_pct": TARGET_PCT, "min_train": MIN_TRAIN, "window": WINDOW, "penalty": PENALTY,
        "features": list(FEATURES), "models": models,
    }


def _save(report: dict, audit: dict, output: Path) -> None:
    months = [["组合", "预测月首交易日", "信号日", "训练起始月首日", "最晚训练标签日", "训练月数",
               "预测波动率(%)", "上月波动率(%)", "当月实现波动率(%)", "AI误差(百分点)", "上月法误差(百分点)",
               "截距(%)", "5日贡献(百分点)", "上月贡献(百分点)", "63日贡献(百分点)", "126日贡献(百分点)"]]
    factors = [["组合", "预测月首交易日", "信号日", "特征", "特征值(%)", "训练均值(%)", "训练总体标准差(百分点)",
                "标准化斜率(百分点)", "本次贡献(百分点)"]]
    for name, model in report["models"].items():
        for r, (values, fit) in zip(model["records"], audit[name], strict=True):
            key = [name, r["date"], r["signal"]]
            ai, naive, realized = r["forecast_pct"], r["naive_pct"], r["realized_pct"]
            paired = ai is not None and realized is not None
            months.append([*key, r["train_start"], r["train_end"], r["train_count"], ai, naive, realized,
                           _round(ai - realized) if paired else None, _round(naive - realized) if paired else None,
                           r["intercept_pct"], *(r["contributions_pp"] or [None] * len(FEATURES))])
            for i, label in enumerate(FEATURES):
                details = [fit.means[i], fit.scales[i], fit.slopes[i], fit.contributions[i]] if fit else [None] * 4
                factors.append([*key, label, values[i], *details])
    output.mkdir(parents=True, exist_ok=False)
    write_csv(output / "risk-monthly.csv", months)
    write_csv(output / "risk-factors.csv", factors)
    encoded = json.dumps(report, allow_nan=False, separators=(",", ":")).encode()
    write_exclusive(output / "risk-model.json", encoded)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research", type=Path, required=True)
    parser.add_argument("--prices", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    _, research = load_archive(args.research, RESEARCH_HASH, require_pin=True, limit=8 * 1024 * 1024)
    _, prices = load_archive(args.prices, PRICE_HASH, require_pin=True, limit=8 * 1024 * 1024)
    audit = {}
    report = build_risk_model(research, prices, audit=audit)
    _save(report, audit, args.output)
    print(json.dumps({k: {p: v[p] for p in ("summary", "since2023")} for k, v in report["models"].items()},
                     indent=2))


if __name__ == "__main__":
    main()
