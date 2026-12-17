from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import logging
import math
import re
from typing import Any

from cachetools import TTLCache
import httpx

from app.config import get_settings
from app.services.adapters import (
    PRIOR_SAMPLE_LIMIT, PriorWinners, _enrich_kline_indicators, summarize_limit_pools,
    tencent_prior_winners, trading_date_iso, usable_winner_quote, winner_codes,
)
from app.services.data_sources import ProviderQuota, SHANGHAI

logger = logging.getLogger(__name__)
FUYAO_URL = "https://fuyao.aicubes.cn"
LIMIT_POOLS = "/api/a-share/special-data"
AUCTION_END = time(9, 25)
POOL_PAGE_SIZE = 200
STOCK_SYMBOL = re.compile(r"([0-9]{6})\.(?:SH|SZ|BJ)")
MARKET_INDICES = {
    "000001.SH": ("000001", "上证指数"),
    "399001.SZ": ("399001", "深证成指"),
    "399006.SZ": ("399006", "创业板指"),
}
_quota = ProviderQuota(capacity=10)


def _background_request(path: str, params: dict[str, Any]) -> bool:
    return ("/historical" in path or "/performance/" in path
            or "/constituents/" in path
            or path == "/api/a-share/prices/snapshot" and "offset" in params)


@dataclass(frozen=True)
class AuctionQuote:
    prev_close: Decimal
    open_price: Decimal
    pct_change: float
    volume_ratio: float | None
    float_cap_yi: float | None
    source: str = "扶摇竞价"


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _shanghai_datetime(value: Any) -> datetime | None:
    timestamp = _number(value)
    if timestamp is None:
        return None
    try:
        return datetime.fromtimestamp(timestamp / 1000, tz=SHANGHAI)
    except (ValueError, OSError, OverflowError):
        return None


def _same_session(data: dict[str, Any], day: date) -> bool:
    # Some provider variants include a date in addition to the response stamp.
    for field in ("trade_date", "date"):
        if field in data and trading_date_iso(data[field]) != day.isoformat():
            return False
    if "date_ms" in data:
        stamp = _shanghai_datetime(data["date_ms"])
        return stamp is not None and stamp.date() == day
    return True


def _items(data: dict[str, Any]) -> list[dict[str, Any]]:
    rows = data.get("item")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _pool_stock(row: dict[str, Any]) -> tuple[str, str] | None:
    symbol, name = row.get("thscode"), row.get("name")
    if not isinstance(symbol, str) or not STOCK_SYMBOL.fullmatch(symbol):
        return None
    return (symbol, name) if isinstance(name, str) and name.strip() else None


def _pool_clock(value: Any) -> int | None:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{2}:[0-9]{2}", value):
        return None
    try:
        clock = time.fromisoformat(value)
    except ValueError:
        return None
    return clock.hour * 10000 + clock.minute * 100


def _pool_rows(rows: list[dict[str, Any]], kind: str, *, for_archive: bool = False) -> list[dict[str, Any]] | None:
    result = []
    for row in rows:
        stock = _pool_stock(row)
        if stock is None:
            return None
        symbol, name = stock
        if row.get("is_st") is True or "ST" in name.upper():
            continue
        normalized = {"c": symbol[:6], "n": name, "symbol": symbol, "zdp": _number(row.get("price_change_ratio_pct"))}
        if kind == "up":
            at = _pool_clock(row.get("limit_up_time"))
            opens = row.get("open_times")
            boards = row.get("continue_day_cnt")
            if (
                at is None or at < 92500 or type(boards) is not int or boards < 0
                or (opens is not None and (type(opens) is not int or opens < 0))
                or (at == 92500 and opens is None and not for_archive)
            ):
                return None
            normalized.update(
                lbc=boards, zbc=opens, fund=_number(row.get("seal_money")),
                close_price=row.get("last_price"), is_new=row.get("is_new") is True,
            )
            # With no reopening, the reported seal minute is both the first and the last.
            if type(opens) is int and opens == 0:
                normalized.update(fbt=at, lbt=at)
        elif kind == "break":
            normalized.update(zbc=row.get("open_times"), fbt=_pool_clock(row.get("first_seal_time")),
                              close_price=_number(row.get("last_price")), is_new=row.get("is_new") is True)
        result.append(normalized)
    return result


