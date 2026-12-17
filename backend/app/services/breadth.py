"""Hive-style A-share breadth, off the quote and HTTP paths.

Fuyao stamps a snapshot with the *request* time, including weekends. A closing
point therefore needs an exchange calendar AND independently dated bars.
"""
from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import date, datetime, time, timedelta
import logging
import math

import httpx

from app.db.datasets import read_dataset, save_dataset
from app.services.transport import provider_tls
from app.services.fund_data import closed_sessions, trading_calendar
from app.services.fuyao import FuyaoMarketData, SHANGHAI, STOCK_SYMBOL, _items, _number, _shanghai_datetime
from app.services.market_breadth import BreadthSample

KEY = "market.breadth.v1"
PAGE = 100
logger = logging.getLogger(__name__)


def _counts() -> dict:
    return {"total": 0, "up": 0, "down": 0, "flat": 0, "unknown": 0, "bins": [0] * 21}


def consolidate(rows: dict[str, dict], members: set[str]) -> dict:
    markets = defaultdict(_counts)
    for code, row in rows.items():
        ticker, exchange = code.split(".")
        scopes = ["all", exchange.lower()]
        if exchange == "SH" and ticker.startswith("688"):
            scopes.append("star")
        if exchange == "SZ" and ticker.startswith(("300", "301")):
            scopes.append("gem")
        if code in members:
            scopes.append("hs300")
        pct = _number(row.get("price_change_ratio_pct"))
        # Do not count zero-volume suspended or unpriced stocks as flat.
        if (_number(row.get("volume")) or 0) <= 0 or (_number(row.get("last_price")) or 0) <= 0:
            pct = None
        direction = "unknown" if pct is None else "up" if pct > 0 else "down" if pct < 0 else "flat"
        for key in scopes:
            sample = markets[key]
            sample["total"] += 1
            sample[direction] += 1
            if pct is not None:
                sample["bins"][max(0, min(20, math.floor(pct) + 10))] += 1
    return dict(markets)


