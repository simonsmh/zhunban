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
from app.services.fund_data import east_bars, fund_bars, tencent_unadjusted
from app.services.fund_minutes import dated_quotes, tencent_sessions, tencent_turnover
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


async def _tencent_closes(client: httpx.AsyncClient, days: list[str], fuyao: dict) -> dict:
    """Require a dated, unadjusted open and close plus independent actual turnover in yuan."""
    begin, end = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
    prices, quotes = await asyncio.gather(
        tencent_unadjusted(client, ETF, begin, end), dated_quotes(client, [ETF]),
    )
    quote = quotes.get(ETF)
    sessions = None
    result = {}
    for day in days:
        if day not in prices or list(prices[day]) != fuyao[day][:2]:
            raise ValueError("腾讯日线与同花顺开收盘不一致")
        if (quote and quote["timestamp"].date().isoformat() == day and quote["timestamp"].time() >= time(15)):
            if (quote["open"], quote["price"]) != prices[day]:
                raise ValueError("腾讯收盘快照与日线不一致")
            amount = quote["amount"]
        else:
            if sessions is None:
                sessions = await tencent_sessions(client, ETF)
            amounts = tencent_turnover(sessions.get(day, []), fuyao[day][2], prices[day][1])
            if not amounts:
                raise ValueError("跨境 ETF 尚无完整成交额核对记录")
            amount = amounts[-1]
        result[day] = [*prices[day], amount]
    return result


async def prices(api: FuyaoMarketData, days: list[str], prior: dict | None) -> tuple[dict, list[str]]:
    """Check every session against Fuyao. Never overwrite the second source after freezing."""
    start, end = days[0], days[-1]
    begin, stop = date.fromisoformat(start), date.fromisoformat(end)
    previous = prior["bars"] if prior else {}
    tencent_days = list(prior.get("tencent_days", [])) if prior else []
    async with httpx.AsyncClient(timeout=10, headers=DEFAULT_HEADERS) as client:
        history, response = await asyncio.gather(
            east_bars(client, ETF, begin - timedelta(days=14), stop, adjusted=False),
            client.get(f"https://fundf10.eastmoney.com/fhsp_{ETF[:6]}.html"),
        )
        actions = parse_actions(response.raise_for_status().text, start, end)
        if actions["dividends"] or actions["splits"]:
            raise ValueError("跨境 ETF 有分红或拆并，暂停追加，等待复核")
        em = {r.day: [r.open, r.close, r.amount] for r in history if r.day >= start}
        if em and set(em) != set(days):
            raise ValueError("跨境 ETF 不复权日线不全，等待收盘复核")
        fuyao = {}
        for offset in range(0, len(days), 180):
            part = days[offset:offset + 180]
            first = date.fromisoformat(part[0]) - timedelta(days=14)
            last = date.fromisoformat(part[-1])
            feed, bars = await fund_bars(client, api, ETF, first, last)
            if feed != "同花顺扶摇":
                raise ValueError("跨境 ETF 等待同花顺不复权报价核对")
            for r in bars:
                if r.day >= part[0]:
                    fuyao[r.day] = [r.open, r.close, r.amount]
        if set(fuyao) != set(days):
            raise ValueError("跨境 ETF 收盘来源交易日不一致")
        # A missing provider may be replaced for new sessions. Conflicting prices must stop publication.
        secondary = {d: r[3:] for d, r in previous.items()}
        if em:
            for d, row in em.items():
                if d in tencent_days:
                    if row[:2] != secondary[d][:2] or abs(row[2] - secondary[d][2]) > max(250, row[2] * .001):
                        raise ValueError("跨境 ETF 已登记的腾讯报价与东财不符")
                else:
                    secondary[d] = row
        else:
            needed = [d for d in days if d not in previous]
            if needed:
                secondary.update(await _tencent_closes(client, needed, fuyao))
                tencent_days.extend(needed)
        return {d: [*fuyao[d], *secondary[d]] for d in days}, tencent_days


async def update(raw: dict, report: dict, calendar: dict | None, api: FuyaoMarketData) -> dict | None:
    plans, prior = report["plans"], report.get("paired")
    target, now = plans[-1], datetime.now(SHANGHAI)
    day = now.date().isoformat()
    if prior:
        plan = prior["plan"]
        bars = prior["bars"]
        tencent_days = prior.get("tencent_days", [])
        evidence = list(prior["openings"])
        misses = dict(prior["misses"])
    else:
        if opportunity(report["forward"], calendar, now) != target["session"]:
            return None
        bars, tencent_days = await prices(api, [target["signal"]], None)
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
        # An absent window after downtime is recorded as a gap, never reconstructed from a later daily bar.
        days = sorted(d for d in raw["assets"][BENCHMARK]["bars"] if d >= plan["signal"])
        bars, tencent_days = await prices(api, days, prior)
        for prev, d in zip(days, days[1:]):
            if (d == plan["first"] or d[:7] != prev[:7]) and not any(r["session"] == d for r in evidence):
                misses.setdefault(d, datetime.now(SHANGHAI).isoformat(timespec="seconds"))
    elif prior and prior["openings"] == evidence and prior["misses"] == misses:
        return None
    result = await asyncio.to_thread(paired.build, raw, plans, plan, bars, evidence, misses, raw["end"], tencent_days)
    if prior:
        paired.preserve(prior, result)
    return result
