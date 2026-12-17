"""Independent intraday evidence for a previously committed ETF allocation.

This is a price observation, never a trade. Nothing here marks the day as closed.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import math

import httpx

from app.services.fund_minutes import dated_quotes
from app.services.data_sources import Clock, Observation, Provider, Status
from app.services.fuyao import FuyaoMarketData, SHANGHAI, _items, _number, _shanghai_datetime
from app.services.research_data import UNIVERSE

OPEN_KEY = "research.openings.v1"


def in_session(at: datetime) -> bool:
    t = at.astimezone(SHANGHAI).time()
    return time(9, 30) <= t <= time(11, 30) or time(13) <= t < time(15)


def _opening_window(stamp: datetime, day: date, now: datetime, source: Provider) -> bool:
    # Fuyao's capture timestamp is accepted only with the independent Tencent
    # open AND the cross-source price agreement checked by the caller.
    evidence = Observation(source, day, stamp, now,
                           Clock.CAPTURE if source == Provider.FUYAO else Clock.EXCHANGE)
    return evidence.status(now, day, max_age=timedelta(seconds=120), future=timedelta(seconds=5),
                           window=in_session, allow_capture=True) == Status.FRESH


def _hash(record: dict) -> str:
    data = {k: v for k, v in record.items() if k != "hash"}
    return sha256(json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def validate(raw: dict, plans: list[dict], records: list[dict], *, symbols: tuple[str, ...] = tuple(UNIVERSE)) -> None:
    targets = {r["session"]: r["hash"] for r in plans}
    previous = ""
    for record in records:
        session = record["session"]
        clock = datetime.fromisoformat(record["observed_at"])
        if (set(record) != {"session", "target_hash", "observed_at", "quotes", "hash"}
                or record["hash"] != _hash(record) or previous >= session or session not in targets
                or record["target_hash"] != targets[session] or set(record["quotes"]) != set(symbols)
                or not clock.tzinfo or not in_session(clock) or clock > datetime.now(SHANGHAI)
                or clock.astimezone(SHANGHAI).date().isoformat() != session):
            raise ValueError("开盘价核验记录与已登记的模型日期或摘要不符")
        previous = session
        for symbol, pair in record["quotes"].items():
            if set(pair) != {"fuyao", "tencent", "fuyao_at", "tencent_at"}:
                raise ValueError("开盘价核验字段不匹配")
            for source in ("fuyao", "tencent"):
                stamp = datetime.fromisoformat(pair[source + "_at"])
                price = pair[source]
                if (type(price) not in (int, float) or not math.isfinite(price) or price <= 0
                        or not _opening_window(stamp, date.fromisoformat(session), clock, Provider(source))):
                    raise ValueError(f"{symbol} 开盘报价无效或时间不符")
            if abs(pair["fuyao"] - pair["tencent"]) > 0.00051:
                raise ValueError(f"{symbol} 两个来源的开盘价不一致")
            if session <= raw["end"]:
                bar = raw["assets"][symbol]["bars"].get(session)
                if not bar or max(abs(bar[0] - pair[k]) for k in ("fuyao", "tencent")) > 0.00051:
                    raise ValueError(f"{symbol} {session} 收盘日线与盘中留存的开盘价不符")


async def collect(plan: dict, api: FuyaoMarketData, *,
                  symbols: tuple[str, ...] = tuple(UNIVERSE)) -> dict | None:
    """Only retained when all fresh, dated quotes agree. No daily-history backfill."""
    today = datetime.now(SHANGHAI)
    if (not api.enabled or plan["session"] != today.date().isoformat()
            or not in_session(today) or today.time() < time(9, 31)):
        return None
    limiter = asyncio.Semaphore(2)
    async with httpx.AsyncClient(timeout=6) as client:
        async def snapshot(symbol: str):
            async with limiter:
                data = await api._get(client, "/api/fund/market/snapshot", {"thscode": symbol})
            stamp = _shanghai_datetime(data.get("timestamp"))
            item = next((r for r in _items(data) if r.get("thscode") == symbol), {})
            opening = _number(item.get("open_price"))
            turnover = _number(item.get("turnover"))
            if not stamp or not opening or opening <= 0 or not turnover or turnover <= 0:
                return None
            return stamp, opening

        qq, *prices = await asyncio.gather(dated_quotes(client, list(symbols)),
                                           *(snapshot(s) for s in symbols))
    now = datetime.now(SHANGHAI)
    if not in_session(now) or today.date() != now.date():
        return None
    pairs = {}
    for symbol, observed in zip(symbols, prices, strict=True):
        if not observed or symbol not in qq:
            return None
        stamp, opening = observed
        later = qq[symbol]["timestamp"]
        if not (_opening_window(stamp, today.date(), now, Provider.FUYAO)
                and _opening_window(later, today.date(), now, Provider.TENCENT)):
            return None
        if abs(qq[symbol]["open"] - opening) > 0.00051:
            return None
        pairs[symbol] = {"fuyao": opening, "tencent": qq[symbol]["open"],
                         "fuyao_at": stamp.isoformat(), "tencent_at": later.isoformat()}
    result = {"session": plan["session"], "target_hash": plan["hash"],
              "observed_at": now.isoformat(timespec="milliseconds"), "quotes": pairs}
    return {**result, "hash": _hash(result)}
