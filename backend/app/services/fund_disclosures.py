"""Dated public ETF notices and post-close valuation checks. No tick-level premium inference."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta, timezone
import logging
import re

import httpx

from app.db.datasets import read_dataset, save_dataset
from app.engine.rules import RuleSignal
from app.services.transport import provider_tls
from app.services.adapters import DEFAULT_HEADERS
from app.services.data_products import select_etf_valuation
from app.services.data_sources import Basis
from app.services.fund_data import closed_sessions, east_bars, tencent_unadjusted
from app.services.fuyao import FuyaoMarketData, SHANGHAI, _items, _number, _shanghai_datetime
from app.services.research_data import UNIVERSE

logger = logging.getLogger(__name__)
KEY = "etf.disclosures.v1"
SP500 = {
    "159612.SZ": "标普500ETF国泰",
    "159655.SZ": "标普500ETF华夏",
    "513500.SH": "标普500ETF博时",
    "513650.SH": "标普500ETF南方",
}
NASDAQ100 = {
    "513100.SH": "纳指ETF国泰",
    "159941.SZ": "纳指ETF广发",
    "513300.SH": "纳斯达克ETF华夏",
}
# Reading a public notice is separate from subscribing to research alerts.
# Do not silently widen existing FUND_RISK subscriptions when adding a group.
TRACKED = {**UNIVERSE, **SP500}
OBSERVED = {**TRACKED, **NASDAQ100}
CATEGORIES = (
    ("停复牌", r"停复牌|停牌公告|复牌公告|停牌及|暂停上市"),
    ("折溢价", r"溢价风险|折价风险|折溢价|交易价格风险"),
    ("清算", r"终止上市|基金合同终止|终止基金合同|清算报告|进入清算"),
    ("份额变动", r"份额拆分|份额折算|份额合并"),
)


async def notices(client: httpx.AsyncClient, symbol: str, today: date) -> list[dict]:
    """Only selected issuer titles. A fund holding a suspended stock is not a suspended fund."""
    ticker = symbol[:6]
    response = await client.get(
        "https://api.fund.eastmoney.com/f10/JJGG",
        params={"fundcode": ticker, "pageIndex": 1, "pageSize": 20, "type": "0"},
        headers={**DEFAULT_HEADERS, "Referer": f"https://fundf10.eastmoney.com/jjgg_{ticker}.html"},
    )
    response.raise_for_status()
    rows = response.json()["Data"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("无公告列表")
    matched = {}
    for row in rows:
        if row["FUNDCODE"] != ticker:
            raise ValueError("公告代码不匹配")
        title = " ".join(row["TITLE"].split())
        if "估值" in title or "持有停牌" in title:
            continue
        tags = [tag for tag, pattern in CATEGORIES if re.search(pattern, title)]
        stamp = date.fromisoformat(row["PUBLISHDATEDesc"])
        notice_id = row["ID"]
        if not tags or not 0 <= (today - stamp).days <= 14:
            continue
        if not re.fullmatch(r"AN[0-9]{18}", notice_id):
            raise ValueError("公告原文标识错误")
        matched[notice_id] = {"date": stamp.isoformat(), "id": notice_id, "title": title[:300], "tags": tags,
                              "url": f"https://pdf.dfcfw.com/pdf/H2_{notice_id}_1.pdf"}
    return sorted(matched.values(), key=lambda a: (a["date"], "停复牌" in a["tags"], a["id"]), reverse=True)[:6]


async def comparison(client: httpx.AsyncClient, api: FuyaoMarketData, symbol: str, closed: date) -> dict | None:
    # The snapshot endpoint has no NAV date. Only join dated NAV to the *same* raw closing date.
    data = await api._get(client, "/api/fund/performance/nav",
                          {"thscode": symbol, "range": "month", "nav_type": "unit"})
    values = {}
    for row in _items(data):
        stamp = _shanghai_datetime(row.get("nav_date"))
        nav = _number(row.get("unit_nav"))
        if stamp and nav and nav > 0 and 0 <= (closed - stamp.date()).days < 20:
            day = stamp.date().isoformat()
            if day in values:
                raise ValueError("净值日期重复")
            values[day] = nav
    if not values:
        return None
    start = closed - timedelta(days=20)
    bars = await east_bars(client, symbol, start, closed, adjusted=False)
    prices = {r.day: r.close for r in bars}
    source = "东方财富"
    if not prices:
        raw = await tencent_unadjusted(client, symbol, start, closed)
        prices = {day: pair[1] for day, pair in raw.items()}
        source = "腾讯"
    match = select_etf_valuation(values, prices, closed, basis=Basis.RAW)
    if match is None:
        return None
    return {"day": match.day, "close": match.close, "nav": match.nav, "source": source,
            "gap_pct": round((match.close / match.nav - 1) * 100, 4)}


class Disclosures:
    """One fixed public coverage set. Viewing a fund never discloses which accounts watch it."""

    def __init__(self) -> None:
        self.data: dict[str, dict] = {}
        self._lock = asyncio.Lock()
        self._api = FuyaoMarketData()

    async def restore(self) -> None:
        self.data = await read_dataset(KEY) or {}

    async def refresh(self, calendar: list[date]) -> bool:
        now = datetime.now(SHANGHAI)
        closed = closed_sessions(calendar, now)
        if self._lock.locked() or not closed:
            return False
        interval = 15 if now.weekday() < 5 and time(7) <= now.time() <= time(16) else 180
        next_data = {s: dict(self.data.get(s, {})) for s in OBSERVED}
        stamp = now.isoformat(timespec="seconds")

        def due(entry: dict, key: str, minutes: int) -> bool:
            return not entry.get(key) or (now - datetime.fromisoformat(entry[key])).total_seconds() >= minutes * 60

        async with self._lock, httpx.AsyncClient(verify=provider_tls(), timeout=8) as client:
            for symbol, entry in next_data.items():
                if due(entry, "attempt", interval):
                    entry["attempt"] = stamp
                    try:
                        entry["notices"] = await notices(client, symbol, now.date())
                        entry["checked"] = stamp
                    except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError) as exc:
                        logger.info("ETF notices unavailable: %s %s", symbol, type(exc).__name__)
                interval_nav = 180 if entry.get("nav_checked") == entry.get("nav_attempt") else 15
                if (self._api.enabled and entry.get("basis", {}).get("day") != closed[-1].isoformat()
                        and (entry.get("expected") != closed[-1].isoformat() or due(entry, "nav_attempt", interval_nav))):
                    entry.update(nav_attempt=stamp, expected=closed[-1].isoformat())
                    try:
                        result = await comparison(client, self._api, symbol, closed[-1])
                        if result and result["day"] >= entry.get("basis", {}).get("day", ""):
                            entry.update(basis=result, nav_checked=stamp)
                    except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
                        logger.info("ETF unit NAV unavailable: %s %s", symbol, type(exc).__name__)
            if self.data == next_data:
                return False
            await save_dataset(KEY, next_data)
            self.data = next_data
            return True

    def updates(self, calendar: list[date]) -> list[tuple[RuleSignal, datetime]]:
        """Only the latest trading date until the next open, then only today's publications."""
        now = datetime.now(SHANGHAI)
        today = now.date()
        prior = [day for day in calendar if day < today]
        following = [day for day in calendar if day > today or (day == today and now.time() < time(9, 30))]
        if not prior or not following:
            return []
        floor = today if today in calendar and now.time() >= time(9, 30) else prior[-1]
        expires = min(datetime.combine(following[0], time(9, 30), SHANGHAI), now + timedelta(minutes=30))
        events = []
        for symbol, label in TRACKED.items():
            entry = self.data.get(symbol, {})
            if not entry.get("checked") or entry["checked"] != entry.get("attempt"):
                continue
            age = now - datetime.fromisoformat(entry["checked"])
            if not timedelta(0) <= age <= timedelta(hours=4):
                continue
            rows = [n for n in entry["notices"] if floor.isoformat() <= n["date"] <= today.isoformat()]
            if not rows:
                continue
            day = rows[0]["date"]
            recent = [n for n in rows if n["date"] == day]
            categories = list(dict.fromkeys(tag for n in recent for tag in n["tags"]))
            category = "、".join(categories)
            events.append((RuleSignal(
                level="FUND_RISK", stock_code=symbol, stock_name=label, title=f"{label} · {day} {category}公告",
                body=f"共 {len(recent)} 份。{recent[0]['title']}。公告日与生效日可能不同，请查看原文。",
                source_footer="基金管理人公告 · 天天基金", target_url=f"/etf?code={symbol}#disclosure",
                signal_type="FUND_RISK", event_key=f"fund-notice:{symbol}:{day}:{category}", important=False,
            ), expires.astimezone(timezone.utc).replace(tzinfo=None)))
        return events


disclosures = Disclosures()
