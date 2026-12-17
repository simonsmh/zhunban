"""ETF board, ported from Hive's catalogue and same-clock volume comparison."""
from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
import json
import logging
from pathlib import Path
from typing import Any

import httpx

from app.db.datasets import prune_datasets, read_dataset, save_dataset, save_datasets
from app.services.transport import provider_tls
from app.services.fund_data import Bar, closed_sessions, fund_bars, trading_calendar
from app.services.fuyao import FuyaoMarketData, SHANGHAI, _items, _number, _shanghai_datetime
from app.services.fund_events import RETIRED
from app.services.fund_charts import ChartPack, encode_charts
from app.services.fund_disclosures import NASDAQ100, SP500, disclosures
from app.services.research_data import UNIVERSE
from app.services import fund_minutes
from app.services.data_sources import Clock, Observation, Provider, Status
from app.services.product_shadow import shadow

logger = logging.getLogger(__name__)
CATALOG = json.loads((Path(__file__).parents[1] / "data/etfs.json").read_text(encoding="utf-8"))
FUNDS = {item["thscode"]: item for item in CATALOG["items"]}
# A family is a directory filter only, never a blended benchmark or a new
# research universe. Additional listings use the existing batch quote path.
GOLD = json.loads((Path(__file__).parents[1] / "data/gold_etfs.json").read_text(encoding="utf-8"))
TREASURIES = json.loads((Path(__file__).parents[1] / "data/treasury_etfs.json").read_text(encoding="utf-8"))
for _family, _catalogue in (("黄金", GOLD), ("国债", TREASURIES)):
    for _group, _members in _catalogue["groups"].items():
        for _code, _name in _members.items():
            FUNDS[_code] = {"thscode": _code, "name": _name, "group": _group,
                            "family": _family, "sampled": False}
# Each cross-border peer group tracks one index. Only S&P funds have replication research.
for _group, _members in (("标普500", SP500), ("纳斯达克100", NASDAQ100)):
    for _code, _name in _members.items():
        FUNDS[_code] = {"thscode": _code, "name": _name, "group": _group, "sampled": True,
                        "cross_border": True, "supplement": _code in SP500}
# Mainland-listed Hong Kong equity funds share a filter, never a blended return.
HK = json.loads((Path(__file__).parents[1] / "data/hk_etfs.json").read_text(encoding="utf-8"))
for _group, _members in HK["groups"].items():
    for _code, _name in _members.items():
        FUNDS[_code] = {"thscode": _code, "name": _name, "group": _group, "family": "港股",
                        "sampled": False, "cross_border": True, "benchmark_code": HK["benchmarks"][_group]["code"]}
        if _code in HK["profile_names"]:
            FUNDS[_code]["profile_name"] = HK["profile_names"][_code]
for _code in UNIVERSE:
    FUNDS[_code] = {**FUNDS[_code], "sampled": True, "research": True}
GROUPS = Counter(item["group"] for item in FUNDS.values())

# A fee or target is meaningful only for the exact catalogue entry verified at collection.
PROFILES = json.loads((Path(__file__).parents[1] / "data/etf_profiles.json").read_text(encoding="utf-8"))
PROFILES["items"] = {s: item for s, item in PROFILES["items"].items() if s in FUNDS
                     and item["name"] == FUNDS[s]["name"] and item["group"] == FUNDS[s]["group"]}
ANCHOR = "510300.SH"
CLOSE_KEY = "etf.close.v1"
SLOT_PREFIX = "etf.live."
BOARD_KEY = "etf.board.v1"
CALENDAR_KEY = "market.calendar.v1"
CALENDAR_PRIMARY = "同花顺交易日历"


def retired_since(code: str, day: str) -> dict | None:
    event = RETIRED.get(code)
    return event if event and day and day >= event["halted"] else None


def quote_from_bars(rows: list[Bar], previous: str, source: str) -> dict[str, Any]:
    last = rows[-1]
    base = rows[-2] if len(rows) >= 2 and rows[-2].day == previous else None
    return {
        "date": last.day, "slot": "15:00", "price": last.close, "amount": last.amount,
        "pct": round((last.close / base.close - 1) * 100, 4) if base else None,
        "base": base.amount if base else None, "source": source,
    }