class Breadth:
    def __init__(self) -> None:
        self.api = FuyaoMarketData()
        self.point: dict | None = None
        self._retry: datetime | None = None
        self._members: tuple[date, set] | None = None

    async def restore(self) -> None:
        self.point = await read_dataset(KEY)

    async def _collect(self, client: httpx.AsyncClient, now: datetime) -> dict[str, dict]:
        async def fetch(offset):
            data = await self.api._get(client, "/api/a-share/prices/snapshot", {"offset": offset, "limit": PAGE})
            at = _shanghai_datetime(data.get("timestamp"))
            if not at or abs((at - now).total_seconds()) > 120:
                raise ValueError("全市场行情采集时间偏差过大")
            return data

        first = await fetch(0)
        total = first.get("total")
        if not isinstance(total, int) or not PAGE < total <= 10000:
            raise ValueError("缺少全市场分页范围")
        rows = {}

        def add(data, offset):
            items = _items(data)
            if data.get("total") != total or len(items) != min(PAGE, total - offset):
                raise ValueError("全市场快照缺页")
            for row in items:
                code = row.get("thscode")
                if not isinstance(code, str) or not STOCK_SYMBOL.fullmatch(code) or code in rows:
                    raise ValueError("全市场代码重复或无效")
                rows[code] = row

        add(first, 0)
        offsets = list(range(PAGE, total, PAGE))
        for i in range(0, len(offsets), 3):
            batch = offsets[i:i + 3]
            pages = await asyncio.gather(*(fetch(k) for k in batch))
            for offset, data in zip(batch, pages):
                add(data, offset)
        if len(rows) != total:
            raise ValueError("全市场样本数不一致")
        return rows

    async def _confirm_day(self, client, day, rows):
        # Two liquid names from each exchange. Require the stated trading day,
        # matching price and volume; request time alone never establishes a session.
        checks = []
        for exchange in ("SH", "SZ", "BJ"):
            liquid = sorted((code for code, row in rows.items() if code.endswith("." + exchange)
                             and (_number(row.get("volume")) or 0) > 0),
                            key=lambda s: rows[s]["volume"], reverse=True)
            if len(liquid) < 2:
                raise ValueError("交易所覆盖不足")
            for code in liquid[:2]:
                data = await self.api._get(client, "/api/a-share/prices/historical", {
                    "thscode": code, "interval": "1d",
                    "start": int(datetime.combine(day, time.min, SHANGHAI).timestamp() * 1000),
                    "end": int(datetime.combine(day, time(23, 59), SHANGHAI).timestamp() * 1000),
                })
                bars = _items(data)
                stamp = _shanghai_datetime(bars[-1].get("date_ms")) if bars else None
                if data.get("thscode") != code or not stamp or stamp.date() != day:
                    raise ValueError(f"{code} 收盘日期未核实")
                close = _number(bars[-1].get("close_price"))
                volume = _number(bars[-1].get("volume"))
                if (not close or not volume or abs(close - (_number(rows[code].get("last_price")) or 0)) > .0011
                        or not math.isclose(volume, float(rows[code]["volume"]), rel_tol=.0001)):
                    raise ValueError(f"{code} 行情与收盘记录不一致")
                checks.append(code)
        return checks

    async def refresh(self, known_calendar: list[date]) -> bool:
        now = datetime.now(SHANGHAI)
        if not self.api.enabled or (self._retry and now < self._retry):
            return False
        self._retry = now + timedelta(minutes=5)
        try:
            async with httpx.AsyncClient(verify=provider_tls(), timeout=8) as client:
                days = known_calendar or (await trading_calendar(client, self.api, now))[1]
                closed = closed_sessions(days, now)
                if not closed:
                    return False
                active = now.date() in days and time(9, 15) <= now.time() < time(15, 10)
                if active and not (time(9, 30) <= now.time() < time(11, 31) or time(13) <= now.time() < time(15)):
                    self._retry = None
                    return False
                day = now.date() if active else closed[-1]
                point = self.point
                if point and point["date"] == day.isoformat():
                    if point["close"] or (active and now - datetime.fromisoformat(point["captured_at"]) < timedelta(minutes=29)):
                        self._retry = None
                        return False
                if not self._members or self._members[0] != day:
                    payload = await self.api._get(client, "/api/a-share-index/constituents/ths-stock-list",
                                                  {"thscode": "000300.SH"})
                    members = {s["thscode"] for s in _items(payload) if isinstance(s.get("thscode"), str)}
                    self._members = (day, members if len(members) == 300 else set())
                rows = await self._collect(client, now)
                checked = [] if active else await self._confirm_day(client, day, rows)
                members = self._members[1] if self._members[1].issubset(rows) else set()
                markets = consolidate(rows, members)
                finished = datetime.now(SHANGHAI)
                if finished - now > timedelta(seconds=120) or finished.date() != now.date():
                    raise ValueError("采集超过可比窗口")
                if active and now.time() < time(15) <= finished.time():
                    return False
                if markets["all"]["unknown"] > len(rows) / 10:
                    raise ValueError("缺少有效报价的样本过多")
                result = {"date": day.isoformat(), "captured_at": finished.isoformat(timespec="seconds"),
                          "close": not active, "checked": checked, "markets": markets,
                          "pages": math.ceil(len(rows) / PAGE), "source": "同花顺扶摇"}
                observation = BreadthSample.census(result)
                if observation is None or observation.close != result["close"]:
                    raise ValueError("涨跌分布未通过发布校验")
                await save_dataset(KEY, result)
                self.point = result
                self._retry = None
                return True
        except Exception as exc:
            logger.warning("Breadth not updated: %s", exc if isinstance(exc, ValueError) else type(exc).__name__)
            return False


breadth = Breadth()
