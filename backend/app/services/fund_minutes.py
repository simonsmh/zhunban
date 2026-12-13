"""Verify ETF turnover by exchange minute against independently collected closing amounts."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import math

import httpx

from app.services.adapters import DEFAULT_HEADERS, to_tencent_symbol
from app.services.fuyao import SHANGHAI

MINUTES = tuple(f"{m // 60:02d}:{m % 60:02d}" for m in (*range(570, 691), *range(781, 901)))
SOURCE = "东方财富分时"
TENCENT = "腾讯分时"
KEY = "etf.turnover.v1"


async def fetch_minutes(client: httpx.AsyncClient, symbol: str) -> dict[str, list[str]]:
    ticker, exchange = symbol.split(".")
    market = 1 if exchange == "SH" else 0
    try:
        response = await client.get(
            "https://push2his.eastmoney.com/api/qt/stock/trends2/get",
            params={"secid": f"{market}.{ticker}", "ndays": 5, "iscr": 0, "iscca": 0,
                    "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57,f58"},
            headers=DEFAULT_HEADERS, timeout=9,
        )
        response.raise_for_status()
        data = response.json()["data"]
        if data["code"] != ticker or data["market"] != market:
            return {}
        days = {}
        for row in data["trends"]:
            days.setdefault(row[:10], []).append(row)
        return days
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return {}


def verified_turnover(rows: list[str], day: str, closing_amount: float, closing_price: float | None) -> list[float]:
    """Sum per-minute turnover, never estimated price times shares. Reject missing minutes and amount mismatches."""
    if len(rows) != len(MINUTES) or not closing_amount or closing_amount <= 0:
        return []
    result = []
    running = 0.0
    try:
        for stamp, row in zip(MINUTES, rows):
            fields = row.split(",")
            if fields[0] != f"{day} {stamp}":
                return []
            value = float(fields[6])
            if not math.isfinite(value) or value < 0:
                return []
            running += value
            result.append(running)
        price = float(rows[-1].split(",")[2])
        if not math.isfinite(price) or (closing_price and abs(price - closing_price) > 0.00051):
            return []
    except (IndexError, ValueError, TypeError):
        return []
    return result if _matches(running, closing_amount) else []


def _matches(running: float, closing_amount: float) -> bool:
    # Per-minute amounts are rounded to yuan. Also cap the relative error for illiquid funds.
    gap = abs(running - closing_amount)
    return gap <= max(250, closing_amount * 0.000001) and gap / closing_amount <= 0.001


def baseline(archive: dict, symbol: str, stamp: datetime) -> tuple[float, str] | None:
    """Use the latest completed minute, never a later minute, within the 60-second tolerance."""
    day = stamp.date().isoformat()
    series = archive.get("days", {}).get(day, {}).get(symbol)
    if not series or len(series) != len(MINUTES):
        return None
    latest = stamp.replace(second=0, microsecond=0)
    for t in (latest, latest - timedelta(minutes=1)):
        hm = t.strftime("%H:%M")
        if hm in MINUTES and (stamp - t).total_seconds() <= 60:
            amount = series[MINUTES.index(hm)]
            if amount > 0:
                return amount, t.astimezone(SHANGHAI).isoformat()
    return None


def confirms_session(rows: list[str], stamp: datetime) -> bool:
    """Fuyao's fund snapshot timestamp can be request time. Require a dated, active reference."""
    if not rows:
        return False
    try:
        latest = datetime.strptime(rows[-1][:16], "%Y-%m-%d %H:%M").replace(tzinfo=SHANGHAI)
        if latest.date() != stamp.date() or not -60 <= (stamp - latest).total_seconds() <= 90:
            return False
        return any(float(row.split(",")[6]) > 0 for row in rows[-2:])
    except (IndexError, TypeError, ValueError):
        return False


async def tencent_sessions(client: httpx.AsyncClient, symbol: str) -> dict[str, list[str]]:
    code = to_tencent_symbol(symbol)
    try:
        response = await client.get("https://web.ifzq.gtimg.cn/appstock/app/day/query",
                                    params={"code": code}, headers=DEFAULT_HEADERS, timeout=6)
        response.raise_for_status()
        payload = response.json()
        if payload["code"] != 0:
            return {}
        sessions = {}
        for item in payload["data"][code]["data"]:
            day = date.fromisoformat(item["date"]).isoformat()
            if day in sessions:
                return {}
            if isinstance(item["data"], list):
                sessions[day] = item["data"]
        return sessions
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return {}


def tencent_turnover(rows: list[str], closing_amount: float, closing_price: float | None) -> list[float]:
    """Tencent supplies cumulative yuan, a duplicate lunch marker and a separate after-hours session."""
    if not closing_amount or closing_amount <= 0:
        return []
    result = []
    try:
        for row in rows:
            stamp, price, _, amount, *_ = row.split()
            if stamp == "1300" or stamp > "1500":
                continue
            if len(result) >= len(MINUTES) or stamp != MINUTES[len(result)].replace(":", ""):
                return []
            number = float(amount)
            if not math.isfinite(number) or number < (result[-1] if result else 0):
                return []
            result.append(number)
            if stamp == "1500":
                close = float(price)
                if not math.isfinite(close) or close <= 0 or (closing_price and abs(close - closing_price) > .00051):
                    return []
    except (ValueError, TypeError, AttributeError):
        return []
    return result if len(result) == len(MINUTES) and _matches(result[-1], closing_amount) else []


def origin(archive: dict, day: str, symbol: str) -> str:
    # The first archive version contained only Eastmoney, without per-day source labels.
    return archive.get("sources", {}).get(day, {}).get(symbol, SOURCE)


async def dated_quotes(client: httpx.AsyncClient, symbols: list[str]) -> dict[str, dict]:
    """Obtain exchange-dated ETF quotes. Keep the three decimal places, unlike A-share order books."""
    codes = {to_tencent_symbol(s): s for s in symbols}
    try:
        response = await client.get("https://qt.gtimg.cn/q=" + ",".join(codes),
                                    headers={"User-Agent": DEFAULT_HEADERS["User-Agent"]}, timeout=4)
        response.raise_for_status()
    except httpx.HTTPError:
        return {}
    result = {}
    for line in response.content.decode("gbk", errors="replace").splitlines():
        try:
            ticker, raw = line.split('="', 1)
            code = ticker.removeprefix("v_")
            fields = raw.split("~")
            if code not in codes or fields[2] != code[2:]:
                continue
            stamp = datetime.strptime(fields[30], "%Y%m%d%H%M%S").replace(tzinfo=SHANGHAI)
            opening, last, prior, amount = map(float, (fields[5], fields[3], fields[4], fields[35].split("/")[2]))
            if all(math.isfinite(v) and v > 0 for v in (opening, last, prior, amount)):
                result[codes[code]] = {"timestamp": stamp, "open": opening, "price": last,
                                       "previous": prior, "amount": amount}
        except (IndexError, ValueError, TypeError):
            continue
    return result
