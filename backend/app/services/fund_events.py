"""Dated notices. A four-decimal summary is insufficient to settle split units."""
from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import json
from pathlib import Path

EVENTS = json.loads((Path(__file__).parents[1] / "data/etf_events.json").read_text(encoding="utf-8"))
SPLITS = {(item["symbol"], item["date"]): item for item in EVENTS["splits"]}
SUSPENSIONS = {(item["symbol"], day): item for item in EVENTS["suspensions"] for day in item["dates"]}
RETIRED = {item["symbol"]: item for item in EVENTS["retired"]}


def verified_splits(symbol: str, observed: dict, start: str, end: str) -> dict:
    expected = {day: split["ratio"] for (code, day), split in SPLITS.items() if code == symbol and start <= day <= end}
    if observed.keys() != expected.keys() or any(abs(observed[d] - v) > 0.00005001 for d, v in expected.items()):
        raise ValueError(f"{symbol} 份额变动与已核验的公告不符，请核对比例及零碎份额规则")
    return expected


def split_units(units: int, symbol: str, day: str, ratio: float) -> int:
    event = SPLITS.get((symbol, day))
    if not event or event["ratio"] != ratio or event["rounding"] not in {"ceil", "floor"}:
        raise ValueError(f"{symbol} {day} 拆分未核验")
    mode = ROUND_CEILING if event["rounding"] == "ceil" else ROUND_FLOOR
    return int((Decimal(units) * Decimal(str(ratio))).to_integral_value(rounding=mode))