class FuyaoMarketData:
    def __init__(self) -> None:
        self._symbols: TTLCache[tuple[str, bool], tuple[str, str]] = TTLCache(
            maxsize=512, ttl=24 * 60 * 60
        )
        self._sessions: TTLCache[date, list[date]] = TTLCache(maxsize=2, ttl=3600)
        self._closing_pools: TTLCache[date, list[dict[str, Any]]] = TTLCache(maxsize=3, ttl=3600)
        self._industries: TTLCache[str, str] = TTLCache(maxsize=1024, ttl=86400)

    @property
    def enabled(self) -> bool:
        return bool(get_settings().hithink_finance_api_key.get_secret_value().strip())

    async def _get(
        self, client: httpx.AsyncClient, path: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        key = get_settings().hithink_finance_api_key.get_secret_value().strip()
        if not key or not _quota.acquire(background=_background_request(path, params)):
            return {}
        try:
            response = await client.get(
                f"{FUYAO_URL}{path}",
                params=params,
                headers={"X-api-key": key},
                follow_redirects=False,
                timeout=3.0,
            )
            if response.status_code == 429:
                hint = response.headers.get("Retry-After", "")
                _quota.throttle(min(3600, int(hint)) if hint.isascii() and hint.isdigit() and len(hint) <= 5 else 0)
                return {}
            envelope = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("Fuyao %s failed: %s", path, type(exc).__name__)
            return {}
        finally:
            _quota.release()
        if isinstance(envelope, dict):
            code = envelope.get("code")
            data = envelope.get("data")
            if code == 4001:
                _quota.throttle()
            if response.status_code == 200 and code == 0 and isinstance(data, dict):
                return data
            logger.debug(
                "Fuyao %s returned HTTP %d, code %s",
                path, response.status_code, code if isinstance(code, int) else None,
            )
        return {}

    async def _resolve_symbol(
        self, client: httpx.AsyncClient, code: str, is_index: bool = False
    ) -> tuple[str, str] | None:
        query = code.strip().upper()
        ticker = query.split(".", 1)[0]
        if not (len(ticker) == 6 and ticker.isascii() and ticker.isdigit()):
            return None
        if is_index:
            # Some standard indices use alternate tickers in Fuyao's metadata catalog.
            for symbol, (short_code, name) in MARKET_INDICES.items():
                if query in (symbol, short_code):
                    return symbol, name

        cache_key = (query, is_index)
        cached = self._symbols.get(cache_key)
        if cached is not None:
            return cached

        data = await self._get(
            client, "/api/meta/tickers/search",
            {"q": query, "asset_type": "a-share-index" if is_index else "a-share", "limit": 20},
        )
        matches = {
            row["thscode"]: row.get("name") or ticker
            for row in _items(data)
            if isinstance(row.get("thscode"), str)
            and (row["thscode"] == query or ("." not in query and row.get("ticker") == ticker))
        }
        if len(matches) == 1:
            symbol, name = next(iter(matches.items()))
            self._symbols[cache_key] = (symbol, name)
            return symbol, name
        return None

    async def daily_kline(
        self, client: httpx.AsyncClient, code: str, count: int, is_index: bool
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        resolved = await self._resolve_symbol(client, code, is_index)
        if resolved is None:
            return None
        symbol, name = resolved
        now = datetime.now(SHANGHAI)
        start = datetime.combine(now.date() - timedelta(days=count * 2 + 30), time.min, SHANGHAI)
        params = {
            "thscode": symbol, "interval": "1d",
            "start": int(start.timestamp() * 1000), "end": int(now.timestamp() * 1000),
        }
        segment = "a-share-index" if is_index else "a-share"
        if not is_index:
            params["adjust"] = "forward"
        data = await self._get(client, f"/api/{segment}/prices/historical", params)
        bars = {}
        for row in _items(data):
            day = _shanghai_datetime(row.get("date_ms"))
            prices = {field: _number(row.get(f"{field}_price")) for field in ("open", "high", "low", "close")}
            volume = _number(row.get("volume"))
            if day is None or not start.date() <= day.date() <= now.date() or None in prices.values():
                continue
            if volume is None or volume < 0:
                continue
            date_str = day.date().isoformat()
            # Fuyao returns shares. Existing chart adapters report lots of 100 shares.
            bars[date_str] = {"date": date_str, **prices, "volume": volume / 100}
        if not bars:
            return None
        latest = [bars[day] for day in sorted(bars)[-count:]]
        return {"name": name, "bars": _enrich_kline_indicators(latest), "source": "fuyao_kline"}

    async def trading_days(self, client: httpx.AsyncClient, start: date, end: date) -> set[date]:
        data = await self._get(client, "/api/a-share/calendar/trading-days", {
            "start_date": start.strftime("%Y%m%d"),
            "end_date": end.strftime("%Y%m%d"),
        })
        days = set()
        for row in _items(data):
            try:
                day = date.fromisoformat(row["date"])
            except (KeyError, TypeError, ValueError):
                continue
            if start <= day <= end:
                days.add(day)
        return days

    async def index_snapshot(self, client: httpx.AsyncClient) -> dict[str, Any] | None:
        data = await self._get(
            client, "/api/a-share-index/prices/snapshot", {"thscodes": ",".join(MARKET_INDICES)},
        )
        by_symbol = {row.get("thscode"): row for row in _items(data) if isinstance(row.get("thscode"), str)}
        indices = []
        for symbol, (code, name) in MARKET_INDICES.items():
            row = by_symbol.get(symbol, {})
            indices.append({
                "code": code, "name": name, "price": _number(row.get("last_price")),
                "change": _number(row.get("price_change")),
                "pct_change": _number(row.get("price_change_ratio_pct")),
            })
        if not all(index["price"] is not None and index["price"] > 0 for index in indices):
            return None
        amounts = [_number(by_symbol.get(code, {}).get("turnover")) for code in ("000001.SH", "399001.SZ")]
        turnover = None
        if all(amount is not None and amount >= 0 for amount in amounts):
            turnover = round(sum(amounts) / 1e12, 2)
        return {"indices": indices, "turnover_trillion": turnover, "source": "fuyao_index"}

    async def _limit_pool(
        self, client: httpx.AsyncClient, kind: str, day: date, now: datetime, *, for_archive: bool = False,
    ) -> list[dict[str, Any]] | None:
        params = {"date_ms": int(datetime.combine(day, time.min, SHANGHAI).timestamp() * 1000), "size": POOL_PAGE_SIZE}
        if kind == "up":
            params.update(sort_field="limit_up_time", sort_dir="asc")
        entries = []
        identifiers = set()
        page, total = 1, None
        while True:
            data = await self._get(client, f"{LIMIT_POOLS}/limit-{kind}-pool", {**params, "page": page})
            stamp = _shanghai_datetime(data.get("timestamp"))
            # Historical responses may be produced today. An intraday request must have today's upstream data.
            # Pool timestamps can denote response creation. A serial historical backfill may span
            # minutes, so use reception time to reject future data, never the start of the whole batch.
            received = datetime.now(SHANGHAI)
            if stamp is None or not day <= stamp.date() <= received.date() or stamp > received + timedelta(seconds=5):
                return None
            if day == now.date() and stamp.time() < AUCTION_END:
                return None
            if data.get("trade_date") not in (None, day.isoformat()):
                return None
            paging = data.get("pagination")
            if not isinstance(paging, dict) or paging.get("page") != page:
                return None
            count = paging.get("total")
            size = paging.get("size")
            if type(count) is not int or not 0 <= count <= 10000 or type(size) is not int or not 1 <= size <= POOL_PAGE_SIZE:
                return None
            if total is not None and count != total:
                return None
            total = count
            raw = data.get("item")
            if not isinstance(raw, list) or len(raw) != min(size, total - len(entries)):
                return None
            for row in raw:
                # A historical security may no longer resolve in today's instrument directory.
                # Keep the provider's six-digit ticker for archival price checks. Live quotes
                # still require a complete THS symbol, and unknown segments reject the pool.
                if for_archive and isinstance(row, dict) and row.get("thscode") is None:
                    code = row.get("ticker")
                    if isinstance(code, str) and re.fullmatch("[036][0-9]{5}", code):
                        row = {**row, "thscode": code + (".SH" if code.startswith("6") else ".SZ")}
                stock = _pool_stock(row) if isinstance(row, dict) else None
                if stock is None or stock[0] in identifiers:
                    return None
                identifiers.add(stock[0])
                entries.append(row)
            if len(entries) == total:
                return _pool_rows(entries, kind, for_archive=for_archive)
            page += 1

    async def closing_limit_up_pool(
        self, client: httpx.AsyncClient, day: date, now: datetime,
    ) -> list[dict[str, Any]] | None:
        if not self.enabled or day >= now.date():
            return None
        rows = self._closing_pools.get(day)
        if rows is None:
            # Historical pools are cross-checked with dated raw minute closes. The live seal-rate
            # path still requires an opening count before classifying a one-word limit.
            rows = await self._limit_pool(client, "up", day, now, for_archive=True)
            if rows is not None:
                self._closing_pools[day] = rows
        return rows

    async def _prior_winners(
        self, client: httpx.AsyncClient, symbols: list[str], previous: date, day: date, now: datetime,
    ) -> PriorWinners:
        # A batch must represent one source and one complete sample. Never splice a
        # partial primary response and a second provider into a single risk statistic.
        first = symbols[:PRIOR_SAMPLE_LIMIT]
        primary = None
        if day == now.date():
            data = await self._get(client, "/api/a-share/prices/snapshot", {"thscodes": ",".join(first)})
            stamp = _shanghai_datetime(data.get("timestamp"))
            if usable_winner_quote(stamp, day, datetime.now(SHANGHAI)):
                changes = {
                    row["thscode"]: pct for row in _items(data)
                    if row.get("thscode") in first
                    and (pct := _number(row.get("price_change_ratio_pct"))) is not None
                }
                primary = PriorWinners(previous, len(symbols), "同花顺扶摇", tuple(changes.values()), stamp)
                if primary.complete:
                    return primary
        alternative = await tencent_prior_winners(client, [s[:6] for s in symbols], previous, day)
        return primary if primary and len(primary.changes) >= len(alternative.changes) else alternative

    async def _update_industries(self, client: httpx.AsyncClient, rows: list[dict[str, Any]]) -> None:
        missing = [row["symbol"] for row in rows if row["symbol"] not in self._industries]
        for offset in range(0, len(missing), 100):
            batch = missing[offset:offset + 100]
            data = await self._get(client, "/api/a-share-index/constituents/ths-index-list-by-stock", {
                "thscode": ",".join(batch), "type": "industry",
            })
            for item in _items(data):
                symbol, industries = item.get("thscode"), item.get("index_list")
                if symbol not in batch or not isinstance(industries, list):
                    continue
                names = {
                    group["name"] for group in industries
                    if isinstance(group, dict) and group.get("type") == "industry"
                    and isinstance(group.get("name"), str) and group["name"]
                }
                self._industries[symbol] = names.pop() if len(names) == 1 else ""
        for row in rows:
            row["hybk"] = self._industries.get(row["symbol"], "")

    async def limit_pools(
        self, client: httpx.AsyncClient, now: datetime,
        archive: tuple[date, date, list[dict[str, Any]]] | None = None,
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        today = now.date()
        days = self._sessions.get(today)
        if days is None:
            days = sorted(await self.trading_days(client, today - timedelta(days=14), today))
            if days:
                self._sessions[today] = days
        eligible = [day for day in days if day < today or now.time() >= AUCTION_END]
        if not eligible:
            return None
        day = eligible[-1]
        zt, zb, dt = await asyncio.gather(
            self._limit_pool(client, "up", day, now),
            self._limit_pool(client, "break", day, now),
            self._limit_pool(client, "down", day, now),
        )
        if zt is None:
            return None
        if zb is not None and {row["symbol"] for row in zt}.intersection(row["symbol"] for row in zb):
            # A stock can change pools while the two snapshots are being fetched.
            zb = None
        if zb is None or dt is None:
            return summarize_limit_pools(day, zt, zb, dt, None, source="fuyao_pools")

        async def prior_changes() -> PriorWinners | None:
            if len(eligible) < 2:
                return None
            prior = await self.closing_limit_up_pool(client, eligible[-2], now)
            if prior:
                # _limit_pool orders by the provider's limit_up_time. A reopened
                # security does not necessarily have a confirmed first-seal time.
                symbols = [row["symbol"] for row in prior]
                return await self._prior_winners(client, symbols, eligible[-2], day, now)
            if archive and archive[:2] == (eligible[-2], day):
                return await tencent_prior_winners(client, winner_codes(archive[2]), eligible[-2], day)
            return None

        changes, _ = await asyncio.gather(prior_changes(), self._update_industries(client, zt))
        return summarize_limit_pools(day, zt, zb, dt, changes, source="fuyao_pools")

    async def auction_quotes(
        self, client: httpx.AsyncClient, codes: list[str], *, issues: dict[str, str] | None = None,
    ) -> dict[str, AuctionQuote]:
        now = datetime.now(SHANGHAI)
        if not self.enabled or not codes or now.time() < AUCTION_END:
            return {}
        # Watchlist entries are validated mainland main-board tickers. No serial
        # /meta lookup per name in the short window before continuous trading.
        symbols = {code + (".SH" if code.startswith("60") else ".SZ"): code
                   for code in codes if re.fullmatch(r"(?:00[0-3]|60[0135])[0-9]{3}", code)}
        quotes = {}
        requested = list(symbols)
        for offset in range(0, len(requested), 100):
            batch = requested[offset : offset + 100]
            data = await self._get(
                client, "/api/a-share/auction/snapshot", {"thscodes": ",".join(batch), "stage": "final"},
            )
            # timestamp is the assembly time, not a trade. Require the final
            # auction fields themselves, never substitute last_price/open_price.
            received = _shanghai_datetime(data.get("timestamp"))
            if not data:
                continue
            if issues is not None:
                state = "not_ready" if data.get("data_status") == "not_ready" else "missing"
                issues.update({symbols[symbol]: state for symbol in batch})
            if (
                received is None or received.date() != now.date() or received.time() < AUCTION_END
                or received > datetime.now(SHANGHAI) + timedelta(seconds=5)
                or not _same_session(data, now.date())
                or data.get("auction_phase") not in ("final", "closed")
                or data.get("data_status") not in ("ready", "final")
            ):
                continue
            for row in _items(data):
                symbol = row.get("thscode")
                if symbol not in batch or not _same_session(row, now.date()):
                    continue
                previous = _number(row.get("pre_close_price"))
                opening = _number(row.get("auction_price"))
                pct = _number(row.get("auction_pct"))
                volume = _number(row.get("auction_volume"))
                if (previous is None or previous <= 0 or opening is None or opening <= 0 or pct is None
                        or ("auction_volume" in row and (volume is None or volume <= 0))
                        or abs((opening / previous - 1) * 100 - pct) > 0.011):
                    continue
                float_cap = _number(row.get("float_market_cap"))
                quotes[symbols[symbol]] = AuctionQuote(
                    prev_close=Decimal(str(previous)),
                    open_price=Decimal(str(opening)),
                    pct_change=pct,
                    volume_ratio=_number(row.get("auction_volume_ratio")),
                    float_cap_yi=float_cap / 1e8 if float_cap is not None and float_cap > 0 else None,
                )
        return quotes
