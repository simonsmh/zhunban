"""Append verified raw ETF prices to an existing archive during a full-history outage."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
import math

import httpx

from app.services.adapters import to_tencent_symbol
from app.services.fund_data import closed_sessions, fund_bars
from app.services.fuyao import FuyaoMarketData, SHANGHAI


async def trading_window(client: httpx.AsyncClient, api: FuyaoMarketData, previous: str, end: date) -> list[str]:
    # Include the anchor close in the calendar and independent unadjusted prices. Never infer
    # trading days from weekdays. Longer interruptions need the full historical download.
    start = date.fromisoformat(previous)
    if not api.enabled or not 0 < (end - start).days <= 31:
        raise ValueError("等待完整不复权日线，已有归档与最新收盘间隔超出补录范围")
    sessions = sorted(await api.trading_days(client, start, end))
    days = closed_sessions(sessions, datetime.now(SHANGHAI))
    if len(days) < 2 or days[0] != start or days[-1] != end:
        raise ValueError("同花顺交易日历尚未确认补录区间和最近收盘")
    return [d.isoformat() for d in days]


async def _sina(client: httpx.AsyncClient, symbol: str, days: list[str]) -> dict[str, list[float]]:
    # The daily endpoint returns raw, exchange-traded prices. Use the same series as audit_prices.
    response = await client.get(
        "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
        params={"symbol": to_tencent_symbol(symbol), "scale": 240, "ma": "no", "datalen": 40},
    )
    rows = {}
    try:
        for item in response.raise_for_status().json():
            day = date.fromisoformat(item["day"]).isoformat()
            if days[0] <= day <= days[-1]:
                opening, close, volume = (float(item[key]) for key in ("open", "close", "volume"))
                if day in rows or not all(math.isfinite(v) and v > 0 for v in (opening, close, volume)):
                    raise ValueError
                rows[day] = [opening, close]
    except (TypeError, ValueError, KeyError, OverflowError) as exc:
        raise ValueError(f"{symbol} 新浪日线格式、价格或成交量异常") from exc
    if list(rows) != days:
        raise ValueError(f"{symbol} 新浪日线与同花顺交易日历不一致")
    return rows


async def append_prices(client: httpx.AsyncClient, api: FuyaoMarketData, symbol: str,
                        days: list[str], original: dict) -> dict:
    start, end = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
    raw, (provider, bars) = await asyncio.gather(
        _sina(client, symbol, days),
        fund_bars(client, api, symbol, start - timedelta(days=7), end),
    )
    if raw[days[0]] != original.get(days[0]) or max(original) != days[0]:
        raise ValueError(f"{symbol} 补录起点与原不复权价格不同，需复核")
    # A subsequent ex-dividend can change adjusted Fuyao history. Never copy those numbers
    # into the cash ledger or attempt to reverse the adjustment. Disagreement suspends the append.
    new = [bar for bar in bars if bar.day > days[0]]
    if provider != "同花顺扶摇" or [r.day for r in new] != days[1:]:
        raise ValueError(f"{symbol} 待补交易日缺少同花顺核对")
    for r in new:
        if raw[r.day] != [r.open, r.close]:
            raise ValueError(f"{symbol} {r.day} 新浪不复权开收盘与同花顺不一致，等待完整日线")
    return {**original, **{d: raw[d] for d in days[1:]}}
