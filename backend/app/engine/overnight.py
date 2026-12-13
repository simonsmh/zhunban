"""Descriptive price changes after a confirmed limit event, independent of the minute simulator."""
from __future__ import annotations

from collections import Counter
from decimal import Decimal as D
from math import isfinite
from statistics import fmean, median

from app.engine.calculator import calc_limit_down_price, calc_limit_up_price

HORIZONS = (5, 20, 60)
LABELS = {
    "conflict": "两池名单重叠", "missing": "日线缺失或停牌", "action": "复权差异或超出涨跌幅范围",
    "pool": "名单价格与日线不符", "ambiguous": "收盘状态不明", "no_touch": "未核实触板",
}


def _valid(bar: list | None) -> bool:
    # Raw O/H/L/C, volume, turnover, independently requested adjusted close.
    return bool(bar and len(bar) == 7
                and all(type(n) in (int, float) and isfinite(n) and n > 0 for n in bar)
                and all(abs(n - round(n, 2)) < 1e-7 for n in bar[:4])
                and bar[2] <= min(bar[0], bar[3]) <= max(bar[0], bar[3]) <= bar[1])


def _changed(prev: list, bar: list) -> bool:
    # Conservative screen for a distribution, conversion, ST change or inconsistent adjusted series.
    return (abs((prev[3] - prev[6]) - (bar[3] - bar[6])) > .001
            or D(str(bar[1])) > calc_limit_up_price(prev[3])
            or D(str(bar[2])) < calc_limit_down_price(prev[3]))


def _at_limit(prev: list, bar: list) -> int:
    opened = D(str(bar[0]))
    return int(opened == calc_limit_up_price(prev[3])) - int(opened == calc_limit_down_price(prev[3]))


def _observe(item: dict, bars: list) -> dict:
    previous, signal, next_day, following = bars
    if not all(_valid(b) for b in bars[:3]):
        return {"skip": "missing"}
    if _changed(previous, signal) or _changed(signal, next_day):
        return {"skip": "action"}
    if not item["price"] or abs(item["price"] - signal[3]) > .00001:
        return {"skip": "pool"}
    ceiling = float(calc_limit_up_price(previous[3]))
    if signal[1] != ceiling:
        return {"skip": "no_touch"}
    if (signal[3] == ceiling) != item["sealed"]:
        return {"skip": "ambiguous"}
    observation = {
        "previous_close": previous[3], "limit": ceiling, "close": signal[3],
        "next_open": next_day[0], "next_limit": _at_limit(signal, next_day),
        "next_close": next_day[3], "gap": round(100 * (next_day[0] / signal[3] - 1), 6),
    }
    if not _valid(following):
        observation["follow_skip"] = "missing"
    elif _changed(next_day, following):
        observation["follow_skip"] = "action"
    else:
        observation.update(following_open=following[0], following_limit=_at_limit(next_day, following),
                           follow=round(100 * (following[0] / next_day[0] - 1), 6))
    return observation


def observe(session: dict) -> list[dict]:
    counts = Counter(s["symbol"] for s in session["candidates"])
    rows = []
    for item in session["candidates"]:
        symbol = item["symbol"]
        observation = ({"skip": "conflict"} if counts[symbol] != 1
                       else _observe(item, session["prices"][symbol]))
        rows.append({**item, **observation})
    return rows


def _stats(values: list[float]) -> dict:
    return {
        "n": len(values), "mean": round(fmean(values), 4) if values else None,
        "median": round(median(values), 4) if values else None,
        "positive": sum(value > 0 for value in values), "loss5": sum(value <= -5 for value in values),
    }


def summarize(samples: list[tuple[dict, list[dict]]], metric: str) -> dict:
    field = "gap" if metric == "gap" else "follow"
    all_rows, daily = [], []
    for day, rows in samples:
        usable = [r for r in rows if field in r and (metric != "unlocked" or not r["next_limit"])]
        all_rows.extend(usable)
        daily.append({
            "day": day["days"][1], "next": day["days"][2], "following": day["days"][3],
            **{key: _stats([r[field] for r in usable if r["sealed"] == sealed])
               for key, sealed in (("sealed", True), ("broken", False))},
        })
    groups = {}
    for key, flag in (("sealed", True), ("broken", False)):
        entries = [r for r in all_rows if r["sealed"] == flag]
        changes = [r[field] for r in entries]
        days = [r[key]["mean"] for r in daily if r[key]["n"]]
        groups[key] = {
            **_stats(changes), "num_days": len(days), "day_mean": round(fmean(days), 4) if days else None,
            "open_up": sum(row["next_limit"] == 1 for row in entries),
            "open_down": sum(row["next_limit"] == -1 for row in entries),
            "later_down": sum(row.get("following_limit") == -1 for row in entries) if field == "follow" else None,
        }
    paired = [r["sealed"]["mean"] - r["broken"]["mean"] for r in daily if r["sealed"]["n"] and r["broken"]["n"]]
    return {"days": daily, "groups": groups, "difference": _stats(paired), "n": len(all_rows)}


def make_report(observations: list[tuple[dict, list[dict]]]) -> dict:
    if not observations:
        raise ValueError("尚无完整的隔夜样本")
    windows = {}
    for horizon in sorted({len(observations), *(h for h in HORIZONS if h <= len(observations))}):
        samples = observations[-horizon:]
        rows = [row for _, day in samples for row in day]
        skipped = Counter(row["skip"] for row in rows if "skip" in row)
        follow_skipped = Counter(row["follow_skip"] for row in rows if "follow_skip" in row)
        windows[str(horizon)] = {
            "start": samples[0][0]["days"][1], "end": samples[-1][0]["days"][1],
            "count": len(samples), "candidates": len(rows),
            "excluded": {LABELS[k]: v for k, v in skipped.items()},
            "follow_excluded": {LABELS[k]: v for k, v in follow_skipped.items()},
            "metrics": {k: summarize(samples, k) for k in ("gap", "follow", "unlocked")},
        }
    return {"through": observations[-1][0]["days"][3], "windows": windows}
