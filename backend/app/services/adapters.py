from __future__ import annotations

import asyncio
import logging
import math
import re
import time as pytime
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, DecimalException, InvalidOperation
from typing import Any, Optional
from zoneinfo import ZoneInfo

import httpx

from app.engine.calculator import calc_limit_up_price, to_decimal
from app.engine.position_tracking import CONTINUOUS_ENTRY_END, EXIT_START, minutes_from_open
from app.services.data_sources import Status, epoch_timestamp
from app.services.market_breadth import count as breadth_count

logger = logging.getLogger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Referer": "https://quote.eastmoney.com/",
}

SINA_HEADERS = {
    "User-Agent": DEFAULT_HEADERS["User-Agent"],
    "Referer": "https://finance.sina.com.cn",
}


def trading_date_iso(value: object) -> str:
    """Map the two provider date formats to a single comparable calendar day."""
    raw = str(value)
    if not re.fullmatch(r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
        return ""
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        return ""


def normalize_stock_code(code: str) -> str:
    digits = "".join(ch for ch in code.strip() if ch.isdigit())
    return digits.zfill(6)[:6] if digits else code.strip()


def to_tencent_symbol(code: str) -> str:
    c = normalize_stock_code(code)
    if c.startswith(("6", "5", "9")):
        return f"sh{c}"
    if c.startswith(("8", "4")):
        return f"bj{c}"
    return f"sz{c}"


def to_eastmoney_secid(code: str) -> str:
    c = normalize_stock_code(code)
    market = "1" if c.startswith(("6", "5", "9")) else "0"
    return f"{market}.{c}"


async def search_a_share_symbols(client: httpx.AsyncClient, query: str) -> list[dict[str, str]]:
    response = await client.get(
        "https://searchapi.eastmoney.com/api/suggest/get",
        params={"input": query, "type": "14", "count": 10},
        headers=DEFAULT_HEADERS,
        timeout=3,
    )
    response.raise_for_status()
    table = response.json()["QuotationCodeTable"]
    if table["Status"] != 0:
        raise ValueError("Quote search rejected the request")
    matches = {}
    for row in table.get("Data") or []:
        code, name = row.get("Code"), row.get("Name")
        if (
            row.get("Classify") == "AStock"
            and isinstance(code, str) and len(code) == 6 and code.isascii() and code.isdigit()
            and isinstance(name, str) and name
        ):
            matches[code] = {"stock_code": code, "stock_name": name}
    return list(matches.values())


def _safe_float(val: Any) -> Optional[float]:
    if val in (None, "", "-", "--"):
        return None
    try:
        value = float(val)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _safe_int(val: Any) -> int:
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return 0


def _parse_hhmmss_int(val: Any) -> Optional[time]:
    """Parse EastMoney integer time like 92500 or 143512 into datetime.time."""
    if not val:
        return None
    s = str(int(val)).zfill(6)
    try:
        return time(int(s[0:2]), int(s[2:4]), int(s[4:6]))
    except ValueError:
        return None


@dataclass
class OrderbookLevel:
    price: float
    hands: int  # 1手 = 100股
    amount_wan: float  # 万元


@dataclass
class LiveOrderbookSnapshot:
    stock_code: str
    stock_name: str
    prev_close: Decimal
    open_price: Decimal
    current_price: Decimal
    high_price: Decimal
    low_price: Decimal
    pct_change: float
    vwap: Decimal
    turnover_pct: float | None
    float_cap_yi: float | None
    vol_ratio: Optional[float]
    amount_wan: float
    bids: list[OrderbookLevel] = field(default_factory=list)  # Bid1 .. Bid5
    asks: list[OrderbookLevel] = field(default_factory=list)  # Ask1 .. Ask5
    seal_amount_wan: float = 0.0
    ask1_amount_wan: float = 0.0
    ask1_to_5_total_wan: float = 0.0
    quote_time: str = ""
    source: str = "tencent_l5"
    quote_at: datetime | None = None
    reported_open_price: Decimal | None = None
    reported_prev_close: Decimal | None = None
    reported_float_cap_yi: float | None = None


def _quote_timestamp(value: str, fmt: str) -> datetime | None:
    try:
        return datetime.strptime(value, fmt).replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    except ValueError:
        return None


@dataclass
class IntradayStockState:
    last_quote: float | None = None
    ask1_history: deque[tuple[float, float]] = field(default_factory=lambda: deque(maxlen=40))
    sealed_since: Optional[float] = None
    was_sealed: bool = False
    broken_count: int = 0
    first_touch_time: Optional[time] = None
    min_after_break: Optional[Decimal] = None


class OrderbookStateTracker:
    """
    In-memory real-time orderbook state tracker (replaces Redis per Tech Design Section 2):
    - Computes real 3-second Ask1 decay rate for Mode A (扫板模式)
    - Computes real continuous sealed duration (seconds) for Mode B (首封确认 ≥ 30s)
    - Tracks first limit-up touch time, broken count, and max pullback after break
    """

    def __init__(self) -> None:
        self._states: dict[str, IntradayStockState] = {}
        self._trade_date: date = datetime.now(ZoneInfo("Asia/Shanghai")).date()

    def _ensure_today(self) -> None:
        today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        if today != self._trade_date:
            self._states.clear()
            self._trade_date = today

    def update(
        self,
        ob: LiveOrderbookSnapshot,
        pool_meta: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        self._ensure_today()
        if ob.quote_at is None:
            return {}
        # Re-reading the very same exchange tick must not extend a seal.
        now_mono = ob.quote_at.timestamp()
        st = self._states.setdefault(ob.stock_code, IntradayStockState())
        if st.last_quote is not None and now_mono - st.last_quote > 10:
            st.sealed_since = None
            st.was_sealed = False
            st.ask1_history.clear()
        st.last_quote = now_mono
        lu_price = calc_limit_up_price(ob.prev_close)

        # 1. Track Ask1 history & 3-second decay percentage
        st.ask1_history.append((now_mono, ob.ask1_amount_wan))
        ask1_decay_3s_pct = 0.0
        ref_amt: Optional[float] = None
        for ts, amt in st.ask1_history:
            if 2.0 <= now_mono - ts <= 4.5:
                ref_amt = amt
                break
        if ref_amt is not None and ref_amt > 0 and ob.ask1_amount_wan < ref_amt:
            ask1_decay_3s_pct = round(((ref_amt - ob.ask1_amount_wan) / ref_amt) * 100.0, 1)

        # 2. Seal / break state machine
        is_sealed_now = ob.current_price >= lu_price and ob.ask1_amount_wan == 0.0 and ob.seal_amount_wan > 0.0
        touched_lu = ob.current_price >= lu_price or ob.high_price >= lu_price

        if touched_lu and st.first_touch_time is None:
            st.first_touch_time = ob.quote_at.time()

        if is_sealed_now:
            if st.sealed_since is None:
                st.sealed_since = now_mono
            st.was_sealed = True
        else:
            if st.was_sealed:
                st.broken_count += 1
                st.was_sealed = False
            st.sealed_since = None
            if st.broken_count > 0:
                if st.min_after_break is None or ob.current_price < st.min_after_break:
                    st.min_after_break = ob.current_price

        sealed_seconds = int(now_mono - st.sealed_since) if st.sealed_since is not None else 0

        # 3. Merge authoritative EastMoney ZT/ZB pool fields when available
        broken_count = st.broken_count
        first_touch = st.first_touch_time
        seal_amount_wan = ob.seal_amount_wan

        if pool_meta:
            pool_zbc = _safe_int(pool_meta.get("zbc"))
            broken_count = max(broken_count, pool_zbc)
            pool_fbt = _parse_hhmmss_int(pool_meta.get("fbt"))
            if pool_fbt is not None:
                first_touch = pool_fbt
            pool_fund = _safe_float(pool_meta.get("fund"))
            if pool_fund is not None and pool_fund > 0 and is_sealed_now and seal_amount_wan <= 0:
                seal_amount_wan = round(pool_fund / 10000.0, 1)
            # If stock is already stably sealed in ZT pool, estimate sealed seconds from lbt
            if is_sealed_now and sealed_seconds < 30:
                pool_lbt = _parse_hhmmss_int(pool_meta.get("lbt"))
                if pool_lbt is not None:
                    now_dt = ob.quote_at
                    lbt_dt = datetime.combine(now_dt.date(), pool_lbt, now_dt.tzinfo)
                    diff = int((now_dt - lbt_dt).total_seconds())
                    if diff > sealed_seconds:
                        sealed_seconds = min(diff, 14400)

        max_pullback_pct = 0.0
        if broken_count > 0 and ob.prev_close > 0:
            ref_low = st.min_after_break if st.min_after_break is not None else ob.low_price
            if ref_low < lu_price:
                max_pullback_pct = round(
                    float(((lu_price - ref_low) / ob.prev_close) * Decimal("100")), 2
                )

        return {
            "ask1_decay_3s_pct": ask1_decay_3s_pct,
            "sealed_seconds": sealed_seconds,
            "broken_count": broken_count,
            "first_touch_time": first_touch,
            "max_pullback_after_break_pct": max_pullback_pct,
            "seal_amount_wan": round(seal_amount_wan, 1),
        }


class UpstreamCircuitBreaker:
    """3-strike sliding failure breaker with 60s half-open recovery (Tech Design 4.2)."""

    def __init__(self, fail_threshold: int = 3, open_seconds: float = 60.0, *, feed: str = "orderbook") -> None:
        self.fail_threshold = fail_threshold
        self.open_seconds = open_seconds
        self.fail_count = 0
        self.open_until = 0.0
        self.feed = feed

    def allow_request(self) -> bool:
        return pytime.monotonic() >= self.open_until

    def record_success(self) -> None:
        self.fail_count = 0
        self.open_until = 0.0

    def record_failure(self) -> None:
        self.fail_count += 1
        if self.fail_count >= self.fail_threshold:
            self.open_until = pytime.monotonic() + self.open_seconds
            logger.warning(
                "EastMoney push2 feed=%s circuit breaker OPEN for %.0fs after %d consecutive failures",
                self.feed,
                self.open_seconds,
                self.fail_count,
            )


def _compute_level_amount_wan(price: float, hands: int) -> float:
    return round((price * hands * 100.0) / 10000.0, 1)


async def fetch_eastmoney_orderbook_single(
    client: httpx.AsyncClient, code: str
) -> Optional[LiveOrderbookSnapshot]:
    """Primary L5 orderbook adapter via EastMoney push2.eastmoney.com."""
    secid = to_eastmoney_secid(code)
    url = "https://push2.eastmoney.com/api/qt/stock/get"
    params = {
        "fltt": "2",
        "invt": "2",
        "secid": secid,
        "fields": (
            "f43,f44,f45,f46,f47,f48,f57,f58,f60,f71,f86,f117,f168,f170,f50,"
            "f19,f20,f17,f18,f15,f16,f13,f14,f11,f12,"
            "f39,f40,f37,f38,f35,f36,f33,f34,f31,f32"
        ),
    }
    try:
        resp = await client.get(url, params=params, headers=DEFAULT_HEADERS, timeout=2.0)
        if resp.status_code != 200:
            return None
        d = resp.json().get("data")
        if not isinstance(d, dict) or _safe_float(d.get("f43")) is None:
            return None

        cur = to_decimal(d["f43"])
        source_open = _safe_float(d.get("f46"))
        source_prev = _safe_float(d.get("f60"))
        avg = _safe_float(d.get("f71"))
        if cur <= 0 or not source_prev or source_prev <= 0 or not source_open or source_open <= 0 or not avg or avg <= 0:
            return None
        prev = to_decimal(source_prev)
        open_p = to_decimal(source_open)
        source_float_cap = _safe_float(d.get("f117"))
        float_cap_yi = round(source_float_cap / 1e8, 2) if source_float_cap is not None else None
        quote_at = None
        epoch = _safe_int(d.get("f86"))
        if 1_000_000_000 <= epoch < 5_000_000_000:
            quote_at = datetime.fromtimestamp(epoch, ZoneInfo("Asia/Shanghai"))
        high_p = to_decimal(d.get("f44") or d["f43"])
        low_p = to_decimal(d.get("f45") or d["f43"])
        vwap = to_decimal(avg)
        lu_price = calc_limit_up_price(prev)

        bid_pairs = [("f19", "f20"), ("f17", "f18"), ("f15", "f16"), ("f13", "f14"), ("f11", "f12")]
        ask_pairs = [("f39", "f40"), ("f37", "f38"), ("f35", "f36"), ("f33", "f34"), ("f31", "f32")]

        bids: list[OrderbookLevel] = []
        for pf, vf in bid_pairs:
            p = _safe_float(d.get(pf)) or 0.0
            h = _safe_int(d.get(vf))
            bids.append(OrderbookLevel(price=p, hands=h, amount_wan=_compute_level_amount_wan(p, h)))

        asks: list[OrderbookLevel] = []
        for pf, vf in ask_pairs:
            p = _safe_float(d.get(pf)) or 0.0
            h = _safe_int(d.get(vf))
            asks.append(OrderbookLevel(price=p, hands=h, amount_wan=_compute_level_amount_wan(p, h)))

        ask1_wan = asks[0].amount_wan if asks else 0.0
        ask1_5_wan = round(sum(lv.amount_wan for lv in asks), 1)
        seal_wan = bids[0].amount_wan if (cur >= lu_price and bids) else 0.0

        return LiveOrderbookSnapshot(
            stock_code=normalize_stock_code(str(d.get("f57", code))),
            stock_name=str(d.get("f58", code)),
            prev_close=prev,
            open_price=open_p,
            current_price=cur,
            high_price=high_p,
            low_price=low_p,
            pct_change=round(float(cur / prev - 1) * 100, 2),
            vwap=vwap,
            turnover_pct=_safe_float(d.get("f168")),
            float_cap_yi=float_cap_yi,
            vol_ratio=_safe_float(d.get("f50")),
            amount_wan=round((_safe_float(d.get("f48")) or 0.0) / 10000.0, 1),
            bids=bids,
            asks=asks,
            seal_amount_wan=seal_wan,
            ask1_amount_wan=ask1_wan,
            ask1_to_5_total_wan=ask1_5_wan,
            quote_time=quote_at.strftime("%H:%M:%S") if quote_at else "",
            source="eastmoney_l5",
            quote_at=quote_at,
            reported_open_price=to_decimal(source_open) if source_open and source_prev and source_prev > 0 else None,
            reported_prev_close=to_decimal(source_prev) if source_prev is not None else None,
            reported_float_cap_yi=float_cap_yi,
        )
    except Exception as exc:
        logger.debug("EastMoney L5 fetch failed: %s", type(exc).__name__)
        return None


async def fetch_tencent_orderbooks_batch(
    client: httpx.AsyncClient, codes: list[str]
) -> dict[str, LiveOrderbookSnapshot]:
    """
    Fast batch 5-level orderbook adapter via Tencent qt.gtimg.cn.
    Returns full Bid1-Bid5, Ask1-Ask5, VWAP (parts[51]), turnover (parts[38]), float cap (parts[44]).
    """
    if not codes:
        return {}
    symbols = ",".join(to_tencent_symbol(c) for c in codes)
    url = f"https://qt.gtimg.cn/q={symbols}"
    try:
        resp = await client.get(url, headers={"User-Agent": DEFAULT_HEADERS["User-Agent"]}, timeout=2.5)
        if resp.status_code != 200:
            return {}
        text = resp.content.decode("gbk", errors="replace")
        results: dict[str, LiveOrderbookSnapshot] = {}

        for line in text.splitlines():
            if '="' not in line:
                continue
            body = line.split('="', 1)[1].rstrip('"; ')
            parts = body.split("~")
            if len(parts) < 46:
                continue
            cur_f = _safe_float(parts[3])
            prev_f = _safe_float(parts[4])
            if not cur_f or cur_f <= 0 or prev_f is None or prev_f <= 0:
                continue

            code_norm = normalize_stock_code(parts[2])
            cur = to_decimal(f"{cur_f:.2f}")
            prev = to_decimal(f"{prev_f:.2f}")
            source_open = _safe_float(parts[5])
            source_float_cap = _safe_float(parts[44])
            if not source_open or source_open <= 0:
                continue
            open_f = source_open
            high_f = _safe_float(parts[33]) or cur_f
            low_f = _safe_float(parts[34]) or cur_f
            lu_price = calc_limit_up_price(prev)

            bids: list[OrderbookLevel] = []
            for idx in (9, 11, 13, 15, 17):
                p = _safe_float(parts[idx]) or 0.0
                h = _safe_int(parts[idx + 1])
                bids.append(OrderbookLevel(price=p, hands=h, amount_wan=_compute_level_amount_wan(p, h)))

            asks: list[OrderbookLevel] = []
            for idx in (19, 21, 23, 25, 27):
                p = _safe_float(parts[idx]) or 0.0
                h = _safe_int(parts[idx + 1])
                asks.append(OrderbookLevel(price=p, hands=h, amount_wan=_compute_level_amount_wan(p, h)))

            ask1_wan = asks[0].amount_wan if asks else 0.0
            ask1_5_wan = round(sum(lv.amount_wan for lv in asks), 1)
            seal_wan = bids[0].amount_wan if (cur >= lu_price and bids) else 0.0

            vwap_f = _safe_float(parts[51]) if len(parts) > 51 else None
            if not vwap_f or vwap_f <= 0:
                vol_hands = _safe_float(parts[6]) or 0.0
                amt_wan = _safe_float(parts[37]) or 0.0
                if vol_hands <= 0 or amt_wan <= 0:
                    continue
                vwap_f = (amt_wan * 10000.0) / (vol_hands * 100.0)

            qtime_raw = parts[30] if len(parts) > 30 else ""
            qtime = (
                f"{qtime_raw[8:10]}:{qtime_raw[10:12]}:{qtime_raw[12:14]}"
                if len(qtime_raw) >= 14
                else ""
            )

            results[code_norm] = LiveOrderbookSnapshot(
                stock_code=code_norm,
                stock_name=parts[1].strip(),
                prev_close=prev,
                open_price=to_decimal(f"{open_f:.2f}"),
                current_price=cur,
                high_price=to_decimal(f"{high_f:.2f}"),
                low_price=to_decimal(f"{low_f:.2f}"),
                pct_change=round((cur_f / prev_f - 1) * 100, 2),
                vwap=to_decimal(f"{vwap_f:.2f}"),
                turnover_pct=_safe_float(parts[38]),
                float_cap_yi=source_float_cap,
                vol_ratio=_safe_float(parts[49]) if len(parts) > 49 else None,
                amount_wan=round(_safe_float(parts[37]) or 0.0, 1),
                bids=bids,
                asks=asks,
                seal_amount_wan=seal_wan,
                ask1_amount_wan=ask1_wan,
                ask1_to_5_total_wan=ask1_5_wan,
                quote_time=qtime,
                source="tencent_l5",
                quote_at=_quote_timestamp(qtime_raw, "%Y%m%d%H%M%S"),
                reported_open_price=to_decimal(source_open) if source_open else None,
                reported_prev_close=prev,
                reported_float_cap_yi=source_float_cap,
            )
        return results
    except Exception as exc:
        logger.debug("Tencent batch L5 fetch failed: %s", type(exc).__name__)
        return {}


async def fetch_sina_orderbooks_batch(
    client: httpx.AsyncClient, codes: list[str]
) -> dict[str, LiveOrderbookSnapshot]:
    """Secondary fallback 5-level orderbook adapter via Sina Finance hq.sinajs.cn."""
    if not codes:
        return {}
    symbols = ",".join(to_tencent_symbol(c) for c in codes)
    url = f"https://hq.sinajs.cn/list={symbols}"
    try:
        resp = await client.get(url, headers=SINA_HEADERS, timeout=2.5)
        if resp.status_code != 200:
            return {}
        text = resp.content.decode("gbk", errors="replace")
        results: dict[str, LiveOrderbookSnapshot] = {}

        for line in text.splitlines():
            if '="' not in line:
                continue
            prefix, rest = line.split('="', 1)
            code_norm = normalize_stock_code(prefix[-6:])
            parts = rest.rstrip('"; ').split(",")
            if len(parts) < 32:
                continue
            cur_f = _safe_float(parts[3])
            prev_f = _safe_float(parts[2])
            if not cur_f or cur_f <= 0 or prev_f is None or prev_f <= 0:
                continue

            cur = to_decimal(f"{cur_f:.2f}")
            prev = to_decimal(f"{prev_f:.2f}")
            source_open = _safe_float(parts[1])
            if not source_open or source_open <= 0:
                continue
            open_f = source_open
            high_f = _safe_float(parts[4]) or cur_f
            low_f = _safe_float(parts[5]) or cur_f
            vol_shares = _safe_float(parts[8]) or 0.0
            amt_yuan = _safe_float(parts[9]) or 0.0
            if vol_shares <= 0 or amt_yuan <= 0:
                continue
            vwap_f = amt_yuan / vol_shares
            lu_price = calc_limit_up_price(prev)

            bids: list[OrderbookLevel] = []
            for idx in (10, 12, 14, 16, 18):
                shares = _safe_int(parts[idx])
                hands = shares // 100
                p = _safe_float(parts[idx + 1]) or 0.0
                bids.append(OrderbookLevel(price=p, hands=hands, amount_wan=_compute_level_amount_wan(p, hands)))

            asks: list[OrderbookLevel] = []
            for idx in (20, 22, 24, 26, 28):
                shares = _safe_int(parts[idx])
                hands = shares // 100
                p = _safe_float(parts[idx + 1]) or 0.0
                asks.append(OrderbookLevel(price=p, hands=hands, amount_wan=_compute_level_amount_wan(p, hands)))

            ask1_wan = asks[0].amount_wan if asks else 0.0
            ask1_5_wan = round(sum(lv.amount_wan for lv in asks), 1)
            seal_wan = bids[0].amount_wan if (cur >= lu_price and bids) else 0.0
            pct = round(((cur_f - prev_f) / prev_f) * 100.0, 2)

            results[code_norm] = LiveOrderbookSnapshot(
                stock_code=code_norm,
                stock_name=parts[0].strip(),
                prev_close=prev,
                open_price=to_decimal(f"{open_f:.2f}"),
                current_price=cur,
                high_price=to_decimal(f"{high_f:.2f}"),
                low_price=to_decimal(f"{low_f:.2f}"),
                pct_change=pct,
                vwap=to_decimal(f"{vwap_f:.2f}"),
                turnover_pct=None,
                float_cap_yi=None,
                vol_ratio=None,
                amount_wan=round(amt_yuan / 10000.0, 1),
                bids=bids,
                asks=asks,
                seal_amount_wan=seal_wan,
                ask1_amount_wan=ask1_wan,
                ask1_to_5_total_wan=ask1_5_wan,
                quote_time=parts[31] if len(parts) > 31 else "",
                source="sina_l5",
                quote_at=_quote_timestamp(f"{parts[30]} {parts[31]}", "%Y-%m-%d %H:%M:%S"),
                reported_open_price=to_decimal(source_open) if source_open else None,
                reported_prev_close=prev,
            )
        return results
    except Exception as exc:
        logger.debug("Sina batch L5 fetch failed: %s", type(exc).__name__)
        return {}


def _eastmoney_breadth(rows: list[dict]) -> tuple[dict | None, Status]:
    relevant = [row for row in rows if row.get("f12") in ("000001", "399001")]
    if len(relevant) != 2 or {r["f12"] for r in relevant} != {"000001", "399001"}:
        return None, Status.INVALID
    stamps = [epoch_timestamp(row.get("f124")) for row in relevant]
    if any(stamp is None for stamp in stamps):
        return None, Status.UNVERIFIED
    if max(stamps) - min(stamps) > timedelta(seconds=30) or stamps[0].date() != stamps[1].date():
        return None, Status.INVALID
    up, down, flat = [[breadth_count(row.get(key)) for row in relevant] for key in ("f104", "f105", "f106")]
    if None in up or None in down or any(not (u + d + (f or 0)) for u, d, f in zip(up, down, flat)):
        return None, Status.INVALID
    return {"up_count": sum(up), "down_count": sum(down), "flat_count": sum(flat) if None not in flat else None,
            "observed_at": min(stamps).isoformat(timespec="seconds"),
            "newest_at": max(stamps).isoformat(timespec="seconds")}, Status.FRESH


async def _eastmoney_index_frame(
    client: httpx.AsyncClient,
) -> tuple[dict | None, Status]:
    """Primary EastMoney index + SH/SZ turnover + up/down/flat breadth adapter."""
    url = "https://push2.eastmoney.com/api/qt/ulist.np/get"
    params = {
        "fltt": "2",
        "invt": "2",
        "fields": "f2,f3,f4,f6,f12,f14,f104,f105,f106,f124",
        "secids": "1.000001,0.399001,0.399006",
    }
    try:
        resp = await client.get(url, params=params, headers=DEFAULT_HEADERS, timeout=2.0)
        if resp.status_code == 429:
            return None, Status.THROTTLED
        if resp.status_code != 200:
            return None, Status.UPSTREAM_HTTP
        diff = resp.json().get("data", {}).get("diff", [])
        if not isinstance(diff, list) or not diff or not all(isinstance(v, dict) for v in diff):
            return None, Status.INVALID

        indices = []
        sh_amt = 0.0
        sz_amt = 0.0

        for item in diff:
            code = str(item.get("f12", ""))
            indices.append(
                {
                    "code": code,
                    "name": str(item.get("f14", "")),
                    "price": _safe_float(item.get("f2")),
                    "pct_change": _safe_float(item.get("f3")),
                    "change": _safe_float(item.get("f4")),
                }
            )
            amt = _safe_float(item.get("f6")) or 0.0
            if code == "000001":
                sh_amt = amt
            elif code == "399001":
                sz_amt = amt

        turnover = round((sh_amt + sz_amt) / 1e12, 2) if (sh_amt + sz_amt) > 0 else None
        breadth, breadth_status = _eastmoney_breadth(diff)
        return {
            "indices": indices,
            "turnover_trillion": turnover,
            "breadth_sample": breadth,
            "breadth_status": breadth_status.value,
            "source": "eastmoney_live",
        }, Status.FRESH
    except httpx.TimeoutException:
        return None, Status.TIMEOUT
    except httpx.HTTPError as exc:
        logger.debug("EastMoney indices fetch failed: %s", type(exc).__name__)
        return None, Status.UNAVAILABLE
    except (TypeError, ValueError, AttributeError):
        return None, Status.INVALID


async def fetch_eastmoney_indices_and_breadth(client: httpx.AsyncClient) -> dict | None:
    return (await _eastmoney_index_frame(client))[0]


async def fetch_eastmoney_breadth(client: httpx.AsyncClient) -> tuple[object, Status]:
    frame, status = await _eastmoney_index_frame(client)
    if frame is None:
        return None, status
    return frame["breadth_sample"], Status(frame["breadth_status"])


async def fetch_tencent_indices_and_turnover(
    client: httpx.AsyncClient,
) -> Optional[dict[str, Any]]:
    """Fallback indices + exact SH/SZ total turnover via Tencent qt.gtimg.cn."""
    url = "https://qt.gtimg.cn/q=sh000001,sz399001,sz399006"
    try:
        resp = await client.get(url, headers={"User-Agent": DEFAULT_HEADERS["User-Agent"]}, timeout=2.5)
        if resp.status_code != 200:
            return None
        text = resp.content.decode("gbk", errors="replace")
        indices = []
        sh_amt = 0.0
        sz_amt = 0.0
        for ln in text.splitlines():
            if '="' not in ln:
                continue
            parts = ln.split('="', 1)[1].rstrip('"; ').split("~")
            if len(parts) <= 37:
                continue
            code = parts[2]
            indices.append(
                {
                    "code": code,
                    "name": parts[1],
                    "price": _safe_float(parts[3]),
                    "change": _safe_float(parts[31]),
                    "pct_change": _safe_float(parts[32]),
                }
            )
            # parts[35] format: "price/vol/amount_yuan"
            amt_yuan = 0.0
            if "/" in parts[35]:
                seg = parts[35].split("/")
                if len(seg) >= 3:
                    amt_yuan = _safe_float(seg[2]) or 0.0
            if amt_yuan <= 0:
                amt_yuan = (_safe_float(parts[37]) or 0.0) * 10000.0
            if code == "000001":
                sh_amt = amt_yuan
            elif code == "399001":
                sz_amt = amt_yuan

        if not indices:
            return None
        turnover = round((sh_amt + sz_amt) / 1e12, 2) if (sh_amt + sz_amt) > 0 else None
        return {
            "indices": indices,
            "turnover_trillion": turnover,
            "source": "tencent_fallback",
        }
    except Exception as exc:
        logger.debug("Tencent indices fetch failed: %s", exc)
        return None


async def fetch_market_breadth_xuangubao(client: httpx.AsyncClient) -> tuple[object, Status]:
    """A historical/undated indicator line cannot substitute for current data."""
    url = "https://flash-api.xuangubao.cn/api/market_indicator/line"
    params = {"fields": "rise_count,fall_count,limit_up_count,limit_down_count,limit_up_broken_count"}
    try:
        resp = await client.get(url, params=params, headers={"User-Agent": DEFAULT_HEADERS["User-Agent"]}, timeout=3.0)
        if resp.status_code == 429:
            return None, Status.THROTTLED
        if resp.status_code != 200:
            return None, Status.UPSTREAM_HTTP
        arr = resp.json().get("data")
        if not isinstance(arr, list) or not arr or not isinstance(arr[-1], dict):
            return None, Status.INVALID
        latest = arr[-1]
        stamp = epoch_timestamp(latest.get("timestamp"))
        if stamp is None:
            return None, Status.UNVERIFIED
        if latest.get("trade_date") is not None and trading_date_iso(latest["trade_date"]) != stamp.date().isoformat():
            return None, Status.WRONG_SESSION
        return {
            "up_count": latest.get("rise_count"), "down_count": latest.get("fall_count"),
            "observed_at": stamp.isoformat(timespec="seconds"),
        }, Status.FRESH
    except httpx.TimeoutException:
        return None, Status.TIMEOUT
    except httpx.HTTPError as exc:
        logger.debug("Xuangubao breadth fetch failed: %s", type(exc).__name__)
        return None, Status.UNAVAILABLE
    except (TypeError, ValueError, AttributeError):
        return None, Status.INVALID


async def fetch_eastmoney_topic_pool(
    client: httpx.AsyncClient, endpoint: str, trade_date_str: str, page_size: int = 150, page: int = 0,
    *, sort_by: str | None = None,
) -> Optional[dict[str, Any]]:
    """Fetch EastMoney push2ex pool (getTopicZTPool / getTopicZBPool / getTopicDTPool)."""
    url = f"https://push2ex.eastmoney.com/{endpoint}"
    sort_by = sort_by or ("fund:asc" if endpoint == "getTopicDTPool" else "fbt:asc")
    params = {
        "ut": "7eea3edcaed734bea9cbfc24409ed989",
        "dpt": "wz.ztzt",
        "Pageindex": str(page),
        "pagesize": str(page_size),
        "sort": sort_by,
        "date": trade_date_str,
    }
    try:
        resp = await client.get(url, params=params, headers=DEFAULT_HEADERS, timeout=3.5)
        if resp.status_code != 200:
            return None
        data = resp.json().get("data")
        if not isinstance(data, dict):
            return None
        return data
    except Exception as exc:
        logger.debug("EastMoney %s (%s) fetch failed: %s", endpoint, trade_date_str, exc)
        return None


async def _dated_eastmoney_pool(
    client: httpx.AsyncClient, endpoint: str, day: date, page_size: int, *, latest: bool = False,
) -> list[dict[str, Any]] | None:
    day_str = day.strftime("%Y%m%d")
    rows: list[dict[str, Any]] = []
    total = None
    page = 0
    while True:
        # First-seal times tie. Ordering by the unique code also lets us reject repeated
        # or overlapping pages, even when the raw row count matches the advertised total.
        data = await fetch_eastmoney_topic_pool(client, endpoint, day_str, page_size, page, sort_by="c:asc")
        if data is None:
            return None
        # qdate is the provider's latest session, including on historical queries.
        if latest and data.get("qdate") and str(data["qdate"]) not in (day_str, day.isoformat()):
            return None
        for key in ("date", "trade_date"):
            if key in data and str(data[key]) not in (day_str, day.isoformat()):
                return None
        count, items = data.get("tc"), data.get("pool")
        if type(count) is not int or not 0 <= count <= 10000 or (total is not None and count != total):
            return None
        total = count
        if not isinstance(items, list) or len(items) != min(page_size, total - len(rows)):
            return None
        for item in items:
            code = item.get("c") if isinstance(item, dict) else None
            if (not isinstance(code, str) or not code.isascii() or not code.isdigit() or len(code) != 6
                    or (rows and code <= rows[-1]["c"])):
                return None
            rows.append(item)
        if len(rows) == total:
            return rows
        page += 1


async def fetch_eastmoney_closing_limit_ups(
    client: httpx.AsyncClient, day: date, *, broken: bool = False,
) -> list[dict[str, Any]] | None:
    endpoint = "getTopicZBPool" if broken else "getTopicZTPool"
    # Retry from page zero with different page sizes. Never mix inconsistent snapshots.
    try:
        async with asyncio.timeout(8):
            for page_size in (100, 250, 500):
                rows = await _dated_eastmoney_pool(client, endpoint, day, page_size)
                if rows is not None:
                    return rows
    except TimeoutError:
        pass
    logger.info("No complete %s for %s", endpoint, day)
    return None


async def _snapshot_rows(
    client: httpx.AsyncClient, endpoint: str, day: date, size: int, *, latest: bool,
) -> list[dict[str, Any]] | None:
    """Never publish just the first page as the whole market, or accept a different session."""
    day_key = day.strftime("%Y%m%d")
    data = await fetch_eastmoney_topic_pool(client, endpoint, day_key, page_size=size)
    if data is None:
        return None
    if any(key in data and str(data[key]) not in (day_key, day.isoformat()) for key in ("date", "trade_date")):
        return None
    # qdate refers to the feed's most recent session even on historical requests.
    if latest and data.get("qdate") and str(data["qdate"]) not in (day_key, day.isoformat()):
        return None
    rows, total = data.get("pool"), data.get("tc")
    if type(total) is not int or not 0 <= total <= 10000 or not isinstance(rows, list):
        return None
    if total > size:
        # Restart with deterministic ordering and check each page and the reported total.
        try:
            async with asyncio.timeout(5):
                return await _dated_eastmoney_pool(client, endpoint, day, 500, latest=latest)
        except TimeoutError:
            return None
    if len(rows) != total or any(not isinstance(r, dict) or not isinstance(r.get("c"), str)
                                 or not re.fullmatch("[0-9]{6}", r["c"]) for r in rows):
        return None
    if len({r["c"] for r in rows}) != total:
        return None
    return rows


PRIOR_SAMPLE_LIMIT = 60


@dataclass(frozen=True, slots=True)
class PriorWinners:
    day: date
    total: int
    source: str
    changes: tuple[float, ...]
    oldest: datetime | None

    @property
    def required(self) -> int:
        return min(PRIOR_SAMPLE_LIMIT, self.total)

    @property
    def complete(self) -> bool:
        return self.required > 0 and self.required == len(self.changes) and self.oldest is not None

    def coverage(self) -> dict[str, Any]:
        return {
            "day": self.day.isoformat(), "source": self.source, "total": self.total,
            "received": len(self.changes), "required": self.required,
            "oldest": self.oldest.isoformat() if self.oldest else None,
        }


def usable_winner_quote(stamp: datetime | None, day: date, received: datetime) -> bool:
    if not stamp or stamp.date() != day or stamp > received or stamp.time() < time(9, 25):
        return False
    if received.date() != day or received.time() >= time(15):
        return stamp.time() >= time(15)
    return received - stamp <= timedelta(seconds=90)


async def tencent_prior_winners(
    client: httpx.AsyncClient, codes: list[str], previous: date, active: date,
) -> PriorWinners:
    requested = codes[:PRIOR_SAMPLE_LIMIT]
    quotes = await fetch_tencent_orderbooks_batch(client, requested)
    received = datetime.now(ZoneInfo("Asia/Shanghai"))
    selected = [
        q for code, q in quotes.items()
        if code in requested and usable_winner_quote(q.quote_at, active, received)
    ]
    return PriorWinners(previous, len(codes), "腾讯", tuple(q.pct_change for q in selected),
                        min((q.quote_at for q in selected if q.quote_at), default=None))


def winner_codes(rows: list[dict[str, Any]]) -> list[str]:
    leaders = sorted(rows, key=lambda row: (_safe_int(row.get("fbt")), row["c"])) if all(
        row.get("fbt") is not None for row in rows
    ) else rows
    return [normalize_stock_code(r["c"]) for r in leaders if "ST" not in str(r.get("n", "")).upper()]


async def fetch_live_pools_bundle(
    client: httpx.AsyncClient, sessions: tuple[date, ...] = (),
    archived_previous: list[dict[str, Any]] | None = None,
) -> Optional[dict[str, Any]]:
    """Use the exchange calendar when available. An earlier successful HTTP call is not a new close."""
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    current = now.date() - timedelta(days=int(now.time() < time(9, 25)))
    if sessions:
        candidates = sessions[-1:]
    else:
        candidates = tuple(current - timedelta(days=i) for i in range(6)
                           if (current - timedelta(days=i)).weekday() < 5)
    for active in candidates:
        zt = await _snapshot_rows(client, "getTopicZTPool", active, 250, latest=True)
        if not zt:
            continue
        previous = sessions[-2] if len(sessions) >= 2 else active - timedelta(days=1)
        while previous.weekday() >= 5:
            previous -= timedelta(days=1)

        async def prior_list() -> list[dict[str, Any]] | None:
            if archived_previous and len(sessions) >= 2 and (previous, active) == sessions[-2:]:
                return archived_previous
            return await _snapshot_rows(client, "getTopicZTPool", previous, 100, latest=False)

        zb, dt, prior = await asyncio.gather(
            _snapshot_rows(client, "getTopicZBPool", active, 200, latest=True),
            _snapshot_rows(client, "getTopicDTPool", active, 150, latest=True),
            prior_list(),
        )
        if zb and {r["c"] for r in zb}.intersection(r["c"] for r in zt):
            zb = None  # Pools may change between requests.
        codes = winner_codes(prior or [])
        winners = await tencent_prior_winners(client, codes, previous, active) if codes else None
        return summarize_limit_pools(active, zt, zb, dt, winners, source="eastmoney_pools")
    return None


def summarize_limit_pools(
    active_date: date,
    zt_rows: list[dict[str, Any]],
    zb_rows: list[dict[str, Any]] | None,
    dt_rows: list[dict[str, Any]] | None,
    winners: PriorWinners | None,
    *,
    source: str,
) -> dict[str, Any]:
    zt_pool = [row for row in zt_rows if "ST" not in str(row.get("n", "")).upper()]
    zb_pool = [row for row in zb_rows or [] if "ST" not in str(row.get("n", "")).upper()]
    dt_pool = [row for row in dt_rows or [] if "ST" not in str(row.get("n", "")).upper()]

    # Non-one-word ZT for seal_rate / broken_rate (PRD 3.1 & 10.1)
    non_one_word_zt = [
        x
        for x in zt_pool
        if not (_safe_int(x.get("fbt")) == 92500 and _safe_int(x.get("lbt")) == 92500 and _safe_int(x.get("zbc")) == 0)
    ]
    lu_count_total = len(zt_pool)
    lu_for_rate = len(non_one_word_zt)
    zb_count = len(zb_pool)
    dt_count = len(dt_pool) if dt_rows is not None else None

    seal_rate: Optional[float] = None
    broken_rate: Optional[float] = None
    if zb_rows is not None and (lu_for_rate + zb_count) > 0:
        seal_rate = round((lu_for_rate / (lu_for_rate + zb_count)) * 100.0, 1)
        broken_rate = round(100.0 - seal_rate, 1)

    # Ladder (连板天梯) & Sector ranking (最强主线)
    streak_map: dict[int, list[dict[str, str]]] = {}
    sector_map: dict[str, list[float | None]] = {}
    pool_by_code: dict[str, dict[str, Any]] = {}

    max_streak = 0
    streak_2plus = 0
    for item in zt_pool:
        code = normalize_stock_code(str(item.get("c", "")))
        name = str(item.get("n", ""))
        lbc = max(1, _safe_int(item.get("lbc")))
        hybk = str(item.get("hybk") or ("综合" if source == "eastmoney_pools" else ""))
        zdp = _safe_float(item.get("zdp"))

        pool_by_code[code] = item
        if lbc > max_streak:
            max_streak = lbc
        if lbc >= 2:
            streak_2plus += 1
            streak_map.setdefault(lbc, []).append({"code": code, "name": name, "sector": hybk})
        if hybk:
            sector_map.setdefault(hybk, []).append(zdp)

    for item in zb_pool:
        code = normalize_stock_code(str(item.get("c", "")))
        if code not in pool_by_code:
            pool_by_code[code] = item

    ladder = [
        {"streak": s, "stocks": stocks}
        for s, stocks in sorted(streak_map.items(), key=lambda kv: kv[0], reverse=True)
    ]

    sectors_sorted = sorted(
        [
            {
                "name": name,
                "limit_up_count": len(pcts),
                "avg_pct": (round(sum(x for x in pcts if x is not None) / len(pcts), 2)
                            if all(x is not None for x in pcts) else None),
            }
            for name, pcts in sector_map.items()
        ],
        key=lambda x: (x["limit_up_count"], x["avg_pct"] if x["avg_pct"] is not None else -math.inf),
        reverse=True,
    )
    top_sector = sectors_sorted[0]["name"] if sectors_sorted else None
    top_sector_count = sectors_sorted[0]["limit_up_count"] if sectors_sorted else None

    # Intraday big loss from ZB pool (touched limit-up then dropped <= -3%)
    intraday_big_loss = sum(1 for x in zb_pool if (_safe_float(x.get("zdp")) or 0.0) <= -3.0)

    # A partial reply can change the P0 denominator. Report its coverage only.
    yesterday_changes = winners.changes if winners and winners.complete else ()
    yesterday_lu_avg_pct = None
    yesterday_lu_big_loss_ratio = None
    yesterday_big_loss_count = 0
    if yesterday_changes:
        yesterday_lu_avg_pct = round(sum(yesterday_changes) / len(yesterday_changes), 2)
        yesterday_big_loss_count = sum(pct <= -5.0 for pct in yesterday_changes)
        yesterday_lu_big_loss_ratio = round(yesterday_big_loss_count / len(yesterday_changes) * 100, 1)

    return {
        "trade_date": active_date.isoformat(),
        "source": source,
        "limit_up_count": lu_count_total,
        "broken_board_count": zb_count if zb_rows is not None else None,
        "limit_down_count": dt_count,
        "seal_rate": seal_rate,
        "broken_rate": broken_rate,
        "max_streak": max_streak if lu_count_total > 0 else 0,
        "streak_2plus_count": streak_2plus,
        "top_sector": top_sector,
        "top_sector_count": top_sector_count,
        "ladder": ladder,
        "sectors": sectors_sorted[:6],
        "big_loss_count": (intraday_big_loss + yesterday_big_loss_count if yesterday_changes and zb_rows is not None
                           and all(_safe_float(r.get("zdp")) is not None for r in zb_pool) else None),
        "yesterday_lu_sample": winners.coverage() if winners else None,
        "yesterday_lu_avg_pct": yesterday_lu_avg_pct,
        "yesterday_lu_big_loss_ratio": yesterday_lu_big_loss_ratio,
        "pool_by_code": pool_by_code,
    }


def _enrich_kline_indicators(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    closes: list[float] = []
    for i, b in enumerate(bars):
        c = float(b["close"])
        closes.append(c)
        prev_c = closes[i - 1] if i > 0 else float(b["open"])
        b["pct_change"] = round(((c - prev_c) / prev_c) * 100.0, 2) if prev_c > 0 else 0.0
        b["ma5"] = round(sum(closes[max(0, i - 4) : i + 1]) / min(5, i + 1), 2) if i >= 4 else None
        b["ma10"] = round(sum(closes[max(0, i - 9) : i + 1]) / min(10, i + 1), 2) if i >= 9 else None
        b["ma20"] = round(sum(closes[max(0, i - 19) : i + 1]) / min(20, i + 1), 2) if i >= 19 else None
    return bars


async def fetch_daily_kline_bars(
    client: httpx.AsyncClient, code: str, count: int = 80, is_index: bool = False
) -> Optional[dict[str, Any]]:
    """
    Fetch daily K-line OHLCV bars from EastMoney push2his (primary) -> Tencent fqkline (fallback).
    Computes MA5/MA10/MA20 and pct_change server-side.
    """
    c_norm = normalize_stock_code(code)
    if is_index:
        secid_map = {"000001": "1.000001", "399001": "0.399001", "399006": "0.399006"}
        sym_map = {"000001": "sh000001", "399001": "sz399001", "399006": "sz399006"}
        secid = secid_map.get(c_norm, f"1.{c_norm}")
        qq_sym = sym_map.get(c_norm, f"sh{c_norm}")
    else:
        secid = to_eastmoney_secid(c_norm)
        qq_sym = to_tencent_symbol(c_norm)

    # 1. EastMoney push2his kline
    em_url = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    try:
        resp = await client.get(
            em_url,
            params={
                "secid": secid,
                "fields1": "f1,f2,f3,f4,f5,f6",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f61",
                "klt": "101",
                "fqt": "1",
                "lmt": str(count),
            },
            headers=DEFAULT_HEADERS,
            timeout=2.5,
        )
        if resp.status_code == 200:
            data = resp.json().get("data")
            if isinstance(data, dict) and data.get("klines"):
                bars: list[dict[str, Any]] = []
                for row in data["klines"]:
                    segs = str(row).split(",")
                    if len(segs) >= 6:
                        bars.append(
                            {
                                "date": segs[0],
                                "open": float(segs[1]),
                                "close": float(segs[2]),
                                "high": float(segs[3]),
                                "low": float(segs[4]),
                                "volume": float(segs[5]),
                            }
                        )
                if bars:
                    return {
                        "name": str(data.get("name") or c_norm),
                        "bars": _enrich_kline_indicators(bars),
                        "source": "eastmoney_kline",
                    }
    except Exception as exc:
        logger.debug("EastMoney daily kline failed for %s: %s", c_norm, exc)

    # 2. Tencent fqkline fallback
    qq_url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={qq_sym},day,,,{count},qfq"
    try:
        resp = await client.get(qq_url, headers={"User-Agent": DEFAULT_HEADERS["User-Agent"]}, timeout=3.0)
        if resp.status_code == 200:
            node = (resp.json().get("data") or {}).get(qq_sym) or {}
            raw_rows = node.get("qfqday") or node.get("day") or []
            qt_info = node.get("qt", {}).get(qq_sym) or []
            name = qt_info[1] if len(qt_info) > 1 else c_norm
            bars = []
            for row in raw_rows:
                if len(row) >= 6:
                    bars.append(
                        {
                            "date": str(row[0]),
                            "open": float(row[1]),
                            "close": float(row[2]),
                            "high": float(row[3]),
                            "low": float(row[4]),
                            "volume": float(row[5]),
                        }
                    )
            if bars:
                return {
                    "name": str(name),
                    "bars": _enrich_kline_indicators(bars),
                    "source": "tencent_kline",
                }
    except Exception as exc:
        logger.debug("Tencent daily kline failed for %s: %s", c_norm, exc)

    return None


async def fetch_intraday_minute_bars(
    client: httpx.AsyncClient, code: str, is_index: bool = False
) -> Optional[dict[str, Any]]:
    """
    Fetch full intraday 1-min price + computed VWAP + delta minute volume.
    Uses EastMoney push2his trends2 (primary) -> Tencent minute/query (fallback).
    """
    c_norm = normalize_stock_code(code)
    if is_index:
        secid_map = {"000001": "1.000001", "399001": "0.399001", "399006": "0.399006"}
        sym_map = {"000001": "sh000001", "399001": "sz399001", "399006": "sz399006"}
        secid = secid_map.get(c_norm, f"1.{c_norm}")
        qq_sym = sym_map.get(c_norm, f"sh{c_norm}")
    else:
        secid = to_eastmoney_secid(c_norm)
        qq_sym = to_tencent_symbol(c_norm)

    # 1. EastMoney trends2
    em_url = "https://push2his.eastmoney.com/api/qt/stock/trends2/get"
    try:
        resp = await client.get(
            em_url,
            params={"fields1": "f1,f2,f3,f4,f5,f6,f8", "fields2": "f51,f52,f53,f56,f58", "secid": secid},
            headers=DEFAULT_HEADERS,
            timeout=2.5,
        )
        if resp.status_code == 200:
            data = resp.json().get("data")
            if isinstance(data, dict) and data.get("trends"):
                pts: list[dict[str, Any]] = []
                trade_date = None
                for row in data["trends"]:
                    segs = str(row).split(",")
                    if len(segs) >= 5:
                        hhmm = segs[0].split(" ")[-1][:5]
                        price = _safe_float(segs[2])
                        vol = _safe_float(segs[3]) or 0.0
                        vwap = _safe_float(segs[4]) or price
                        if price is not None:
                            day = trading_date_iso(segs[0].split(" ", 1)[0])
                            if not day or (trade_date and trade_date != day):
                                raise ValueError("东财分时日期缺失或混入多个交易日")
                            trade_date = day
                            pts.append(
                                {
                                    "time": hhmm,
                                    "price": round(price, 2),
                                    "vwap": round(vwap or price, 2),
                                    "volume": round(vol, 0),
                                }
                            )
                if pts:
                    return {
                        "name": str(data.get("name") or c_norm),
                        "prev_close": _safe_float(data.get("preClose")) or pts[0]["price"],
                        "intraday": pts,
                        "source": "eastmoney_intraday",
                        "trade_date": trade_date,
                    }
    except Exception as exc:
        logger.debug("EastMoney intraday failed for %s: %s", c_norm, exc)

    # 2. Tencent minute/query
    qq_url = f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={qq_sym}"
    try:
        resp = await client.get(qq_url, headers={"User-Agent": DEFAULT_HEADERS["User-Agent"]}, timeout=2.5)
        if resp.status_code == 200:
            node = (resp.json().get("data") or {}).get(qq_sym) or {}
            minute_data = node.get("data") or {}
            rows = minute_data.get("data") or []
            qt_info = node.get("qt", {}).get(qq_sym) or []
            name = qt_info[1] if len(qt_info) > 1 else c_norm
            prev_close = _safe_float(qt_info[4]) if len(qt_info) > 4 else None

            pts = []
            prev_cum_vol = 0.0
            sum_price = 0.0
            for idx, row in enumerate(rows):
                segs = str(row).split()
                if len(segs) >= 2:
                    hhmm_raw = segs[0]
                    price = _safe_float(segs[1])
                    cum_vol = _safe_float(segs[2]) if len(segs) >= 3 else 0.0
                    cum_amt = _safe_float(segs[3]) if len(segs) >= 4 else 0.0
                    if price is None or len(hhmm_raw) != 4:
                        continue
                    delta_vol = max(0.0, (cum_vol or 0.0) - prev_cum_vol)
                    prev_cum_vol = cum_vol or prev_cum_vol
                    sum_price += price
                    if not is_index and cum_vol and cum_vol > 0 and cum_amt and cum_amt > 0:
                        vwap = cum_amt / (cum_vol * 100.0)
                    else:
                        vwap = sum_price / (idx + 1)
                    pts.append(
                        {
                            "time": f"{hhmm_raw[:2]}:{hhmm_raw[2:]}",
                            "price": round(price, 2),
                            "vwap": round(vwap, 2),
                            "volume": round(delta_vol, 0),
                        }
                    )
            trade_date = trading_date_iso(minute_data.get("date"))
            if pts and trade_date:
                return {
                    "name": str(name),
                    "prev_close": prev_close or pts[0]["price"],
                    "intraday": pts,
                    "source": "tencent_intraday",
                    "trade_date": trade_date,
                }
    except Exception as exc:
        logger.debug("Tencent intraday failed for %s: %s", c_norm, exc)

    return None


@dataclass(frozen=True, slots=True)
class ReopenTrade:
    at: time
    price: Decimal
    shares: Decimal


@dataclass(frozen=True, slots=True)
class TencentMinuteSession:
    prev_close: Decimal | None
    points: dict[int, tuple[Decimal, Decimal]]
    close_price: Decimal | None = None
    first_limit_touch: time | None = None
    reopen_trades: tuple[ReopenTrade, ...] = ()
    minute_rows: tuple[str, ...] = field(default=(), repr=False, compare=False)


async def fetch_tencent_recent_trading_days(client: httpx.AsyncClient, count: int = 35) -> set[date]:
    symbol = "sh000001"
    try:
        response = await client.get(
            "https://web.ifzq.gtimg.cn/appstock/app/kline/kline",
            params={"param": f"{symbol},day,,,{count}"},
            headers={"User-Agent": DEFAULT_HEADERS["User-Agent"]}, timeout=3,
        )
        response.raise_for_status()
        payload = response.json()
        if payload["code"] != 0:
            return set()
        rows = payload["data"][symbol]["day"]
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        logger.debug("Tencent index daily calendar failed: %s", type(exc).__name__)
        return set()
    if not isinstance(rows, list):
        return set()
    days = set()
    for row in rows:
        if not isinstance(row, list) or not row:
            continue
        try:
            days.add(date.fromisoformat(row[0]))
        except (TypeError, ValueError):
            continue
    return days


async def fetch_tencent_recent_sessions(
    client: httpx.AsyncClient, symbol: str, *, include_minutes: bool = False,
) -> dict[date, TencentMinuteSession]:
    """Opening minutes and intraday limit-up evidence for each recent session."""
    try:
        response = await client.get(
            "https://web.ifzq.gtimg.cn/appstock/app/day/query",
            params={"code": symbol}, headers={"User-Agent": DEFAULT_HEADERS["User-Agent"]}, timeout=3,
        )
        response.raise_for_status()
        payload = response.json()
        if payload["code"] != 0:
            return {}
        raw_days = payload["data"][symbol]["data"]
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        logger.debug("Tencent recent sessions failed for %s: %s", symbol, type(exc).__name__)
        return {}
    if not isinstance(raw_days, list):
        return {}

    sessions = {}
    for raw in raw_days:
        if not isinstance(raw, dict) or not isinstance(raw.get("data"), list):
            continue
        try:
            session_date = date.fromisoformat(raw["date"])
        except (KeyError, TypeError, ValueError):
            continue
        sessions[session_date] = parse_tencent_minute_session(raw.get("prec"), raw["data"], include_minutes=include_minutes)
    return sessions


# The exchange uses the same 242 minute labels every day. Resolve the clock,
# opening offset and continuous-session flag once for each valid HHMM.
_SESSION_CLOSE = time(15)
_MINUTE_CLOCKS = {
    clock.strftime("%H%M"): (clock, minutes_from_open(clock), clock < CONTINUOUS_ENTRY_END)
    for clock in (time(*divmod(m, 60)) for m in range(9 * 60 + 30, 15 * 60 + 1))
    if EXIT_START <= clock <= time(11, 30) or time(13) <= clock <= _SESSION_CLOSE
}


def parse_tencent_minute_session(
    raw_prev_close: Any, rows: list[str], *, include_minutes: bool = False, exit_only: bool = False,
) -> TencentMinuteSession:
    # A complete capture must retain the whole session, even for a later exit.
    exit_only = exit_only and not include_minutes
    try:
        prev_close = Decimal(str(raw_prev_close))
        if not prev_close.is_finite() or not 0 < prev_close <= 1_000_000:
            prev_close = None
    except InvalidOperation:
        prev_close = None

    points = {}
    duplicate_minutes = set()
    minutes: dict[time, str] = {}
    conflicting_minutes = False
    close_price = None
    limit_price = calc_limit_up_price(prev_close) if prev_close is not None and not exit_only else None
    first_limit_touch = None
    reopens = []
    previous_minute = None
    previous_volume = Decimal(0)
    largest_reopen = Decimal(0)
    for row in rows:
        if not isinstance(row, str):
            continue
        parts = row.split()
        if len(parts) < 4 or (slot := _MINUTE_CLOCKS.get(parts[0])) is None:
            continue
        clock, minute, continuous = slot
        if exit_only and minute > 30 and clock != _SESSION_CLOSE:
            continue
        try:
            price, volume, amount = map(Decimal, parts[1:4])
            if include_minutes and (
                price.is_finite() and 0 < price <= 1_000_000
                and volume.is_finite() and volume >= 0 and amount.is_finite() and amount >= 0
            ):
                normalized = " ".join(parts[:4])
                conflicting_minutes |= minutes.setdefault(clock, normalized) != normalized
            if not continuous and clock != _SESSION_CLOSE:
                continue
            if not (price.is_finite() and 0 < price <= 1_000_000
                    and volume.is_finite() and volume > 0 and amount.is_finite() and amount > 0):
                continue
            if clock == _SESSION_CLOSE:
                close_price = price
                continue
            if not exit_only and (previous_minute is None or minute > previous_minute):
                consecutive = previous_minute is not None and previous_minute + 1 == minute
                traded_shares = (volume - previous_volume) * 100
                if limit_price is not None and traded_shares > 0:
                    if first_limit_touch is None and price == limit_price:
                        first_limit_touch = clock
                    elif first_limit_touch is not None and price < limit_price and consecutive and traded_shares > largest_reopen:
                        reopens.append(ReopenTrade(clock, price, traded_shares))
                        largest_reopen = traded_shares
                previous_minute, previous_volume = minute, volume
            if not 0 <= minute <= 30:
                continue
            # Stock volume is in lots of 100 shares; turnover is in yuan.
            vwap = amount / (volume * 100)
            if not 0 < vwap <= 1_000_000:
                continue
        except (ValueError, DecimalException):
            continue
        if minute in points:
            duplicate_minutes.add(minute)
        points[minute] = (price, vwap)
    for minute in duplicate_minutes:
        del points[minute]
    # Both sessions include their first and last timestamps, including the closing auction.
    full_rows = tuple(minutes[clock] for clock in sorted(minutes)) if len(minutes) == 242 and not conflicting_minutes else ()
    return TencentMinuteSession(prev_close, points, close_price, first_limit_touch, tuple(reopens), full_rows)


async def fetch_eastmoney_stock_announcements(
    client: httpx.AsyncClient, codes: list[str], page_size: int = 8
) -> list[dict[str, Any]]:
    """Fetch real company announcements from EastMoney Notice Center with exact clickable URLs."""
    if not codes:
        return []
    stock_list = ",".join(normalize_stock_code(c) for c in codes[:15])
    url = "https://np-anotice-stock.eastmoney.com/api/security/ann"
    params = {
        "sr": "-1",
        "page_size": str(page_size),
        "page_index": "1",
        "ann_type": "A",
        "stock_list": stock_list,
    }
    try:
        resp = await client.get(url, params=params, headers=DEFAULT_HEADERS, timeout=3.5)
        if resp.status_code != 200:
            return []
        rows = (resp.json().get("data") or {}).get("list") or []
        out: list[dict[str, Any]] = []
        for item in rows:
            art_code = str(item.get("art_code") or "")
            title = str(item.get("title") or "").strip()
            if not art_code.isalnum() or not title:
                continue
            code_info = (item.get("codes") or [{}])[0]
            scode = normalize_stock_code(str(code_info.get("stock_code") or ""))
            sname = str(code_info.get("short_name") or scode)
            col_name = ((item.get("columns") or [{}])[0]).get("column_name") or "公司公告"
            disp_time = str(item.get("display_time") or "")[:19]
            try:
                pub_dt = datetime.strptime(disp_time, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            out.append(
                {
                    "stock_code": scode or None,
                    "stock_name": sname or None,
                    "title": f"{sname}：{title}" if sname and sname not in title else title,
                    "summary": f"公告分类：{col_name}（东方财富公告中心法定披露同步）",
                    "source_name": "东方财富公告中心",
                    "external_id": art_code,
                    "published_at": pub_dt,
                    "origin_url": f"https://data.eastmoney.com/notices/detail/{scode}/{art_code}.html",
                    "priority": 1,
                }
            )
        return out
    except Exception as exc:
        logger.debug("EastMoney announcements fetch failed: %s", exc)
        return []


async def fetch_eastmoney_fast_news(
    client: httpx.AsyncClient, page_size: int = 8
) -> list[dict[str, Any]]:
    """Fetch real EastMoney 7x24 financial fast news with req_trace UUID."""
    url = "https://np-weblist.eastmoney.com/comm/web/getFastNewsList"
    params = {
        "client": "web",
        "biz": "web_724",
        "fastColumn": "102",
        "sortEnd": "",
        "pageSize": str(page_size),
        "req_trace": uuid.uuid4().hex,
    }
    try:
        resp = await client.get(url, params=params, headers=DEFAULT_HEADERS, timeout=3.5)
        if resp.status_code != 200:
            return []
        rows = (resp.json().get("data") or {}).get("fastNewsList") or []
        out: list[dict[str, Any]] = []
        for item in rows:
            title = str(item.get("title") or "").strip()
            summary = str(item.get("summary") or "").strip()
            news_code = str(item.get("code") or "")
            if not title or not news_code.isalnum():
                continue
            show_time = str(item.get("showTime") or "")[:19]
            try:
                pub_dt = datetime.strptime(show_time, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue

            stock_list = item.get("stockList") or []
            scode = None
            sname = None
            if stock_list and isinstance(stock_list[0], str) and "." in stock_list[0]:
                scode = normalize_stock_code(stock_list[0].split(".")[-1])

            out.append(
                {
                    "stock_code": scode,
                    "stock_name": sname,
                    "event_type": "CATALYST_NEWS",
                    "title": title,
                    "summary": summary or title,
                    "source_name": "东方财富 7×24 快讯",
                    "external_id": news_code,
                    "important": item.get("type") == "important" or item.get("isImportant") in (1, True),
                    "published_at": pub_dt,
                    "origin_url": (
                        f"https://finance.eastmoney.com/a/{news_code}.html"
                        if news_code
                        else "https://kuaixun.eastmoney.com/"
                    ),
                    "priority": 2,
                }
            )
        return out
    except Exception as exc:
        logger.debug("EastMoney fast news fetch failed: %s", exc)
        return []
