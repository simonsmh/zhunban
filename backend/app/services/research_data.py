"""Collect actual ETF execution prices and cash actions for the long-term simulator."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from hashlib import sha256
from html import unescape
import json
import re

import httpx

from app.services.adapters import DEFAULT_HEADERS
from app.services.fund_data import east_bars, fund_bars
from app.services.fuyao import FuyaoMarketData, SHANGHAI
from app.services.fund_events import verified_splits

# Fixed, seasoned and tradable by the start of the warm-up. Never selected from today's leaderboard.
UNIVERSE = {
    "510300.SH": "沪深300ETF华泰柏瑞",
    "510500.SH": "中证500ETF南方",
    "510050.SH": "上证50ETF华夏",
    "159915.SZ": "创业板ETF易方达",
    "518880.SH": "黄金ETF华安",
    "511010.SH": "国债ETF国泰",
}
DATA_FORMAT = 3
WARMUP = date(2013, 8, 1)
START = "2014-09-01"
DEVELOPMENT = "2017-01-01"
VALIDATION = "2023-01-01"
DAY = r"(\d{4}-\d{2}-\d{2})"


def parse_actions(html: str, start: str, end: str) -> dict:
    # Calendar dates only: ex-date for entitlement, payment date for deployable cash.
    text = " ".join(unescape(re.sub("<[^>]*>", " ", html)).split())
    if "除息日" not in text or "拆分折算日" not in text:
        raise ValueError("分红与份额拆分信息缺失")
    dividends = re.findall(DAY + " 每10份派现金([0-9.]+)元 " + DAY, text)
    splits = re.findall(DAY + r" (?:份额分拆|份额折算|份额合并) 1:([0-9.]+)", text)
    if not dividends and "暂无分红信息" not in text or len(dividends) != text.count("每10份派现金"):
        raise ValueError("无法核实分红记录")
    if (not splits and "暂无拆分" not in text) or len(splits) != len(re.findall(r"份额(?:折算|分拆|合并) 1:", text)):
        raise ValueError("无法核实拆分记录")
    actions = {"dividends": {}, "splits": {}}
    for ex, amount, pay in dividends:
        if start <= ex <= end:
            if float(amount) <= 0 or ex > pay or ex in actions["dividends"]:
                raise ValueError("分红记录无效")
            actions["dividends"][ex] = [float(amount) / 10, pay]
    for day, multiplier in splits:
        if start <= day <= end:
            if not 0 < float(multiplier) < 100 or day in actions["splits"]:
                raise ValueError("拆分记录无效")
            actions["splits"][day] = float(multiplier)
    return actions


def data_digest(assets: dict, through: str | None = None) -> str:
    if through:
        assets = {s: {field: {k: v for k, v in values.items() if k <= through}
                      for field, values in asset.items()} for s, asset in assets.items()}
    encoded = json.dumps(assets, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
    return sha256(encoded).hexdigest()


async def fetch_research_data(end: date, checks: dict[str, dict] | None = None) -> dict:
    # Fuyao fund history exposes adjusted prices even with adjust=null. Use explicit
    # raw Eastmoney prices to model actual lots without leaking later distributions.
    data = {}
    checked, checked_open = [], []
    api = FuyaoMarketData()
    async with httpx.AsyncClient(timeout=15, headers=DEFAULT_HEADERS) as client:
        for symbol in UNIVERSE:
            code = symbol[:6]
            url = f"https://fundf10.eastmoney.com/fhsp_{code}.html"
            bars, page = await asyncio.gather(
                east_bars(client, symbol, WARMUP, end, adjusted=False), client.get(url),
            )
            page.raise_for_status()
            if len(bars) < 1000 or bars[-1].day != end.isoformat() or bars[0].day != WARMUP.isoformat():
                raise ValueError(f"{symbol} 未覆盖预热期和最近收盘，暂缓更新")
            quote = (checks or {}).get(symbol)
            reference = None
            if api.enabled:
                source, recent = await fund_bars(client, api, symbol, end - timedelta(days=14), end)
                if source == "同花顺扶摇" and recent and recent[-1].day == end.isoformat():
                    reference = recent[-1]
            if reference:
                if max(abs(reference.close - bars[-1].close), abs(reference.open - bars[-1].open)) > 0.00051:
                    raise ValueError(f"{symbol} 最近开收盘价与同花顺不一致")
                checked.append(symbol)
                checked_open.append(symbol)
            elif quote and quote["date"] == end.isoformat() and quote["source"] == "同花顺扶摇":
                if abs(quote["price"] - bars[-1].close) > 0.00051:
                    raise ValueError(f"{symbol} 收盘价与同花顺不一致")
                checked.append(symbol)
            actions = parse_actions(page.text, bars[0].day, bars[-1].day)
            actions["splits"] = verified_splits(symbol, actions["splits"], bars[0].day, bars[-1].day)
            data[symbol] = {"bars": {r.day: [r.open, r.close] for r in bars}, **actions}
    return {"assets": data, "hash": data_digest(data), "checked": checked, "end": end.isoformat(),
            "format": DATA_FORMAT, "checked_open": checked_open,
            "fetched_at": datetime.now(SHANGHAI).isoformat(timespec="seconds")}
