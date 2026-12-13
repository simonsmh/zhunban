"""Bounded THS backfill and close-by-close refresh for the short-term event study."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import logging

import httpx

from app.db.datasets import read_dataset, save_dataset
from app.engine.overnight import HORIZONS, make_report, observe
from app.services.transport import provider_tls
from app.services.fund_data import closed_sessions
from app.services.fuyao import FuyaoMarketData, SHANGHAI, _items, _number, _shanghai_datetime
from app.services.limit_up_backtest import is_limit_up_candidate

KEY = "short.overnight.v1"
FIELDS = ("open_price", "high_price", "low_price", "close_price", "volume", "turnover")
logger = logging.getLogger(__name__)


def candidates(up: list[dict], broken: list[dict]) -> list[dict]:
    return [
        {"symbol": r["symbol"], "name": r["n"], "sealed": sealed, "price": _number(r.get("close_price"))}
        for sealed, rows in ((True, up), (False, broken)) for r in rows if is_limit_up_candidate(r["c"], r["n"], r)
    ]


def session(dates: list[str], items: list[dict], bars: dict) -> dict:
    prices = {}
    for item in items:
        s = item["symbol"]
        values = []
        for day in dates:
            raw = bars["none"].get(s, {}).get(day)
            adjusted = bars["forward"].get(s, {}).get(day)
            values.append([*raw, adjusted[3]] if raw and adjusted else None)
        prices[s] = values
    return {"days": dates, "candidates": items, "prices": prices}


def digest(days: list[dict]) -> str:
    return sha256(json.dumps(days, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def prepare(archive: dict) -> tuple[dict, list]:
    days = archive["sessions"]
    if not days or len(days) > max(HORIZONS) or digest(days) != archive["hash"]:
        raise ValueError("隔夜样本校验失败")
    for i, block in enumerate(days):
        dates = block["days"]
        if (len(set(dates)) != 4 or sorted(dates) != dates
                or (i > 0 and days[i - 1]["days"][1:] != dates[:-1])):
            raise ValueError("隔夜样本交易日不连续")
    observations = [(s, observe(s)) for s in days]
    report = make_report(observations)
    report.update(hash=archive["hash"], fetched_at=archive["fetched_at"])
    return report, observations


async def fetch_bars(api: FuyaoMarketData, client: httpx.AsyncClient, symbols: list[str],
                     days: list[str], mode: str) -> dict:
    def start(day: str) -> int:
        return int(datetime.fromisoformat(day).replace(tzinfo=SHANGHAI).timestamp() * 1000)

    data = await api._get(client, "/api/a-share/prices/historical-batch", {
        "thscodes": ",".join(symbols), "interval": "1d", "adjust": mode,
        "start": start(days[0]), "end": start(days[-1]) + 86_399_000,
    })
    if data.get("interval") != "1d" or data.get("adjust") != mode or not _items(data):
        raise ValueError("同花顺日线不可用")
    result = {}
    for group in _items(data):
        code = group.get("thscode")
        if code not in symbols or code in result:
            raise ValueError("日线出现未知或重复代码")
        rows = {}
        for r in _items(group):
            dt = _shanghai_datetime(r.get("date_ms"))
            if dt is None:
                continue
            day = dt.date().isoformat()
            if day in rows:
                raise ValueError("同一交易日多条日线")
            if day in days:
                rows[day] = [_number(r.get(k)) for k in FIELDS]
        result[code] = rows
    return result


async def collect(old: list[dict], count: int) -> list[dict]:
    api = FuyaoMarketData()
    if not api.enabled:
        raise ValueError("需要服务端同花顺凭据")
    now = datetime.now(SHANGHAI)
    async with httpx.AsyncClient(verify=provider_tls()) as client:
        calendar = sorted(await api.trading_days(client, now.date() - timedelta(days=130), now.date()))
        dates = [d.isoformat() for d in closed_sessions(calendar, now)[-count - 3:]]
        if len(dates) < count + 3:
            raise ValueError("同花顺交易日历覆盖不足")
        saved = {s["days"][1]: s for s in old}
        missing = {d: dates[i - 1:i + 3] for i, d in enumerate(dates[1:-2], 1) if d not in saved}
        if not missing:
            return old
        jobs = asyncio.Semaphore(2)

        async def fetch(operation, *args):
            async with jobs:
                for attempt in range(3):
                    try:
                        answer = await operation(*args)
                        if answer is not None:
                            return answer
                    except ValueError:
                        if attempt == 2:
                            raise
                    if attempt < 2:
                        await asyncio.sleep(1 + attempt)
                raise ValueError("交易日名单不完整，下次重试")

        async def pool(d: str, kind: str):
            return await api._limit_pool(client, kind, date.fromisoformat(d), datetime.now(SHANGHAI), for_archive=True)

        pools = await asyncio.gather(*(fetch(pool, d, kind) for d in missing for kind in ("up", "break")))
        items = {d: candidates(pools[2 * i], pools[2 * i + 1]) for i, d in enumerate(missing)}
        codes = sorted({r["symbol"] for rows in items.values() for r in rows})
        span = dates[dates.index(min(missing)) - 1:dates.index(max(missing)) + 3]
        bars = {"none": {}, "forward": {}}
        batches = [(codes[i:i + 10], mode) for i in range(0, len(codes), 10) for mode in bars]
        data = await asyncio.gather(*(fetch(fetch_bars, api, client, chunk, span, mode) for chunk, mode in batches))
        for (_, mode), result in zip(batches, data):
            bars[mode].update(result)
        for d in missing:
            record = session(missing[d], items[d], bars)
            # Do not publish provider outages as no-market events.
            if not record["candidates"] or not any("gap" in row for row in observe(record)):
                raise ValueError(f"{d} 未核实有效隔夜样本")
            saved[d] = record
        return [saved[d] for d in dates[1:-2]]


class OvernightStudy:
    def __init__(self):
        self.sessions: list[dict] = []
        self.observations: list = []
        self.report: dict | None = None
        self.error: str | None = None
        self._next_attempt: datetime | None = None
        self._lock = asyncio.Lock()

    async def publish(self, archive: dict, *, save: bool) -> None:
        result, observations = await asyncio.to_thread(prepare, archive)
        if save:
            await save_dataset(KEY, archive)
        self.report, self.observations, self.sessions = result, observations, archive["sessions"]
        self.error = None

    async def restore(self):
        try:
            archive = await read_dataset(KEY)
            if archive:
                await self.publish(archive, save=False)
        except (KeyError, TypeError, IndexError, ValueError):
            self.error = "隔夜归档校验失败，需要重新核对"

    async def refresh(self, closed: str | None, *, backfill: bool = False) -> None:
        # On a new installation, request only five sessions. A deeper backfill is opt-in.
        if not backfill and (not closed or self._lock.locked()
                             or (self.report and self.report["through"] >= closed)
                             or (self._next_attempt and datetime.now(SHANGHAI) < self._next_attempt)):
            return
        async with self._lock:
            self._next_attempt = datetime.now(SHANGHAI) + timedelta(minutes=45)
            try:
                count = max(HORIZONS) if backfill else min(max(HORIZONS), max(5, len(self.sessions) + 1))
                series = await collect(self.sessions, count)
                if self.report and series[-1]["days"][3] < self.report["through"]:
                    raise ValueError("隔夜观察日期不应倒退")
                if closed and series[-1]["days"][3] != closed:
                    raise ValueError("待同花顺确认最新收盘")
                if series != self.sessions:
                    await self.publish({"sessions": series, "hash": digest(series),
                                        "fetched_at": datetime.now(SHANGHAI).isoformat(timespec="seconds")}, save=True)
                self.error = None
            except Exception as exc:
                logger.warning("Overnight refresh failed: %s", type(exc).__name__)
                self.error = str(exc) if isinstance(exc, ValueError) else "隔夜行情暂不可用"
                if backfill:
                    raise


overnight = OvernightStudy()
