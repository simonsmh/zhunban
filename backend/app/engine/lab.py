"""Read-only view for the interactive lab. No portfolio or account data enters this projection."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

from app.engine.annual import BENCHMARK
from app.engine.fixed import ALTERNATIVE, ETF, HALT, SPLIT_DAY
from app.engine.risk_model import CUT, PRIOR, fit_history, price_returns
from app.services.research_data import data_digest

PRICE_KEY = "lab.prices.v1"
SYMBOLS = tuple(ALTERNATIVE)
BAR_HASH = "6811fa039ec0a0a47b06e20a5f7bba825eb23985924f7c4faa1ab3c966f153bc"
RAW_HASH = "d3d925d7d29bdf419349d7c3c647997cb255034157b09ec782106339dc3cfc08"
MODEL_HISTORY_HASH = "dc5febfc3cd609144acd5fcea9a990dd8bb429be7d8b80f5b78e3856c91695a3"
DURABILITY_HASH = "abc64abbf4a4f462e991bfefbb9c02e92c4c74069f2d1b3928210bf9f854c36e"


def digest(value: dict) -> str:
    return sha256(json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def validate_prices(bars: dict) -> None:
    if digest(bars) != BAR_HASH:
        raise ValueError("四只 ETF 的历史量价摘要不匹配，保留已核验版本")


def _extend(raw: dict, prices: dict, pair: dict | None) -> tuple[dict, str]:
    """Extend only via the validated paired report. Missing new volumes remain unknown."""
    bars = {s: dict(prices[s]) for s in SYMBOLS}
    if not pair or pair["through"] <= CUT or pair["plan"]["signal"] != CUT:
        return bars, CUT
    through = pair["through"]
    if (pair["plan"]["base_hash"] != RAW_HASH or through > raw["end"]
            or pair["data_hash"] != data_digest(raw["assets"], through)
            or pair["bars"][CUT][:2] != bars[ETF][CUT][:2]):
        raise ValueError("已登记观察与历史的接续点不符")
    for day in sorted(pair["bars"]):
        if day <= CUT:
            continue
        for s in SYMBOLS:
            if s == ETF:
                bars[s][day] = pair["bars"][day][:3]
            else:
                # No turnover is inferred from price data.
                bars[s][day] = [*raw["assets"][s]["bars"][day][:2], None]
    return bars, through


def project(raw: dict, prices: dict, pair: dict | None, openings: list[dict]) -> dict:
    """Publish only closes, cash events and the opens and amounts needed at month boundaries."""
    validate_prices(prices)
    assets = raw["assets"]
    if raw["end"] < CUT or data_digest(assets, CUT) != RAW_HASH or data_digest(assets) != raw["hash"]:
        raise ValueError("六只 ETF 的原始历史、分红或折算记录已变化")
    body = (Path(__file__).resolve().parents[1] / "data" / "durability.json").read_bytes()
    if sha256(body).hexdigest() != DURABILITY_HASH:
        raise ValueError("长期研究摘要不匹配")
    durability = json.loads(body)
    bars, through = _extend(raw, prices, pair)
    history = price_returns(assets, bars, through)
    risk = fit_history(history, through)
    if through == CUT and digest(risk) != "b3561bda2659675ddf880a87123e16320802e58d4face63ee4dea35e1d41b9c1":
        raise ValueError("预测结果与冻结的模型记录不符")
    # Only the final, then-unfinished December label can be filled in by a subsequent month.
    # Neither a refit on longer history nor an import may revise previously published predictions.
    frozen = {}
    for name, model in risk["models"].items():
        rows = [r for r in model["records"] if r["date"] <= CUT]
        rows[-1] = {**rows[-1], "realized_pct": None}
        frozen[name] = rows
    if digest(frozen) != MODEL_HISTORY_HASH:
        raise ValueError("历史预测或已结束月份的实际波动有变化")
    days = sorted(bars[BENCHMARK])
    regular = {item["session"] for item in openings}
    cross = {item["session"] for item in (pair or {}).get("openings", [])}
    closes, entries, dividends = [], [], {}
    for i, day in enumerate(days):
        if i == 0 and day != PRIOR:
            raise ValueError("缺少期初前收")
        # The single 513500 suspension has no market bar. The ledger handles its split.
        closes.append([day, *(None if day == SPLIT_DAY and s == ETF else bars[s][day][1] for s in SYMBOLS)])
        if i and days[i - 1][:7] != day[:7]:
            eligible = [not (s == ETF and day == HALT) and
                        (day <= CUT or day in (cross if s == ETF else regular)) for s in SYMBOLS]
            entries.append({"index": i, "open": [bars[s][day][0] for s in SYMBOLS],
                            "amount": [bars[s][day][2] for s in SYMBOLS], "eligible": eligible})
        for j, s in enumerate(SYMBOLS):
            if s != ETF and (event := assets[s]["dividends"].get(day)):
                # Per-share amounts are published in decimal yuan. Do not carry representation noise.
                dividends.setdefault(day, []).append([j, round(event[0], 10), event[1]])
    if any([closes[e["index"]][0] for e in entries] != [r["date"] for r in model["records"]]
           for model in risk["models"].values()):
        raise ValueError("预测月份与调仓月份不一致")
    return {"schema": "zhunban.lab.v1", "through": through, "origin": CUT, "symbols": SYMBOLS,
            "prices_hash": BAR_HASH, "data_hash": data_digest(assets, through),
            "pair_hash": pair["hash"] if pair and through > CUT else None,
            "closes": closes, "entries": entries, "dividends": dividends, "split": SPLIT_DAY,
            "risk": risk, "durability": durability}
