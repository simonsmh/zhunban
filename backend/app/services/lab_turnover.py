"""Optional month-boundary turnover, isolated from the registered portfolios and the prediction feed."""
from __future__ import annotations

import asyncio
from datetime import date
import logging

import httpx

from app.config import get_settings
from app.db.datasets import compare_and_save, read_dataset
from app.engine import lab
from app.engine.fixed import BASE
from app.engine.risk_model import CUT
from app.services.fund_data import Bar, east_bars, fund_bars
from app.services.fund_minutes import TENCENT, tencent_sessions, tencent_turnover
from app.services.fuyao import FuyaoMarketData
from app.services.research import research
from app.services.transport import provider_tls

logger = logging.getLogger(__name__)


def checked(row: Bar, prices: list, minutes: list[str] | None, east: Bar | None) -> list | None:
    """Use the actual Fuyao yuan amount only. Never treat an adjusted price or a partial day as evidence."""
    if [row.open, row.close] != prices:
        return None
    if minutes is not None:
        series = tencent_turnover(minutes, row.amount, row.close)
        if series:
            return [*prices, row.amount, TENCENT, series[-1]]
    elif (east and east.day == row.day and [east.open, east.close] == prices
          and lab.amounts_match(row.amount, east.amount)):
        return [*prices, row.amount, "东方财富", east.amount]
    return None


async def fetch(client: httpx.AsyncClient, api: FuyaoMarketData, symbol: str, dates: tuple[str, str],
                missing: set[str], raw: dict) -> dict:
    if not missing:
        return {}
    start, end = map(date.fromisoformat, dates)
    feed, rows = await fund_bars(client, api, symbol, start, end)
    if feed != "同花顺扶摇" or [row.day for row in rows] != list(dates):
        return {}
    minutes = await tencent_sessions(client, symbol)
    # A missing session may use unadjusted Eastmoney. Never switch providers on conflicting evidence.
    east = {} if missing <= minutes.keys() else {
        r.day: r for r in await east_bars(client, symbol, start, end, adjusted=False)
    }
    result = {}
    for row in rows:
        if row.day in missing:
            prices = raw["assets"][symbol]["bars"][row.day]
            if match := checked(row, prices, minutes.get(row.day), east.get(row.day)):
                result[row.day] = match
    return result


class Turnover:
    def __init__(self):
        self.revision = 0
        self._attempt = None
        self.task: asyncio.Task | None = None

    async def enrich(self, study: dict, raw: dict, pair: dict) -> None:
        boundaries = lab.boundaries(pair)
        if not boundaries:
            return
        old = await read_dataset(lab.TURNOVER_KEY)
        if old is not None:
            lab.attach_turnover(study, raw, pair, old)
        if (not get_settings().enable_live_upstream or research.error or pair["through"] != raw["end"]
                or (research.report or {}).get("paired_warning")
                or self.task and not self.task.done()):
            return
        dates, through = boundaries[-1], pair["through"]
        # One attempt per new confirmed close while Tencent can still cover both days.
        # A late restoration can try the latest pair once, without crawling older months.
        if self._attempt and self._attempt[0] == dates and (
                self._attempt[1] == through or dates[0] not in sorted(pair["bars"])[-5:]):
            return
        self._attempt = dates, through
        days = (old or {}).get("days", {})
        missing = {s: {d for d in dates if d > CUT and s not in days.get(d, {})} for s in BASE}
        if any(missing.values()):
            self.task = asyncio.create_task(self._append(raw, pair, old, dates, missing), name="lab-turnover")

    async def _append(self, raw: dict, pair: dict, old: dict | None, dates: tuple, missing: dict) -> None:
        try:
            api = FuyaoMarketData()
            if not api.enabled:
                return
            async with httpx.AsyncClient(verify=provider_tls(), timeout=10) as client:
                quotes = await asyncio.gather(*(fetch(client, api, s, dates, missing[s], raw) for s in BASE),
                                              return_exceptions=True)
            days = {d: dict(rows) for d, rows in (old or {}).get("days", {}).items()}
            for symbol, result in zip(BASE, quotes, strict=True):
                if isinstance(result, dict):
                    for d, row in result.items():
                        days.setdefault(d, {})[symbol] = row
            if days == (old or {}).get("days", {}):
                return
            current = {"plan_hash": pair["plan"]["hash"], "days": days}
            current["hash"] = lab.digest(current)
            lab.verify_turnover(raw, pair, current)
            if (research.report or {}).get("paired") is not pair:
                return
            # On a concurrent write, re-read the winner instead of replacing its evidence.
            await compare_and_save(lab.TURNOVER_KEY, old, current)
            self.revision += 1
            research.changed.set()
        except Exception as exc:
            logger.warning("Optional lab turnover unavailable: %s", type(exc).__name__)
