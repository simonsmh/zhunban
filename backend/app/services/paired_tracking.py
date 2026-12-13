"""Collect public evidence for the paired books without delaying or revising the six models."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta

import httpx

from app.engine import paired
from app.engine.annual import BENCHMARK
from app.engine.fixed import ETF
from app.engine.forward import opportunity
from app.services import opening_check
from app.services.adapters import DEFAULT_HEADERS
from app.services.fund_data import east_bars, fund_bars
from app.services.fuyao import FuyaoMarketData, SHANGHAI
from app.services.research_data import parse_actions


def due(report: dict, now: datetime) -> bool:
    if not report.get("plans") or not report.get("forward") or report.get("forward_warning"):
        return False
    current, target = report.get("paired"), report["plans"][-1]
    if not current:
        return (target["signal"] == report["as_of"] and now <
                datetime.combine(date.fromisoformat(target["session"]), time(9, 15), SHANGHAI))
    if current["through"] < report["as_of"]:
        return True
    session = target["session"]
    return (session == now.date().isoformat() and now.time() >= paired.BEGIN and session > current["through"]
            and session not in current["misses"] and not any(r["session"] == session for r in current["openings"]))


async def prices(api: FuyaoMarketData, start: str, end: str) -> dict:
    """Cross-check the entire observation period. An adjusted or single-source fallback is insufficient."""
    begin, stop = date.fromisoformat(start), date.fromisoformat(end)
    async with httpx.AsyncClient(timeout=10, headers=DEFAULT_HEADERS) as client:
        history, response = await asyncio.gather(
            east_bars(client, ETF, begin, stop, adjusted=False),
            client.get(f"https://fundf10.eastmoney.com/fhsp_{ETF[:6]}.html"),
        )
        actions = parse_actions(response.raise_for_status().text, start, end)
        if actions["dividends"] or actions["splits"]:
            raise ValueError("跨境 ETF 有分红或拆并，暂停追加，等待复核")
        em = {r.day: [r.open, r.close, r.amount] for r in history}
        if not em or start not in em or end not in em:
            raise ValueError("跨境 ETF 不复权日线不全，等待收盘复核")
        result = {}
        sessions = sorted(em)
        for offset in range(0, len(sessions), 180):
            part = sessions[offset:offset + 180]
            first = date.fromisoformat(part[0]) - timedelta(days=14)
            last = date.fromisoformat(part[-1])
            feed, bars = await fund_bars(client, api, ETF, first, last)
            if feed != "同花顺扶摇":
                raise ValueError("跨境 ETF 等待同花顺不复权报价核对")
            for r in bars:
                if r.day >= part[0] and r.day in em:
                    result[r.day] = [r.open, r.close, r.amount, *em[r.day]]
        if result.keys() != em.keys():
            raise ValueError("跨境 ETF 收盘来源交易日不一致")
        return result


async def update(raw: dict, report: dict, calendar: dict | None, api: FuyaoMarketData) -> dict | None:
    plans, prior = report["plans"], report.get("paired")
    target, now = plans[-1], datetime.now(SHANGHAI)
    day = now.date().isoformat()
    if prior:
        plan = prior["plan"]
        bars = prior["bars"]
        evidence = list(prior["openings"])
        misses = dict(prior["misses"])
    else:
        if opportunity(report["forward"], calendar, now) != target["session"]:
            return None
        bars = await prices(api, target["signal"], target["signal"])
        now = datetime.now(SHANGHAI)
        if opportunity(report["forward"], calendar, now) != target["session"]:
            return None
        plan = paired.contract(target, now.isoformat(timespec="seconds"), bars[target["signal"]][1])
        evidence, misses = [], {}
    # Only use an actual confirmed calendar day and a decision frozen before the opening auction.
    captured = {row["session"] for row in evidence}
    if (day == target["session"] and day not in captured and day not in misses and calendar
            and calendar.get("source") == "同花顺交易日历" and day in calendar["days"]
            and calendar["checked_at"].startswith(day)):
        if paired.BEGIN <= now.time() < paired.END:
            record = await opening_check.collect({"session": day, "hash": plan["hash"]}, api, symbols=(ETF,))
            if record and datetime.fromisoformat(record["observed_at"]).time() < paired.END:
                evidence.append(record)
        elif now.time() >= paired.END:
            misses[day] = now.isoformat(timespec="seconds")
    if prior and prior["through"] < raw["end"]:
        bars = await prices(api, plan["signal"], raw["end"])
        # An absent window after downtime is recorded as a gap, never reconstructed from a later daily bar.
        days = sorted(d for d in raw["assets"][BENCHMARK]["bars"] if d >= plan["signal"])
        for prev, d in zip(days, days[1:]):
            if (d == plan["first"] or d[:7] != prev[:7]) and not any(r["session"] == d for r in evidence):
                misses.setdefault(d, datetime.now(SHANGHAI).isoformat(timespec="seconds"))
    elif prior and prior["openings"] == evidence and prior["misses"] == misses:
        return None
    result = await asyncio.to_thread(paired.build, raw, plans, plan, bars, evidence, misses, raw["end"])
    if prior:
        paired.preserve(prior, result)
    return result
