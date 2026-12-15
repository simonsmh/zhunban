"""Read-only, single-worker cache of opening auction evidence. No account or plan state."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import Decimal, DecimalException
import logging
import re
from time import monotonic
from typing import TYPE_CHECKING

from cachetools import TTLCache
import httpx

from app.engine.calculator import calc_limit_up_price
from app.services.adapters import DEFAULT_HEADERS, LiveOrderbookSnapshot, to_eastmoney_secid
from app.services.fuyao import AUCTION_END, SHANGHAI, AuctionQuote
from app.services.transport import provider_tls

if TYPE_CHECKING:
    from app.services.market_data import MarketDataService

logger = logging.getLogger(__name__)
CONTINUOUS = time(9, 30)
TICKER = re.compile(r"(?:SH|SZ|[01]\.)?((?:00[0-3]|60[0135])[0-9]{3})(?:\.(?:SH|SZ))?", re.I)


def ticker(raw: str) -> str:
    match = TICKER.fullmatch(raw.strip())
    return match[1] if match else ""


@dataclass(frozen=True)
class Evidence:
    state: str
    quote: AuctionQuote | None = None
    sealed: bool | None = None


def opening_book(book: LiveOrderbookSnapshot | None, code: str, now: datetime) -> bool:
    if not book or not book.quote_at:
        return False
    stamp = book.quote_at.astimezone(SHANGHAI) if book.quote_at.tzinfo else book.quote_at.replace(tzinfo=SHANGHAI)
    return (stamp.date() == now.date() and AUCTION_END <= stamp.time() < CONTINUOUS and stamp <= now
            and book.stock_code == code
            and all(v is not None and v.is_finite() and v > 0
                    for v in (book.reported_prev_close, book.reported_open_price)))


def _quote(previous: Decimal, opening: Decimal, source: str) -> AuctionQuote:
    pct = round(float((opening - previous) / previous * 100), 2)
    return AuctionQuote(previous, opening, pct, None, None, source)


async def dated_print(client: httpx.AsyncClient, code: str, day: date) -> Evidence:
    """Require an executed auction print, not an indicative quote or a 09:30 daily open."""
    secid = to_eastmoney_secid(code)
    try:
        response = await client.get(
            "https://push2his.eastmoney.com/api/qt/stock/trends2/get",
            params={"fields1": "f1,f2,f3,f4,f5,f6,f8", "fields2": "f51,f52,f53,f56,f58",
                    "secid": secid, "iscr": 1, "iscca": 1, "ndays": 1},
            headers=DEFAULT_HEADERS, timeout=2.5,
        )
        if response.status_code == 429:
            return Evidence("throttled")
        response.raise_for_status()
        data = response.json()["data"]
        if data["code"] != code or str(data["market"]) != secid[0]:
            return Evidence("missing")
        previous = Decimal(str(data["preClose"]))
        prices = set()
        for row in data["trends"]:
            stamp, _, price, volume, _ = row.split(",")
            # EastMoney may put the matched volume in the interval ending
            # 09:26. Never use a zero-volume 09:25 indication by itself.
            if not stamp.startswith(f"{day} "):
                return Evidence("missing")
            if stamp[11:] in ("09:25", "09:26"):
                size = Decimal(volume)
                if size.is_finite() and size > 0:
                    prices.add(Decimal(price))
        if len(prices) == 1 and previous.is_finite() and previous > 0:
            price = prices.pop()
            if price.is_finite() and price > 0:
                return Evidence("ready", _quote(previous, price, "东财竞价成交"))
        return Evidence("missing")
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError, DecimalException):
        return Evidence("failed")


class AuctionFeed:
    """Share only dated public quotes. A GET and scheduler never apply screening rules."""

    def __init__(self, market: MarketDataService):
        self.market = market
        self._backup_after = 0.0
        self._cache: TTLCache[tuple[date, str], Evidence] = TTLCache(maxsize=8192, ttl=8 * 3600)
        self._retry: TTLCache[tuple[date, str], float] = TTLCache(maxsize=8192, ttl=300)
        self._tasks: dict[tuple[date, str], asyncio.Task] = {}

    def get(self, day: date, code: str) -> Evidence:
        key = (day, ticker(code))
        return self._cache.get(key) or Evidence("loading" if key in self._tasks else "failed")

    def request(self, codes: list[str], now: datetime) -> set[asyncio.Task]:
        if not AUCTION_END <= now.time() < time(15) or now.weekday() >= 5:
            return set()
        jobs, todo = set(), []
        day = now.date()
        for code in dict.fromkeys(ticker(raw) for raw in codes):
            if not code:
                continue
            key = (day, code)
            if key in self._tasks:
                jobs.add(self._tasks[key])
                continue
            cached = self._cache.get(key)
            if cached and (cached.state == "ready" or (cached.quote and now.time() >= CONTINUOUS)):
                continue
            if monotonic() >= self._retry.get(key, 0):
                todo.append(code)
        if todo:
            job = asyncio.create_task(self._load(day, todo))
            for code in todo:
                self._tasks[day, code] = job
            jobs.add(job)
        return jobs

    async def _load(self, day: date, codes: list[str]) -> None:
        try:
            async with self.market._get_lock("auction"):
                now = datetime.now(SHANGHAI)
                if now.date() != day or not AUCTION_END <= now.time() < time(15):
                    return
                await self._collect(codes, now)
        except Exception as exc:
            logger.warning("Auction refresh unavailable: %s", type(exc).__name__)
        finally:
            # Coalesce page polls and scheduler ticks while allowing a retry
            # before the auction book is replaced by continuous quotes.
            backoff = 15 if datetime.now(SHANGHAI).time() < CONTINUOUS else 150
            for code in codes:
                self._retry[day, code] = monotonic() + backoff
                self._tasks.pop((day, code), None)

    async def _collect(self, codes: list[str], now: datetime) -> None:
        day = now.date()
        issues: dict[str, str] = {}
        prior = {c: self.get(day, c).quote for c in codes}
        missing = [c for c in codes if not prior[c]]
        if missing:
            prior.update(await self.market.fetch_final_auction_quotes(missing, issues=issues))
        needs_book = [c for c, q in prior.items() if not q or q.open_price >= calc_limit_up_price(q.prev_close)]
        books = {c: self.market.live_orderbooks.get(c) for c in needs_book}
        if now.time() < CONTINUOUS:
            request = [c for c in needs_book if not opening_book(books[c], c, now)]
            if request:
                try:
                    books.update(await self.market.refresh_live_orderbooks(request, auction_date=day))
                except Exception as exc:
                    # A book outage must not discard a final auction quote.
                    logger.warning("Auction book unavailable: %s", type(exc).__name__)
        late = []
        for code, quote in prior.items():
            book = books.get(code)
            if not opening_book(book, code, datetime.now(SHANGHAI)):
                book = None
            if quote is None and book and book.amount_wan > 0:
                source = {"eastmoney_l5": "东财", "sina_l5": "新浪", "tencent_l5": "腾讯"}.get(book.source, "")
                quote = replace(_quote(book.reported_prev_close, book.reported_open_price, source + "竞价盘口"),
                                volume_ratio=book.vol_ratio, float_cap_yi=book.reported_float_cap_yi)
            if quote is None:
                if now.time() >= CONTINUOUS:
                    late.append(code)
                else:
                    self._cache[day, code] = Evidence(issues.get(code, "failed"))
                continue
            if quote.open_price >= calc_limit_up_price(quote.prev_close):
                if (not book or book.reported_prev_close != quote.prev_close
                        or book.reported_open_price != quote.open_price or not book.asks):
                    self._cache[day, code] = Evidence("needs_book", quote)
                    continue
                ask = book.asks[0]
                # Absence of all depth is not evidence of a sealed limit.
                if ask.hands < 0 or (ask.hands == 0 and not (
                    book.bids and book.bids[0].hands > 0 and Decimal(str(book.bids[0].price)) == quote.open_price
                )):
                    self._cache[day, code] = Evidence("needs_book", quote)
                    continue
                self._cache[day, code] = Evidence("ready", quote, ask.hands == 0)
            else:
                self._cache[day, code] = Evidence("ready", quote)
        if late:
            # No ordinary book, current price, 09:30 bar or daily open can prove a 09:25 match.
            async with httpx.AsyncClient(verify=provider_tls()) as client:
                for i in range(0, len(late), 3):
                    batch = late[i:i + 3]
                    if self._backup_after > monotonic():
                        results = [Evidence("failed")] * len(batch)
                    else:
                        results = await asyncio.gather(*(dated_print(client, code, day) for code in batch))
                    for code, result in zip(batch, results):
                        if result.state == "throttled":
                            self._backup_after = monotonic() + 180
                            result = Evidence("failed")
                        q = result.quote
                        if q and q.open_price >= calc_limit_up_price(q.prev_close):
                            result = Evidence("needs_book", q)
                        elif not q and code in issues:
                            result = Evidence(issues[code])
                        self._cache[day, code] = result

    async def stop(self) -> None:
        jobs = set(self._tasks.values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        self._tasks.clear()