def aggregate(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group prices use turnover weights. Ratio uses only the intersection, with identical weights' universe."""
    grouped = defaultdict(list)
    for row in items:
        if row.get("amount") and row["amount"] > 0:
            grouped[row["group"]].append(row)
    result = []
    for name, count in GROUPS.most_common():
        rows = grouped[name]
        priced = [r for r in rows if r.get("pct") is not None]
        paired = [r for r in rows if r.get("base") and r["base"] > 0]
        amount = sum(r["amount"] for r in rows) if rows else None
        pct = (sum(r["amount"] * r["pct"] for r in priced) / sum(r["amount"] for r in priced)) if priced else None
        base = sum(r["base"] for r in paired) if paired else None
        compared = sum(r["amount"] for r in paired) if paired else None
        ratio = compared / base if base else None
        result.append({"name": name, "count": count, "covered": len(rows), "paired": len(paired),
                       "amount": amount, "base": base, "compared": compared, "pct": pct, "ratio": ratio})
    return result


def build_board(quotes: dict[str, dict], day: str, previous: str, slot: str, calendar: str) -> dict[str, Any]:
    rows = []
    for code, meta in FUNDS.items():
        quote = quotes.get(code)
        row = {**meta, "price": None, "amount": None, "pct": None, "base": None, "source": None, "ratio": None}
        if event := retired_since(code, day):
            row["retirement"] = event
        elif quote and quote.get("date") == day and quote.get("slot") == slot:
            row.update(quote)
            if row.get("base") and row["base"] > 0 and row["amount"] > 0:
                row["ratio"] = row["amount"] / row["base"]
        rows.append(row)
    return {"catalog_date": CATALOG["fetchedAt"], "date": day, "previous_date": previous, "slot": slot,
            "retired": sum("retirement" in r for r in rows),
            "updated_at": datetime.now(SHANGHAI).isoformat(timespec="seconds"), "calendar": calendar,
            "groups": aggregate(rows), "items": rows, "covered": sum(r["price"] is not None for r in rows)}


def _restore_board(saved: dict, history: dict) -> dict:
    """Apply the current catalogue and issuer notices without inventing a fresh observation."""
    fields = ("price", "amount", "pct", "base", "source", "base_source", "base_timestamp", "timestamp")
    quotes = {
        row["thscode"]: {"date": saved["date"], "slot": saved["slot"],
                         **{k: row[k] for k in fields if k in row}}
        for row in saved["items"] if row.get("price") is not None and row.get("amount")
    }
    board = build_board(quotes, saved["date"], saved["previous_date"], saved["slot"], saved["calendar"])
    board["updated_at"] = saved["updated_at"]
    samples = {r["thscode"]: r["samples"] for r in saved["items"] if r.get("samples")}
    for row in board["items"]:
        if row["thscode"] in samples and not row.get("retirement"):
            row["samples"] = samples[row["thscode"]]
        points = history.get(row["thscode"], {}).get("points")
        row["last_date"] = points[-1][0] if points else None
    return board


def _live_slot(at: datetime) -> str | None:
    if at.weekday() > 4:
        return None
    clock = at.time()
    if time(9, 30) <= clock <= time(11, 31) or time(13) <= clock < time(15):
        return at.strftime("%H:%M")
    return None


class EtfBoard:
    def __init__(self) -> None:
        self.api = FuyaoMarketData()
        self.archive: dict = {}
        self.board: dict = build_board({}, "", "", "", "")
        self.calendar: list[date] = []
        self.calendar_source = ""
        self._checked_at: datetime | None = None
        self._calendar_retry: datetime | None = None
        self._next_retry: datetime | None = None
        self._last_live: datetime | None = None
        self._lock = asyncio.Lock()
        self.error: str | None = None
        self.turnover: dict = {}
        self._turnover_retry: datetime | None = None
        self._turnover_lock = asyncio.Lock()
        self.chart_pack: ChartPack | None = None

    async def _pack_charts(self) -> None:
        closed, minutes = self.archive, self.turnover
        if not closed.get("history"):
            return
        charts = {code: self.chart(code) for code in FUNDS}
        try:
            packed = await asyncio.to_thread(encode_charts, charts)
        except (KeyError, TypeError, ValueError, ArithmeticError):
            logger.exception("ETF pack unavailable, retain individual charts")
            return
        if self.archive is closed and self.turnover is minutes:
            self.chart_pack = packed

    async def restore(self) -> None:
        self.turnover = await read_dataset(fund_minutes.KEY) or {}
        calendar = await read_dataset(CALENDAR_KEY)
        if calendar:
            self.calendar = [date.fromisoformat(day) for day in calendar["days"]]
            self.calendar_source = calendar["source"]
            self._checked_at = datetime.fromisoformat(calendar["checked_at"])
        self.archive = await read_dataset(CLOSE_KEY) or {}
        if self.archive:
            self.board = _restore_board(self.archive["board"], self.archive.get("history", {}))
            self.archive["board"] = self.board
        live = await read_dataset(BOARD_KEY)
        if live and (live["date"], live["slot"]) > (self.board["date"], self.board["slot"]):
            self.board = _restore_board(live, self.archive.get("history", {}))
        await self._pack_charts()

    def verified_calendar(self, day: date) -> list[date]:
        return self.calendar if self._checked_at and self._checked_at.date() == day else []

    def plan_day(self) -> date | None:
        """A weekend/after-close plan belongs to the next verified trading session."""
        now = datetime.now(SHANGHAI)
        if not self._checked_at or now - self._checked_at > timedelta(days=2):
            return None
        return next((d for d in self.calendar if d > now.date() or
                     d == now.date() and now.time() < time(15)), None)

    def view(self) -> dict[str, Any]:
        now = datetime.now(SHANGHAI)
        board = self.board
        stale = True
        if self.calendar and board["date"]:
            expected = closed_sessions(self.calendar, now)
            if now.date() in self.calendar and time(9, 30) <= now.time() < time(15, 10):
                stamp = datetime.fromisoformat(board["updated_at"])
                lunch = time(11, 30) <= now.time() < time(13, 1) and board["slot"] >= "11:29"
                stale = board["date"] != now.date().isoformat() or (not lunch and now - stamp > timedelta(minutes=12))
            elif expected:
                stale = board["date"] != expected[-1].isoformat() or board["slot"] != "15:00"
            if not self.verified_calendar(now.date()) or self.error:
                stale = True
        return {**board, "stale": stale, "refreshing": self._lock.locked(), "error": self.error,
                "turnover_as_of": self.turnover.get("as_of"), "turnover_count": self.turnover.get("count", 0),
                "chart_version": self.chart_pack.version if self.chart_pack else None,
                "disclosures": disclosures.data, "profiles": PROFILES, "anchor": self.chart(ANCHOR)}

    def chart(self, code: str) -> dict[str, Any]:
        chart = {**FUNDS[code], **self.archive.get("history", {}).get(code, {"points": [], "source": None})}
        days = self.turnover.get("days", {})
        closed = self.archive.get("board", {})
        last_day, prior_day = closed.get("date"), closed.get("previous_date")
        latest = days.get(last_day, {}).get(code)
        prior = days.get(prior_day, {}).get(code)
        if latest and prior:
            left = fund_minutes.origin(self.turnover, last_day, code)
            right = fund_minutes.origin(self.turnover, prior_day, code)
            chart["turnover"] = {
                "source": left if left == right else f"{last_day} {left}、{prior_day} {right}", "day": last_day, "previous": prior_day,
                "times": fund_minutes.MINUTES, "latest": latest, "prior": prior,
            }
        return chart

    async def refresh_turnover(self) -> bool:
        """Fill the previous-session baseline even on a new installation. Never delay the main board."""
        now = datetime.now(SHANGHAI)
        archive = self.archive
        closed = archive.get("board") or {}
        end, previous = closed.get("date"), closed.get("previous_date")
        if not end or not previous or self._turnover_lock.locked() or (self._turnover_retry and now < self._turnover_retry):
            return False
        active = [s for s in FUNDS if s in archive["quotes"] and not retired_since(s, end)]
        cached = self.turnover.get("days", {})
        days = {d: dict(cached.get(d, {})) for d in (previous, end)}
        sources = {d: {s: fund_minutes.origin(self.turnover, d, s) for s in days[d]} for d in days}
        todo = sorted((s for s in active if any(s not in values for values in days.values())),
                      key=lambda s: (s in UNIVERSE, FUNDS[s]["sampled"]))
        if not todo:
            return False
        async with self._turnover_lock:
            self._turnover_retry = now + timedelta(hours=2)
            async with httpx.AsyncClient(verify=provider_tls(), timeout=10) as client:
                async def collect() -> None:
                    while todo:
                        code = todo.pop()
                        daily = archive["quotes"][code]
                        minutes = await fund_minutes.fetch_minutes(client, code)
                        fallback = None
                        for d in (previous, end):
                            expected = daily["amount"] if d == end else daily["base"]
                            if expected and code not in days[d]:
                                values = fund_minutes.verified_turnover(
                                    minutes.get(d, []), d, expected, daily["price"] if d == end else None,
                                )
                                source = fund_minutes.SOURCE
                                if not values:
                                    if fallback is None:
                                        fallback = await fund_minutes.tencent_sessions(client, code)
                                    values = fund_minutes.tencent_turnover(
                                        fallback.get(d, []), expected, daily["price"] if d == end else None,
                                    )
                                    source = fund_minutes.TENCENT
                                if values:
                                    days[d][code] = values
                                    sources[d][code] = source

                await asyncio.gather(collect(), collect())
            if not days[end] or self.archive.get("board", {}).get("date") != end:
                return False
            result = {"as_of": end, "days": days, "sources": sources,
                      "count": len(days[previous].keys() & days[end].keys())}
            if self.turnover == result:
                return False
            await save_dataset(fund_minutes.KEY, result)
            self.turnover = result
            self.chart_pack = None
            await self._pack_charts()
            return True

    async def _close(self, client: httpx.AsyncClient, day: date, previous: date) -> None:
        day_str = day.isoformat()
        same_day = self.archive.get("board", {}).get("date") == day_str
        history = self.archive.get("history", {}).copy()
        quotes = self.archive.get("quotes", {}).copy() if same_day else {}
        # Start with the dashboard chart and one fund per group, then fill the entire catalogue.
        queue = list(dict.fromkeys([ANCHOR] + [next(s for s in FUNDS if FUNDS[s]["group"] == g) for g in GROUPS]
                                   + list(FUNDS)))
        queue = [s for s in reversed(queue) if s not in quotes and not (retired_since(s, day_str) and s in history)]
        start = day - timedelta(days=380)

        def publish() -> None:
            board = build_board(quotes, day_str, previous.isoformat(), "15:00", self.calendar_source)
            for row in board["items"]:
                points = history.get(row["thscode"], {}).get("points")
                row["last_date"] = points[-1][0] if points else None
            self.chart_pack = None
            self.archive = {"board": board, "history": history.copy(), "quotes": quotes.copy()}
            if (board["date"], board["slot"]) >= (self.board["date"], self.board["slot"]):
                self.board = board

        async def collect() -> None:
            while queue:
                code = queue.pop()
                source, rows = await fund_bars(client, self.api, code, start, day)
                if rows:
                    history[code] = {"points": [[r.day, r.close] for r in rows], "source": source}
                if not rows or rows[-1].day != day_str:
                    continue
                quotes[code] = quote_from_bars(rows, previous.isoformat(), source)
                if code == ANCHOR or len(quotes) % 24 == 0:
                    publish()

        await asyncio.gather(collect(), collect())
        if not quotes:
            self.error = "收盘日线暂不可用，保留上一次快照"
            return
        publish()
        self.error = None
        if not same_day:
            self._turnover_retry = None
        await save_dataset(CLOSE_KEY, self.archive)
        await self._pack_charts()
        await prune_datasets(SLOT_PREFIX, (day - timedelta(days=21)).isoformat())

    def _compare(self, code: str, current: dict, previous: date, prior: dict) -> dict:
        day = date.fromisoformat(current["date"])
        stamp = datetime.fromisoformat(current["timestamp"]) - timedelta(days=(day - previous).days)
        base, base_stamp, source = None, None, None
        last = prior.get(code)
        if (last and last["date"] == previous.isoformat() and last.get("amount", 0) > 0
                and abs((stamp - datetime.fromisoformat(last["timestamp"])).total_seconds()) <= 60):
            base, base_stamp, source = last["amount"], last["timestamp"], last["source"]
        elif point := fund_minutes.baseline(self.turnover, code, stamp):
            base, base_stamp = point
            source = fund_minutes.origin(self.turnover, previous.isoformat(), code)
        return {**current, "base": base, "base_timestamp": base_stamp, "base_source": source}

    async def _intraday(self, client: httpx.AsyncClient, now: datetime, previous: date) -> None:
        # Keep Hive's primary sample. Dated batch quotes also cover the rest of the catalogue.
        slot, day = _live_slot(now), now.date().isoformat()
        if (not slot or now.minute % 10 or (self.board["date"], self.board["slot"]) >= (day, slot)
                or (self._last_live and now - self._last_live < timedelta(minutes=8))):
            return

        def fresh(stamp: datetime | None, provider: Provider = Provider.TENCENT) -> bool:
            if stamp is None or abs((stamp - now).total_seconds()) > 60:
                return False
            received = datetime.now(SHANGHAI)
            clock = Clock.CAPTURE if provider == Provider.FUYAO else Clock.EXCHANGE
            # Capture time is acceptable only here, for indicator samples after
            # the independent Tencent quote/minute tape confirmed this session.
            evidence = Observation(provider, stamp.date(), stamp, received, clock)
            return evidence.status(received, now.date(), max_age=timedelta(seconds=90),
                                   future=timedelta(seconds=5), window=lambda t: bool(_live_slot(t)),
                                   allow_capture=True) == Status.FRESH

        active = [code for code in FUNDS if not retired_since(code, day)]
        quotes = {}
        samples = {r["thscode"]: r["samples"] for r in self.board["items"]
                   if self.board["date"] == day and r.get("samples")}
        prior = await read_dataset(f"{SLOT_PREFIX}{previous}.{slot}") or {}

        def capture(code: str, stamp: datetime | None, amount: float | None, price: float | None,
                    pct: float | None, source: str, provider: Provider) -> None:
            if not fresh(stamp, provider) or not price or price <= 0 or not amount or amount <= 0:
                return
            # Fuyao timestamps can indicate request time. Reject an unchanged closing snapshot.
            closed = self.archive.get("quotes", {}).get(code)
            if (closed and closed.get("date") != day and price == closed.get("price")
                    and abs(amount - closed.get("amount", 0)) <= max(1, amount * 0.000001)):
                return
            trace = samples.get(code)
            if trace and (amount < trace[-1]["amount"] or stamp.isoformat() <= trace[-1]["timestamp"]):
                return
            current = self._compare(code, {
                "price": price, "amount": amount, "date": day, "slot": slot, "pct": pct,
                "timestamp": stamp.isoformat(), "source": source,
            }, previous, prior)
            previous_base = next((p["base"] for p in reversed(trace or []) if p["base"]), None)
            if previous_base and current["base"] and current["base"] < previous_base:
                current.update(base=None, base_timestamp=None, base_source=None)
            quotes[code] = current

        qq = {}
        for start in range(0, len(active), 60):
            qq.update(await fund_minutes.dated_quotes(client, active[start:start + 60]))
        if not fresh(qq.get(ANCHOR, {}).get("timestamp")):
            minutes = await fund_minutes.fetch_minutes(client, ANCHOR)
            if not fund_minutes.confirms_session(minutes.get(day, []), datetime.now(SHANGHAI)):
                return
        for code, row in qq.items():
            capture(code, row["timestamp"], row["amount"], row["price"],
                    round((row["price"] / row["previous"] - 1) * 100, 4), "腾讯行情", Provider.TENCENT)

        targets = sorted((code for code in active if FUNDS[code]["sampled"]), key=lambda code: code in UNIVERSE)

        async def collect() -> None:
            while targets and self.api.enabled and (datetime.now(SHANGHAI) - now).total_seconds() < 52:
                code = targets.pop()
                payload = await self.api._get(client, "/api/fund/market/snapshot", {"thscode": code})
                ts = _shanghai_datetime(payload.get("timestamp"))
                row = next((it for it in _items(payload) if it.get("thscode") == code), {})
                capture(code, ts, _number(row.get("turnover")), _number(row.get("last_price")),
                        _number(row.get("price_change_ratio_pct")), "同花顺扶摇", Provider.FUYAO)

        await asyncio.gather(collect(), collect())
        if not quotes:
            return
        if shadow.enabled:
            # One bounded check for each already-selected source in this slot,
            # no extra fund query or scope-specific observation.
            seen = set()
            checked = datetime.now(SHANGHAI)
            for row in quotes.values():
                if row["source"] not in seen:
                    shadow.observe(shadow.selected_etf, row, now.date(), checked)
                    seen.add(row["source"])
        board = build_board(quotes, day, previous.isoformat(), slot, self.calendar_source)
        for row in board["items"]:
            code = row["thscode"]
            trace = list(samples.get(code, []))
            if code in quotes:
                trace.append({k: row[k] for k in ("slot", "timestamp", "amount", "source",
                                                  "base", "base_timestamp", "base_source")})
            if trace:
                row["samples"] = trace
            points = self.archive.get("history", {}).get(code, {}).get("points")
            row["last_date"] = points[-1][0] if points else None
        await save_datasets({f"{SLOT_PREFIX}{day}.{slot}": quotes, BOARD_KEY: board})
        self.board, self._last_live, self.error = board, now, None

    async def _refresh_calendar(self, client: httpx.AsyncClient, now: datetime) -> bool:
        """Historical bars cannot confirm a future open. Retry a degraded source before the next window."""
        today = now.date()
        current = self.verified_calendar(today)
        if self._calendar_retry and self._calendar_retry.date() == today and now < self._calendar_retry:
            return bool(current)
        primary = bool(current and self.calendar_source == CALENDAR_PRIMARY and current[-1] >= today)
        if current and self._checked_at:
            # With no key, the reference ETF can only confirm today once trading has started.
            waiting = self.api.enabled and (not primary or current[-1] == today)
            waiting |= _live_slot(now) is not None and not primary and current[-1] < today
            lifetime = timedelta(minutes=5) if waiting else timedelta(hours=4)
            if now - self._checked_at < lifetime:
                return True

        source, days = await trading_calendar(client, self.api, now)
        if len(days) < 2 or primary and (source != CALENDAR_PRIMARY or days[-1] < today):
            # Never discard a same-day exchange calendar on a failed refresh, or redate yesterday's.
            self._calendar_retry = now + timedelta(minutes=5)
            if not current:
                self.error = "交易日历暂不可用"
            return bool(current)
        await save_dataset(CALENDAR_KEY, {"days": [day.isoformat() for day in days],
                                          "source": source, "checked_at": now.isoformat()})
        self._checked_at, self.calendar, self.calendar_source = now, days, source
        self._calendar_retry, self.error = None, None
        return True

    async def refresh(self) -> None:
        if self._lock.locked():
            return
        async with self._lock:
            now = datetime.now(SHANGHAI)
            try:
                async with httpx.AsyncClient(verify=provider_tls(), timeout=10) as client:
                    if not await self._refresh_calendar(client, now):
                        return
                    closed = closed_sessions(self.calendar, now)
                    saved = self.archive.get("board", {})
                    if (len(closed) >= 2 and (not self._next_retry or now > self._next_retry)
                            and (saved.get("date", "") < closed[-1].isoformat() or
                                 (saved.get("date") == closed[-1].isoformat() and saved["covered"] + saved.get("retired", 0) < len(FUNDS)))):
                        self._next_retry = now + timedelta(minutes=30)
                        await self._close(client, closed[-1], closed[-2])
                    if now.date() in self.calendar[1:]:
                        previous = self.calendar[self.calendar.index(now.date()) - 1]
                        await self._intraday(client, datetime.now(SHANGHAI), previous)
            except Exception:
                self.error = "行情同步失败，保留上一次快照"
                logger.exception("ETF sync failed")


etf_board = EtfBoard()
