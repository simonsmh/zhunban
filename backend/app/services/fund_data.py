"""Provider boundary for ETF observations and research. All dates are Shanghai sessions."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
import math
from typing import Any

import httpx

from app.services.adapters import DEFAULT_HEADERS, to_tencent_symbol
from app.services.data_sources import Basis, Provider, closed_session, first_accepted
from app.services.fuyao import FuyaoMarketData, SHANGHAI, _items, _shanghai_datetime


@dataclass(frozen=True, slots=True)
class Bar:
    day: str
    open: float
    close: float
    amount: float

    def as_row(self) -> dict[str, Any]:
        return asdict(self)


def _bar(day: str, opening: Any, close: Any, amount: Any) -> Bar | None:
    try:
        row = Bar(date.fromisoformat(day).isoformat(), float(opening), float(close), float(amount))
    except (ValueError, TypeError, OverflowError):
        return None
    if not all(math.isfinite(x) and x > 0 for x in (row.open, row.close, row.amount)):
        return None
    return row


async def east_bars(client: httpx.AsyncClient, symbol: str, start: date, end: date, *, adjusted: bool) -> list[Bar]:
    """Request the entire series in one basis. Never splice raw and adjusted prices."""
    ticker, exchange = symbol.split(".")
    basis = Basis.ADJUSTED if adjusted else Basis.RAW
    params = {
        "secid": f"{1 if exchange == 'SH' else 0}.{ticker}", "klt": 101, "fqt": int(basis == Basis.ADJUSTED),
        "fields1": "f1,f2,f3,f4,f5,f6", "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
        "beg": start.strftime("%Y%m%d"), "end": end.strftime("%Y%m%d"), "lmt": 5000,
    }
    try:
        response = await client.get("https://push2his.eastmoney.com/api/qt/stock/kline/get",
                                    params=params, headers=DEFAULT_HEADERS, timeout=10)
        response.raise_for_status()
        data = response.json()["data"]
        if data["code"] != ticker or data["market"] != (1 if exchange == "SH" else 0):
            return []
        rows = []
        for raw in data["klines"]:
            parts = raw.split(",")
            bar = _bar(parts[0], parts[1], parts[2], parts[6])
            if bar and start.isoformat() <= bar.day <= end.isoformat():
                rows.append(bar)
        return rows if all(a.day < b.day for a, b in zip(rows, rows[1:])) else []
    except (httpx.HTTPError, TypeError, ValueError, KeyError, IndexError, AttributeError):
        return []


async def tencent_unadjusted(client: httpx.AsyncClient, symbol: str, start: date,
                             end: date) -> dict[str, tuple[float, float]]:
    """Only explicit raw 'day' bars. The similarly named 'qfqday' fields can change after distributions."""
    code = to_tencent_symbol(symbol)
    first, last = start.isoformat(), end.isoformat()
    response = await client.get("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
                                params={"param": f"{code},day,{first},{last},640,"},
                                headers=DEFAULT_HEADERS, timeout=8)
    response.raise_for_status()
    data = response.json()
    if data["code"] != 0:
        raise ValueError("腾讯不复权日线暂不可用")
    prices = {}
    previous = ""
    for row in data["data"][code]["day"]:
        day = date.fromisoformat(row[0]).isoformat()
        opening, close = float(row[1]), float(row[2])
        if (not first <= day <= last or previous >= day
                or not all(math.isfinite(p) and p > 0 for p in (opening, close))):
            raise ValueError("腾讯不复权报价日期或价格无效")
        previous = day
        prices[day] = (opening, close)
    return prices


async def fund_bars(client: httpx.AsyncClient, api: FuyaoMarketData, symbol: str,
                    start: date, end: date) -> tuple[str, list[Bar]]:
    data = await api._get(client, "/api/fund/market/historical", {
        "thscode": symbol, "interval": "1d",
        "start": int(datetime.combine(start, time.min, SHANGHAI).timestamp() * 1000),
        "end": int(datetime.combine(end, time(15, 0), SHANGHAI).timestamp() * 1000),
    })
    rows = []
    if data.get("thscode") == symbol and data.get("interval") == "1d":
        for raw in _items(data):
            day = _shanghai_datetime(raw.get("date_ms"))
            if day and start <= day.date() <= end:
                bar = _bar(day.date().isoformat(), raw.get("open_price"), raw.get("close_price"), raw.get("turnover"))
                if bar:
                    rows.append(bar)
    rows.sort(key=lambda row: row.day)
    # Fuyao fund charts are provider-adjusted, not raw execution prices. Keep
    # the whole display series per provider, including its own older history.
    async def primary() -> list[Bar]:
        return rows if (len(rows) >= 2 and rows[-1].day == end.isoformat()
                        and all(a.day < b.day for a, b in zip(rows, rows[1:]))) else []

    found = await first_accepted((Provider.FUYAO, primary),
                                 (Provider.EASTMONEY, lambda: east_bars(client, symbol, start, end, adjusted=True)),
                                 accept=bool)
    if found and found[0] == Provider.EASTMONEY:
        return "东方财富", found[1]
    return "同花顺扶摇", rows


async def trading_calendar(client: httpx.AsyncClient, api: FuyaoMarketData, now: datetime) -> tuple[str, list[date]]:
    start = now.date() - timedelta(days=30)
    days = sorted(await api.trading_days(client, start, now.date() + timedelta(days=21)))
    known = [day for day in days if day <= now.date()]
    if len(known) >= 2 and (now.date() - known[-1]).days <= 14:
        return "同花顺交易日历", days
    reference = await east_bars(client, "510300.SH", start, now.date(), adjusted=False)
    return "东方财富 · 510300 成交日", [date.fromisoformat(r.day) for r in reference]


def closed_sessions(days: list[date], now: datetime) -> list[date]:
    return [day for day in days if closed_session(day, now)]
