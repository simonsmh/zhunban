"""Single immutable set of confirmed daily closes and matched intraday turnover series."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite

from app.services.fund_minutes import MINUTES


@dataclass(frozen=True)
class ChartPack:
    version: str
    payload: bytes


def _deltas(values: list, scale: int) -> list[int | None]:
    result, prior = [], 0
    for value in values:
        if value is None:
            result.append(None)
            continue
        if not isfinite(value) or value < 0:
            raise ValueError("无效价格或累计成交额")
        current = round(value * scale)
        if current / scale != value or current > 2**53 - 1:
            raise ValueError("超出浏览器可无损还原的精度")
        result.append(current - prior)
        prior = current
    return result


def encode_charts(charts: dict) -> ChartPack:
    """Preserve missing observation dates. Never interpolate holidays, suspensions or pre-listing dates."""
    days = sorted({day for row in charts.values() for day, _ in row["points"]})
    series = {}
    sessions = None
    for code, row in charts.items():
        prices = dict(row["points"])
        if len(prices) != len(row["points"]):
            raise ValueError("日线包含重复日期")
        entry = {"source": row["source"], "milli": _deltas([prices.get(day) for day in days], 1000)}
        if tape := row.get("turnover"):
            dates = [tape["previous"], tape["day"]]
            if (sessions and sessions != dates or tuple(tape["times"]) != MINUTES
                    or len(tape["prior"]) != len(MINUTES) or len(tape["latest"]) != len(MINUTES)):
                raise ValueError("成交额时点与交易日不一致")
            sessions = dates
            entry["cents"] = {"prior": _deltas(tape["prior"], 100), "latest": _deltas(tape["latest"], 100),
                              "source": tape["source"]}
        series[code] = entry
    data = {"days": days, "series": series, "sessions": sessions, "times": MINUTES}
    raw = json.dumps(data, allow_nan=False, separators=(",", ":"), ensure_ascii=False).encode()
    version = sha256(raw).hexdigest()
    body = b'{"version":"' + version.encode() + b'","data":' + raw + b'}'
    return ChartPack(version, body)
