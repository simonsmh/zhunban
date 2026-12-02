from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import logging
import math
from typing import Any
from zoneinfo import ZoneInfo

from cachetools import TTLCache
import httpx

from app.config import get_settings
from app.services.adapters import _enrich_kline_indicators

logger = logging.getLogger(__name__)
SHANGHAI = ZoneInfo("Asia/Shanghai")
FUYAO_URL = "https://fuyao.aicubes.cn"
MARKET_INDICES = {
    "000001.SH": ("000001", "上证指数"),
    "399001.SZ": ("399001", "深证成指"),
    "399006.SZ": ("399006", "创业板指"),
}


@dataclass(frozen=True)
class AuctionQuote:
    prev_close: Decimal
    open_price: Decimal
    pct_change: float
    volume_ratio: float | None
    float_cap_yi: float | None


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


def _items(data: dict[str, Any]) -> list[dict[str, Any]]:
    rows = data.get("item")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


class FuyaoMarketData:
    def __init__(self) -> None:
        self._symbols: TTLCache[tuple[str, bool], tuple[str, str]] = TTLCache(
            maxsize=512, ttl=24 * 60 * 60
        )

    @property
    def enabled(self) -> bool:
        return bool(get_settings().hithink_finance_api_key.get_secret_value().strip())

    async def _get(
        self, client: httpx.AsyncClient, path: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        key = get_settings().hithink_finance_api_key.get_secret_value().strip()
        if not key:
            return {}
        try:
            response = await client.get(
                f"{FUYAO_URL}{path}",
                params=params,
                headers={"X-api-key": key},
                follow_redirects=False,
                timeout=3.0,
            )
            envelope = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("Fuyao %s failed: %s", path, type(exc).__name__)
            return {}
        if isinstance(envelope, dict):
            code = envelope.get("code")
            data = envelope.get("data")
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
        if not any(index["price"] is not None for index in indices):
            return None
        return {"indices": indices, "source": "fuyao_index"}

    async def auction_quotes(
        self, client: httpx.AsyncClient, codes: list[str]
    ) -> dict[str, AuctionQuote]:
        if not self.enabled or not codes:
            return {}
        now = datetime.now(SHANGHAI)
        if now.time() < time(9, 25):
            return {}
        symbols = {}
        for code in dict.fromkeys(codes):
            resolved = await self._resolve_symbol(client, code)
            if resolved is not None:
                symbols[resolved[0]] = code
        quotes = {}
        requested = list(symbols)
        for offset in range(0, len(requested), 100):
            batch = requested[offset : offset + 100]
            data = await self._get(
                client, "/api/a-share/auction/snapshot", {"thscodes": ",".join(batch), "stage": "final"},
            )
            received = _shanghai_datetime(data.get("timestamp"))
            if (
                received is None or received.date() != now.date()
                or data.get("auction_phase") not in ("final", "closed")
                or data.get("data_status") not in ("ready", "final")
            ):
                continue
            for row in _items(data):
                symbol = row.get("thscode")
                if symbol not in batch:
                    continue
                previous = _number(row.get("pre_close_price"))
                opening = _number(row.get("auction_price"))
                pct = _number(row.get("auction_pct"))
                if previous is None or previous <= 0 or opening is None or opening <= 0 or pct is None:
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
