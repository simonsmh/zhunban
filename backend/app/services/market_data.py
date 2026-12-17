from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Optional
from weakref import WeakValueDictionary

from cachetools import TTLCache
import httpx

from app.db.market_archive import ArchivedPool
from app.engine.calculator import (
    calc_emotion_temperature,
    calc_exact_limit_up_pct,
    calc_limit_up_price,
)
from app.engine.rules import MarketRiskEvaluation, RuleEngine, StockOrderbookTick
from app.engine.position_tracking import EXIT_START
from app.services.transport import provider_tls
from app.services.adapters import (
    PRIOR_SAMPLE_LIMIT,
    LiveOrderbookSnapshot,
    OrderbookStateTracker,
    UpstreamCircuitBreaker,
    fetch_daily_kline_bars,
    fetch_eastmoney_breadth,
    fetch_eastmoney_indices_and_breadth,
    fetch_eastmoney_orderbook_single,
    fetch_intraday_minute_bars,
    fetch_live_pools_bundle,
    fetch_market_breadth_xuangubao,
    fetch_sina_orderbooks_batch,
    fetch_tencent_indices_and_turnover,
    fetch_tencent_orderbooks_batch,
    normalize_stock_code,
    summarize_limit_pools,
    trading_date_iso,
    usable_winner_quote,
)
from app.services.auction import AuctionFeed, opening_book
from app.services.chart_cache import SharedChartCache
from app.services.data_sources import Clock, Observation, Provider, SHANGHAI, Status, book_provider, session_timestamp
from app.services.fuyao import AUCTION_END, MARKET_INDICES, AuctionQuote, FuyaoMarketData
from app.services.fund_minutes import MINUTES as SESSION_MINUTES
from app.services.market_breadth import BreadthSample, LiveBreadth, choose as choose_breadth
from app.services.product_shadow import shadow

logger = logging.getLogger(__name__)
MARKET_TIMEZONE = SHANGHAI

# 交易时段轮询档位（源站限流防护：东财公开接口无明文限额，盘后空转是 502 主因之一）
# fast: 盘中 09:15-15:05，高频轮询；slow: 收盘后/盘前，每 5 分钟刷新一次收盘定稿；
# off: 周六日，全停（快照保持上一个交易日收盘定稿）。
MARKET_OPEN = time(9, 15)
MARKET_CLOSE = time(15, 5)
OFFHOURS_REFRESH_SECONDS = 300
POOLS_CACHE_KEY = "zhunban:pools_bundle:v3"
INDICES_CACHE_KEY = "zhunban:indices:v1"


def _is_complete_pools_bundle(pools: dict[str, Any] | None) -> bool:
    """涨停池是否完整：缺任一核心字段（跌停家数/炸板率/封板率/涨停家数）即视为
    本次取数失败。不完整的池子不进缓存——否则一次接口抖动会把坏值冻住，
    情绪温度整晚归零、P0 熔断，直到缓存过期才恢复。"""
    if not isinstance(pools, dict):
        return False
    return all(
        pools.get(key) is not None
        for key in ("limit_down_count", "broken_rate", "seal_rate", "limit_up_count")
    )
def poll_mode_for(now: datetime) -> str:
    """返回当前时刻的轮询档位：fast | slow | off。`now` 须带 Asia/Shanghai 时区。"""
    if now.weekday() >= 5:
        return "off"
    t = now.time()
    if MARKET_OPEN <= t < time(11, 31) or time(13) <= t < MARKET_CLOSE:
        return "fast"
    return "slow"


def is_recent_book(book: LiveOrderbookSnapshot | None, now: datetime) -> bool:
    if not book or not book.quote_at:
        return False
    stamp = book.quote_at.replace(tzinfo=MARKET_TIMEZONE) if book.quote_at.tzinfo is None else book.quote_at
    provider = book_provider(getattr(book, "source", None))
    return Observation(provider, stamp.astimezone(SHANGHAI).date(), stamp, now, Clock.EXCHANGE).status(
        now, now.date(), max_age=timedelta(seconds=45)
    ) == Status.FRESH


def is_current_position_quote(book: LiveOrderbookSnapshot | None, now: datetime) -> bool:
    return (
        book is not None and book.quote_at is not None and is_recent_book(book, now)
        and book.quote_at.date() == now.date() and EXIT_START <= book.quote_at.time() <= now.time()
        and book.reported_open_price is not None and book.reported_open_price.is_finite()
        and book.reported_open_price > 0 and book.reported_prev_close is not None
        and book.reported_prev_close.is_finite() and book.reported_prev_close > 0
    )


@dataclass
class IndexQuote:
    code: str
    name: str
    price: Optional[float]
    pct_change: Optional[float]
    change: Optional[float]
    status: str = "OK"  # OK / DELAYED / MISSING


@dataclass
class MarketOverviewSnapshot:
    trade_date: str
    updated_at: str
    freshness_tag: str  # 盘中实时 / 收盘定稿 / 非今日快照
    data_source: str  # eastmoney_live / tencent_fallback / fuyao_index / missing
    data_source_label: str
    is_snapshot_delayed: bool
    scenario: str
    pools_source: str | None = None
    observed_at: str = ""

    # 1. 顶部指数区
    indices: list[IndexQuote] = field(default_factory=list)
    # 2. 量能区 (万亿元, 沪深两市不含北交所)
    turnover_trillion: Optional[float] = None
    # 3. 情绪仪表盘
    emotion_temp: Optional[float] = None
    breadth_input: dict[str, Any] | None = None
    # 4. 市场宽度区
    up_count: Optional[int] = None
    down_count: Optional[int] = None
    flat_count: Optional[int] = None
    limit_up_count: Optional[int] = None
    limit_down_count: Optional[int] = None
    broken_board_count: Optional[int] = None
    seal_rate: Optional[float] = None
    broken_rate: Optional[float] = None
    yesterday_lu_sample: dict[str, Any] | None = None
    yesterday_lu_avg_pct: Optional[float] = None
    yesterday_lu_big_loss_ratio: Optional[float] = None
    # 5. 四宫格
    max_streak: Optional[int] = None
    streak_2plus_count: Optional[int] = None
    top_sector: Optional[str] = None
    top_sector_count: Optional[int] = None
    top_sector_source: str = "口径：东方财富概念"
    big_loss_count: Optional[int] = None
    big_loss_definition: str = "盘中涨幅≥7%回落至≤-3%或昨涨停今跌≥5%"
    # 6. P0 风控评估
    risk: Optional[dict[str, Any]] = None
    # 7. 连板天梯 & 板块统计
    ladder: list[dict[str, Any]] = field(default_factory=list)
    sectors: list[dict[str, Any]] = field(default_factory=list)
    # 8. 上证分时走势（供 TradingView Lightweight Charts）
    intraday_series: list[dict[str, Any]] = field(default_factory=list)
    intraday_source: str | None = None
    intraday_prev_close: float | None = None

    def __post_init__(self) -> None:
        # Old index-only snapshots can contain the compact Tencent date (YYYYMMDD).
        # Normalize on load as well, before comparing them with dated exchange archives.
        self.trade_date = trading_date_iso(self.trade_date)

    def live_breadth(self, now: datetime) -> BreadthSample | None:
        sample = BreadthSample.cached(self.breadth_input)
        return sample if (sample and not self.is_snapshot_delayed and self.trade_date == now.date().isoformat()
                          and sample.live_status(now, now.date()) == Status.FRESH) else None


def _current_winner_sample(sample: dict[str, Any] | None, now: datetime) -> bool:
    if not isinstance(sample, dict):
        return False
    try:
        required = min(PRIOR_SAMPLE_LIMIT, sample["total"])
        stamp = datetime.fromisoformat(sample["oldest"])
        return (required > 0 and required == sample["required"] == sample["received"]
                and date.fromisoformat(sample["day"]) < now.date()
                and usable_winner_quote(stamp, now.date(), now))
    except (TypeError, ValueError, KeyError):
        return False


def evaluate_snapshot_risk(
    rule_engine: RuleEngine, snapshot: MarketOverviewSnapshot, now: datetime,
) -> MarketRiskEvaluation:
    if snapshot.scenario == "live_feed":
        inactive = poll_mode_for(now) != "fast" or not (AUCTION_END <= now.time() < time(15))
        observed = session_timestamp(snapshot.observed_at)
        expired = (snapshot.is_snapshot_delayed or snapshot.trade_date != now.date().isoformat()
                   or observed is None or not timedelta(0) <= now - observed <= timedelta(seconds=90))
        if inactive or expired:
            risk = rule_engine.evaluate_market_p0(None, None, None, None)
            risk.cycle_label = "非交易时段" if inactive else "等待当日行情"
            risk.veto_reasons = ["非交易时段，暂停信号" if inactive else "行情过期或缺失，暂停信号"]
            risk.strategy_advice = risk.veto_reasons[0]
            return risk
        if not _current_winner_sample(snapshot.yesterday_lu_sample, now):
            risk = rule_engine.evaluate_market_p0(None, None, None, None)
            risk.veto_reasons = ["昨涨停样本缺失或报价过期，暂停信号"]
            risk.strategy_advice = risk.veto_reasons[0]
            return risk
    return rule_engine.evaluate_market_p0(
        snapshot.broken_rate, snapshot.limit_down_count,
        snapshot.yesterday_lu_big_loss_ratio,
        snapshot.emotion_temp if snapshot.scenario != "live_feed" or snapshot.live_breadth(now) else None,
    )


def entry_status(risk: MarketRiskEvaluation) -> str:
    """A safety lock due to incomplete data is not a measured P0 market veto."""
    if risk.cycle_label == "非交易时段":
        return "closed"
    if risk.risk_p0_veto and not risk.risk_data_anomaly:
        return "p0_veto"
    if risk.risk_data_anomaly or risk.cycle_code == "UNKNOWN":
        return "data_missing"
    return "cap_zero" if min(risk.single_pos_cap, risk.total_pos_cap) <= 0 else "open"


def _can_cache_pools(pools: dict[str, Any] | None, now: datetime) -> bool:
    if pools is None or not _is_complete_pools_bundle(pools):
        return False
    trade_date = pools.get("trade_date")
    today = now.date().isoformat()
    return isinstance(trade_date, str) and (
        trade_date < today if now.time() < AUCTION_END else trade_date == today
    )


def _closed_index(snapshot: MarketOverviewSnapshot, code: str, now: datetime) -> tuple[str, float] | None:
    """Pin a completed index session only while the market is closed."""
    if now.weekday() < 5 and MARKET_OPEN <= now.time() < MARKET_CLOSE:
        return None
    # For holidays or a stale overview, leave the short cache in charge.
    expected = now.date() - timedelta(days=int(now.time() < MARKET_OPEN))
    while expected.weekday() >= 5:
        expected -= timedelta(days=1)
    day = snapshot.trade_date
    if day != expected.isoformat():
        return None
    for index in snapshot.indices:
        if index.code == code and index.price and math.isfinite(index.price) and index.price > 0:
            return day, index.price
    return None


def _verified_index_close(payload: dict[str, Any], code: str, reference: tuple[str, float]) -> bool:
    """Keep auction points in the raw chart, but require all 241 regular-session quotes."""
    if (payload.get("status") != "OK" or payload.get("code") != code or payload.get("period") != "intraday"
            or payload.get("trade_date") != reference[0]):
        return False
    try:
        rows = payload["intraday"]
        stamps = tuple(p["time"] for p in rows)
        return (payload.get("source") in ("eastmoney_intraday", "tencent_intraday")
                and isinstance(payload.get("name"), str)
                and math.isfinite(payload["prev_close"]) and payload["prev_close"] > 0
                and stamps == tuple(sorted(set(stamps)))
                and tuple(t for t in stamps if "09:30" <= t <= "11:30" or t >= "13:01") == SESSION_MINUTES
                and all(math.isfinite(p["price"]) and p["price"] > 0 and math.isfinite(p["vwap"])
                        and math.isfinite(p["volume"]) and p["volume"] >= 0 for p in rows)
                and abs(rows[-1]["price"] - reference[1]) <= 0.010001)
    except (KeyError, IndexError, TypeError, ValueError):
        return False


class MarketDataService:
    """
    单飞行情与真实五档盘口采集服务（Tech Design 4.2）：
    - 东方财富 push2 主源连续 3 次超时/502 -> 熔断 60 秒并自动切换腾讯 / 新浪备源
    - 东方财富 push2ex 涨停池/炸板池/跌停池 + 选股宝宽度 + 腾讯五档批量盘口协同补全
    - 进程内 OrderbookStateTracker 实时计算卖一 3 秒衰减率与连续封板时长
    - 严禁 0 值兜底：接口均失败时写入 None（MISSING）
    """

    def _get_lock(self, name: str) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        cur = self._locks.get(name)
        if cur is None or cur[0] is not loop:
            cur = (loop, asyncio.Lock())
            self._locks[name] = cur
        return cur[1]

    def __init__(self, rule_engine: RuleEngine) -> None:
        self.rule_engine = rule_engine
        self.scenario = "live_feed"
        self.em_breaker = UpstreamCircuitBreaker(fail_threshold=3, open_seconds=60.0)
        self._index_breaker = UpstreamCircuitBreaker(fail_threshold=3, open_seconds=60.0, feed="index")
        self.breadth = LiveBreadth()
        self.orderbook_tracker = OrderbookStateTracker()
        self._fuyao = FuyaoMarketData()
        self.auctions = AuctionFeed(self)
        self.shared_chart_cache: SharedChartCache | None = None
        self._book_requests: TTLCache[str, bool] = TTLCache(maxsize=512, ttl=30)
        self._book_queue: set[str] = set()
        self._book_worker: asyncio.Task | None = None
        self._locks: dict = {}
        self._kline_locks: WeakValueDictionary[tuple[asyncio.AbstractEventLoop, str], asyncio.Lock] = (
            WeakValueDictionary()
        )
        self._pool_by_code: dict[str, dict[str, Any]] = {}
        self.live_orderbooks: dict[str, LiveOrderbookSnapshot] = {}
        self.live_orderbook_meta: dict[str, dict[str, Any]] = {}
        # 收盘后涨停池不再变化：进程内缓存当日收盘池子，不再每 5 秒重拉 4 次
        self._pools_cache: dict[str, Any] | None = None
        self._pools_cache_date: date | None = None
        self.closed_pools: dict[date, ArchivedPool] = {}
        self._fuyao_pools_cache: TTLCache[tuple[date, bool], dict[str, Any]] = TTLCache(maxsize=2, ttl=30)
        self.last_snapshot_at: datetime | None = None
        self._kline_cache: TTLCache[str, dict[str, Any]] = TTLCache(maxsize=128, ttl=120)
        self._intraday_cache: TTLCache[str, dict[str, Any]] = TTLCache(maxsize=128, ttl=20)
        self._closed_indices: TTLCache[str, dict[str, Any]] = TTLCache(maxsize=6, ttl=6 * 3600)
        self.index_cache_restore: dict[str, int] | None = None
        self._upstream_chart_misses: TTLCache[str, bool] = TTLCache(maxsize=128, ttl=2)
        self.latest_snapshot: MarketOverviewSnapshot = self._missing_snapshot()
        self.latest_snapshot.freshness_tag = "初始化中"
        self.latest_snapshot.data_source_label = "正在获取首份实盘行情"

    def _get_freshness_tag(self, snap_date_str: Optional[str] = None) -> str:
        now = datetime.now(MARKET_TIMEZONE)
        today_str = now.date().isoformat()
        if snap_date_str and snap_date_str != today_str:
            return "非今日快照"
        if now.weekday() >= 5:
            return "非今日快照"
        t = now.time()
        if time(11, 31) <= t < time(13):
            return "午间休市"
        if time(9, 15) <= t <= time(15, 0):
            return "盘中实时"
        if t >= time(15, 35):
            return "收盘定稿"
        return "非今日快照"

    def _missing_snapshot(self) -> MarketOverviewSnapshot:
        return MarketOverviewSnapshot(
            trade_date="", updated_at="", freshness_tag="行情缺失", data_source="missing",
            data_source_label="暂无可核验行情", is_snapshot_delayed=True, scenario="live_feed",
            indices=[IndexQuote(c, name, None, None, None, "MISSING") for c, name in
                     [("000001", "上证指数"), ("399001", "深证成指"), ("399006", "创业板指")]],
            risk=asdict(self.rule_engine.evaluate_market_p0(None, None, None, None)),
        )

    def restore_closed_pool(self, pool: ArchivedPool) -> None:
        """A sealed pool can restore a dated ladder, never live breadth, an index or a P0 input."""
        previous = self.latest_snapshot
        day = pool.trade_date.isoformat()
        if not pool.rows or previous.trade_date > day or pool.source not in ("fuyao", "eastmoney"):
            return
        name = "扶摇" if pool.source == "fuyao" else "东财"
        summary = summarize_limit_pools(pool.trade_date, pool.rows, None, None, None, source=pool.source + "_pools")
        if previous.trade_date == day and previous.pools_source:
            # Older releases truncated each tier and saved only five tiers. Repair just
            # the missing tickers if both publications agree on the entire population.
            if (previous.streak_2plus_count != summary["streak_2plus_count"]
                    or previous.limit_up_count != summary["limit_up_count"]
                    or previous.pools_source != summary["source"]):
                return
            old = {(t["streak"], s["code"]) for t in previous.ladder for s in t["stocks"]}
            new = {(t["streak"], s["code"]) for t in summary["ladder"] for s in t["stocks"]}
            if old < new:
                self.latest_snapshot = replace(previous, ladder=summary["ladder"], is_snapshot_delayed=True)
            return
        same_day = previous.trade_date == day and previous.data_source != "missing"
        fallback = previous if same_day else self._missing_snapshot()
        label = name + "涨停收盘归档"
        snap = replace(
            fallback, trade_date=day, freshness_tag="收盘归档", is_snapshot_delayed=True,
            data_source=fallback.data_source if same_day else pool.source + "_archive",
            data_source_label=fallback.data_source_label + " + " + label if same_day else label,
            pools_source=pool.source + "_archive", limit_up_count=summary["limit_up_count"],
            streak_2plus_count=summary["streak_2plus_count"], max_streak=summary["max_streak"],
            ladder=summary["ladder"], sectors=summary["sectors"], top_sector=summary["top_sector"],
            top_sector_count=summary["top_sector_count"], top_sector_source=name + "收盘归档",
        )
        snap.risk = asdict(evaluate_snapshot_risk(self.rule_engine, snap, datetime.now(MARKET_TIMEZONE)))
        self.latest_snapshot = snap
        self._pool_by_code = {}

    async def _fetch_indices_and_breadth(
        self, client: httpx.AsyncClient, shared: SharedChartCache | None, now: datetime,
    ) -> dict[str, Any] | None:
        cache_key = f"{INDICES_CACHE_KEY}:fuyao" if self._fuyao.enabled else INDICES_CACHE_KEY
        idx_payload: Optional[dict[str, Any]] = None
        if shared is not None:
            idx_payload = await shared.get_json(cache_key)
        east_frame = None
        east_attempted = False
        if idx_payload is None:
            idx_payload = await self._fuyao.index_snapshot(client)
            if idx_payload is None and self._index_breaker.allow_request():
                east_attempted = True
                idx_payload = east_frame = await fetch_eastmoney_indices_and_breadth(client)
                if idx_payload:
                    self._index_breaker.record_success()
                else:
                    self._index_breaker.record_failure()

            if idx_payload is None:
                idx_payload = await fetch_tencent_indices_and_turnover(client)

            if idx_payload is not None and shared is not None:
                await shared.set_json(cache_key, idx_payload, 5)

        async def east():
            # Index and breadth may share a response, not validation/health state.
            frame = east_frame if east_attempted else idx_payload
            if frame and "breadth_status" in frame and frame.get("source") == "eastmoney_live":
                return frame.get("breadth_sample"), Status(frame["breadth_status"])
            if east_attempted:
                return None, Status.UNAVAILABLE
            return await fetch_eastmoney_breadth(client)

        await self.breadth.refresh(now, shared, {
            Provider.EASTMONEY: east,
            Provider.XUANGUBAO: lambda: fetch_market_breadth_xuangubao(client),
        }, received_clock=lambda: datetime.now(MARKET_TIMEZONE))
        return idx_payload

    async def _fetch_preferred_pools(
        self, client: httpx.AsyncClient, now: datetime, sessions: tuple[date, ...],
    ) -> dict[str, Any] | None:
        prior = self.closed_pools.get(sessions[-2]) if len(sessions) >= 2 else None
        rows = prior.rows if prior and prior.next_trade_date in (sessions[-1], None) else None
        if not self._fuyao.enabled:
            return await fetch_live_pools_bundle(client, sessions, rows)
        key = (now.date(), now.time() >= AUCTION_END)
        preferred = self._fuyao_pools_cache.get(key)
        day = sessions[-1].isoformat() if sessions else None
        if preferred is not None and (not day or preferred["trade_date"] == day):
            return preferred
        preferred = await self._fuyao.limit_pools(client, now, (sessions[-2], sessions[-1], rows) if rows else None)
        if preferred and day and preferred["trade_date"] != day:
            preferred = None
        if _is_complete_pools_bundle(preferred):
            self._fuyao_pools_cache[key] = preferred
            return preferred
        fallback = await fetch_live_pools_bundle(client, sessions, rows)
        return max(
            (bundle for bundle in (preferred, fallback) if bundle is not None),
            key=lambda bundle: (bundle["trade_date"], _is_complete_pools_bundle(bundle)),
            default=None,
        )

    async def _snapshot_pools(self, client: httpx.AsyncClient, now: datetime,
                              shared: SharedChartCache | None, key: str,
                              sessions: tuple[date, ...]) -> tuple[dict | None, bool]:
        """Return a complete cached pool if possible, and whether it came from Redis."""
        day = sessions[-1].isoformat() if sessions else None
        if (self._pools_cache is not None and self._pools_cache_date == now.date()
                and (not day or self._pools_cache.get("trade_date") == day)
                and now.time() >= MARKET_CLOSE and _can_cache_pools(self._pools_cache, now)
                and (not self._fuyao.enabled or self._pools_cache.get("source") == "fuyao_pools")):
            return self._pools_cache, False
        if shared is not None:
            cached = await shared.get_json(key)
            if _can_cache_pools(cached, now) and (not day or cached["trade_date"] == day):
                return cached, True
        return await self._fetch_preferred_pools(client, now, sessions), False

    async def refresh_market_snapshot(self, calendar: tuple[date, ...] = ()) -> MarketOverviewSnapshot:
        """
        Single-flight market refresh.
        In `live_feed` mode: queries real EastMoney/Tencent/Xuangubao APIs concurrently
        with 3-strike circuit breaker and strict MISSING sentinels (no zero-fill).
        """
        async with self._get_lock('main'):
            now_dt = datetime.now(MARKET_TIMEZONE)
            shared = self.shared_chart_cache
            sessions = tuple(d for d in calendar if d < now_dt.date()
                             or (d == now_dt.date() and now_dt.time() >= AUCTION_END))[-2:]
            pools_key = f"{POOLS_CACHE_KEY}:fuyao" if self._fuyao.enabled else POOLS_CACHE_KEY
            async with httpx.AsyncClient(verify=provider_tls(), follow_redirects=True) as client:
                # A remote pool lookup must not serialize the index and minute requests behind it.
                idx_payload, (pools, pools_from_redis), chart = await asyncio.gather(
                    self._fetch_indices_and_breadth(client, shared, now_dt),
                    self._snapshot_pools(client, now_dt, shared, pools_key, sessions),
                    fetch_intraday_minute_bars(client, "000001", is_index=True),
                )

                # 刚拉到的、或进程内收盘缓存的池子都写回 Redis（收盘后 1 小时 TTL），
                # 让收盘后起的新实例也能直接命中；Redis 命中的不再回写，避免过期数据被续命。
                # 只写回完整的池子：不完整的会把 Redis 里原来好的值覆盖成坏值。
                if (
                    pools is not None
                    and not pools_from_redis
                    and shared is not None
                    and _can_cache_pools(pools, now_dt)
                ):
                    can_freeze = not self._fuyao.enabled or pools.get("source") == "fuyao_pools"
                    ttl = 3600 if now_dt.time() >= MARKET_CLOSE and can_freeze else 30
                    await shared.set_json(pools_key, pools, ttl)
                if (
                    pools is not None
                    and now_dt.time() >= MARKET_CLOSE
                    and _can_cache_pools(pools, now_dt)
                    and (not self._fuyao.enabled or pools.get("source") == "fuyao_pools")
                ):
                    self._pools_cache = pools
                    self._pools_cache_date = now_dt.date()

            prior = self.latest_snapshot
            chart_day = trading_date_iso((chart or {}).get("trade_date"))
            day = trading_date_iso(pools.get("trade_date")) if pools else chart_day
            # A chart may already quote the new session before an auction has ended.
            # It must not replace the last closed pool or give it a new date.
            invalid_day = (not day or day > now_dt.date().isoformat()
                           or bool(sessions) and day != sessions[-1].isoformat())
            incomplete = (not _is_complete_pools_bundle(pools) and prior.seal_rate is not None
                          and prior.limit_down_count is not None)
            if (invalid_day or (idx_payload is None and pools is None) or day < prior.trade_date or
                    (prior.pools_source and day == prior.trade_date and (not pools or incomplete)
                     and not prior.pools_source.endswith("_archive"))):
                # Never redate yesterday's indices or promote a stale market to a fresh signal.
                snap = replace(prior, is_snapshot_delayed=True, freshness_tag="上次快照" if prior.trade_date else "上游不可用")
                snap.risk = asdict(evaluate_snapshot_risk(self.rule_engine, snap, now_dt))
                self.latest_snapshot = snap
                self.last_snapshot_at = datetime.now(MARKET_TIMEZONE)
                self._pool_by_code = {}
                self._observe_products(snap, self.last_snapshot_at)
                return snap

            if (pools is None and prior.trade_date == day and prior.pools_source
                    and prior.pools_source.endswith("_archive")):
                # Chart and archived close have the same date. Do not infer unarchived fields.
                pools = {k: getattr(prior, k) for k in (
                    "trade_date", "limit_up_count", "ladder", "max_streak", "streak_2plus_count",
                    "top_sector", "top_sector_count", "sectors")}
                pools["source"] = prior.pools_source

            now_str = datetime.now(MARKET_TIMEZONE).strftime("%H:%M:%S")
            trade_date_str = day
            is_today = trade_date_str == now_dt.date().isoformat()
            self._pool_by_code = ((pools or {}).get("pool_by_code") or {}) if is_today else {}

            indices = [
                IndexQuote(
                    code=it["code"],
                    name=it["name"],
                    price=it["price"],
                    pct_change=it["pct_change"],
                    change=it["change"],
                    status="OK" if it["price"] is not None else "MISSING",
                )
                for it in (idx_payload or {}).get("indices", [])
            ]
            if not indices:
                indices = [
                    IndexQuote("000001", "上证指数", None, None, None, "MISSING"),
                    IndexQuote("399001", "深证成指", None, None, None, "MISSING"),
                    IndexQuote("399006", "创业板指", None, None, None, "MISSING"),
                ]

            live_breadth, _ = choose_breadth(date.fromisoformat(trade_date_str), datetime.now(MARKET_TIMEZONE),
                                             self.breadth.latest, None)
            up_count, down_count, flat_count = (live_breadth.up, live_breadth.down, live_breadth.flat
                                                ) if live_breadth else (None, None, None)

            seal_rate = (pools or {}).get("seal_rate")
            broken_rate = (pools or {}).get("broken_rate")
            limit_up_count = (pools or {}).get("limit_up_count")
            limit_down_count = (pools or {}).get("limit_down_count")
            broken_board_count = (pools or {}).get("broken_board_count")
            max_streak = (pools or {}).get("max_streak")
            streak_2plus = (pools or {}).get("streak_2plus_count")
            ylu_avg = (pools or {}).get("yesterday_lu_avg_pct")
            ylu_big_loss_ratio = (pools or {}).get("yesterday_lu_big_loss_ratio")
            big_loss_count = (pools or {}).get("big_loss_count")

            emotion_temp = calc_emotion_temperature(
                up_count=up_count,
                down_count=down_count,
                seal_rate=seal_rate,
                max_streak=max_streak,
                streak_2plus_count=streak_2plus,
                yesterday_lu_avg_pct=ylu_avg,
                limit_down_count=limit_down_count,
                big_loss_count=big_loss_count,
            )

            pool_source = (pools or {}).get("source", "eastmoney_pools") if pools is not None else None
            index_source = (idx_payload or {}).get("source")
            labels = []
            if index_source:
                labels.append({"fuyao_index": "扶摇指数", "eastmoney_live": "东财指数", "tencent_fallback": "腾讯指数"}[index_source])
            if pool_source:
                labels.append({"fuyao_pools": "扶摇涨跌停池", "eastmoney_pools": "东财涨跌停池",
                               "fuyao_archive": "扶摇涨停收盘归档", "eastmoney_archive": "东财涨停收盘归档"}[pool_source])

            series = []
            if chart and chart_day == trade_date_str:
                try:
                    series_date = date.fromisoformat(chart_day)
                    for point in chart["intraday"]:
                        timestamp = datetime.combine(
                            series_date, time.fromisoformat(point["time"]), MARKET_TIMEZONE
                        )
                        series.append({
                            **point,
                            "label": point["time"],
                            "time": int(timestamp.timestamp()),
                            "value": point["price"],
                        })
                except (KeyError, ValueError):
                    series = []

            self.latest_snapshot = MarketOverviewSnapshot(
                trade_date=trade_date_str,
                updated_at=now_str,
                observed_at=now_dt.isoformat(timespec="microseconds"),
                freshness_tag=self._get_freshness_tag(trade_date_str) if trade_date_str else "交易日待核实",
                data_source=index_source or pool_source or "missing",
                data_source_label=" + ".join(labels),
                is_snapshot_delayed=not is_today or not _is_complete_pools_bundle(pools) or idx_payload is None,
                scenario="live_feed",
                pools_source=pool_source,
                indices=indices,
                turnover_trillion=(idx_payload or {}).get("turnover_trillion"),
                emotion_temp=emotion_temp,
                breadth_input=live_breadth.stored() if live_breadth else None,
                up_count=up_count,
                down_count=down_count,
                flat_count=flat_count,
                limit_up_count=limit_up_count,
                limit_down_count=limit_down_count,
                broken_board_count=broken_board_count,
                seal_rate=seal_rate,
                broken_rate=broken_rate,
                yesterday_lu_sample=(pools or {}).get("yesterday_lu_sample"),
                yesterday_lu_avg_pct=ylu_avg,
                yesterday_lu_big_loss_ratio=ylu_big_loss_ratio,
                max_streak=max_streak,
                streak_2plus_count=streak_2plus,
                top_sector=(pools or {}).get("top_sector"),
                top_sector_count=(pools or {}).get("top_sector_count"),
                top_sector_source="口径：扶摇行业" if pool_source in ("fuyao_pools", "fuyao_archive") else "口径：东方财富行业/概念",
                big_loss_count=big_loss_count,
                ladder=(pools or {}).get("ladder", []),
                sectors=(pools or {}).get("sectors", []),
                intraday_series=series,
                intraday_source=chart["source"] if series else None,
                intraday_prev_close=chart["prev_close"] if series else None,
            )
            self.latest_snapshot.risk = asdict(evaluate_snapshot_risk(
                self.rule_engine, self.latest_snapshot, datetime.now(MARKET_TIMEZONE)
            ))
            self.last_snapshot_at = datetime.now(MARKET_TIMEZONE)
            self._observe_products(self.latest_snapshot, self.last_snapshot_at)
            return self.latest_snapshot

    def _observe_products(self, snap: MarketOverviewSnapshot, now: datetime) -> None:
        if shadow.enabled:
            shadow.observe(shadow.market_breadth, self.breadth.latest, now.date(), now,
                           current=snap.live_breadth(now) is not None, attempts=self.breadth.health(now.date()))

    async def refresh_live_orderbooks(
        self,
        codes: list[str],
        *,
        auction_date: date | None = None,
        quote_filter: Callable[[LiveOrderbookSnapshot], bool] | None = None,
    ) -> dict[str, LiveOrderbookSnapshot]:
        """
        High-frequency (1–3s) 5-level orderbook batch refresh strictly scoped to
        active watchlist and open positions.
        Fallback chain: EastMoney L5 (circuit-breaker protected) -> Tencent L5 batch -> Sina L5 batch.
        """
        norm_codes = list({normalize_stock_code(c) for c in codes if c})
        if not norm_codes:
            return {}

        def accepts_quote(book: LiveOrderbookSnapshot) -> bool:
            if book.stock_code not in norm_codes or book.quote_at is None:
                return False
            if quote_filter is not None and not quote_filter(book):
                return False
            if auction_date is None:
                return True
            # Apply the same evidence requirements before advancing the
            # vendor chain, or an empty first response can mask a good fallback.
            at = datetime.now(MARKET_TIMEZONE)
            return at.date() == auction_date and opening_book(book, book.stock_code, at)

        async with self._get_lock('ob'):
            fetched: dict[str, LiveOrderbookSnapshot] = {}
            async with httpx.AsyncClient(verify=provider_tls(), follow_redirects=True) as client:
                if len(norm_codes) <= 6 and self.em_breaker.allow_request():
                    em_results = await asyncio.gather(
                        *(fetch_eastmoney_orderbook_single(client, c) for c in norm_codes)
                    )
                    em_ok = [r for r in em_results if r is not None]
                    if em_ok:
                        self.em_breaker.record_success()
                        for r in em_ok:
                            if accepts_quote(r):
                                fetched[r.stock_code] = r
                    else:
                        self.em_breaker.record_failure()

                # Bound the upstream request size without limiting the number of plans.
                batch_size = 60
                for fetch_batch in (fetch_tencent_orderbooks_batch, fetch_sina_orderbooks_batch):
                    missing_codes = [code for code in norm_codes if code not in fetched]
                    for offset in range(0, len(missing_codes), batch_size):
                        result = await fetch_batch(client, missing_codes[offset:offset + batch_size])
                        fetched.update({code: book for code, book in result.items() if accepts_quote(book)})

            for code, ob in list(fetched.items()):
                prior = self.live_orderbooks.get(code)
                if prior and prior.quote_at and (not ob.quote_at or ob.quote_at < prior.quote_at):
                    # Return genuine earlier auction evidence to its caller
                    # but never rewind the live book or its intraday tracker.
                    if auction_date is None:
                        fetched.pop(code)
                    continue
                self.live_orderbooks[code] = ob
                self.live_orderbook_meta[code] = (self.orderbook_tracker.update(
                    ob, pool_meta=self._pool_by_code.get(code)
                ) if is_recent_book(ob, datetime.now(MARKET_TIMEZONE)) else {})

            return fetched

    async def fetch_final_auction_quotes(
        self, codes: list[str], *, issues: dict[str, str] | None = None,
    ) -> dict[str, AuctionQuote]:
        async with httpx.AsyncClient(verify=provider_tls()) as client:
            return await self._fuyao.auction_quotes(client, codes, issues=issues)

    async def lookup_stock_quote(self, code: str) -> Optional[dict[str, Any]]:
        """On-demand real quote lookup (for Watchlist Add form auto-fill)."""
        c = normalize_stock_code(code)
        res = await self.refresh_live_orderbooks([c])
        ob = res.get(c)
        if not ob:
            return None
        lu = calc_limit_up_price(ob.prev_close)
        return {
            "stock_code": ob.stock_code,
            "stock_name": ob.stock_name,
            "prev_close": float(ob.prev_close),
            "open_price": float(ob.open_price),
            "current_price": float(ob.current_price),
            "limit_up_price": float(lu),
            "exact_limit_up_pct": calc_exact_limit_up_pct(ob.prev_close),
            "pct_change": ob.pct_change,
            "vwap": float(ob.vwap),
            "turnover_pct": ob.turnover_pct,
            "float_cap_yi": ob.reported_float_cap_yi,
            "vol_ratio": ob.vol_ratio,
            "bids": [asdict(b) for b in ob.bids],
            "asks": [asdict(a) for a in ob.asks],
            "source": ob.source,
            "quote_time": ob.quote_at.replace(tzinfo=MARKET_TIMEZONE).isoformat() if ob.quote_at else None,
        }

    def request_orderbooks(self, codes: list[str]) -> None:
        """A GET never waits for provider IO. Concurrent misses coalesce into one background batch."""
        for raw in codes:
            code = normalize_stock_code(raw)
            if code not in self._book_requests:
                self._book_requests[code] = True
                self._book_queue.add(code)
        if self._book_queue and (not self._book_worker or self._book_worker.done()):
            self._book_worker = asyncio.create_task(self._load_orderbooks())

    async def _load_orderbooks(self) -> None:
        while self._book_queue:
            codes, self._book_queue = list(self._book_queue), set()
            try:
                await self.refresh_live_orderbooks(codes)
            except Exception:
                logger.exception("Order book refresh failed")

    async def stop(self) -> None:
        await self.auctions.stop()
        if self._book_worker and not self._book_worker.done():
            self._book_worker.cancel()
            await asyncio.gather(self._book_worker, return_exceptions=True)

    def _shared_chart_key(self, key: str) -> str:
        return f"zhunban:kline:v2:{self._fuyao.enabled}:{key}"

    def _close_key(self, code: str, reference: tuple[str, float]) -> str:
        return f"{self.scenario}:closed:{reference[0]}:{code}:{reference[1]:.4f}"

    async def restore_index_closes(self) -> None:
        """Reuse verified closed charts after a container replacement, without fetching upstream."""
        self.index_cache_restore = None
        shared = self.shared_chart_cache
        if not shared:
            return
        start = asyncio.get_running_loop().time()
        now = datetime.now(MARKET_TIMEZONE)
        wanted = {}
        for code, _ in MARKET_INDICES.values():
            reference = _closed_index(self.latest_snapshot, code, now)
            if reference:
                key = self._close_key(code, reference)
                wanted[self._shared_chart_key(key)] = (code, reference, key)
        values = await shared.startup_charts(list(wanted))
        hits = 0
        for remote, payload in values.items():
            code, reference, key = wanted[remote]
            if (_closed_index(self.latest_snapshot, code, datetime.now(MARKET_TIMEZONE)) == reference
                    and _verified_index_close(payload, code, reference)):
                # A request that completed in the meantime already has a verified local result.
                self._closed_indices.setdefault(key, payload)
                hits += 1
        self.index_cache_restore = {
            "eligible": len(wanted), "verified": hits,
            "elapsed_ms": round((asyncio.get_running_loop().time() - start) * 1000),
        }

    async def get_kline_data(
        self,
        code: str,
        period: str = "day",
        limit: int = 60,
        is_index: bool = False,
        fallback_name: Optional[str] = None,
        fallback_prev_close: Optional[float] = None,
    ) -> dict[str, Any]:
        """
        Unified server-side K-line & Intraday data service (with TTLCache).
        In `live_feed` mode pulls Fuyao/EastMoney/Tencent daily bars and
        EastMoney/Tencent minute bars;
        unavailable charts are explicitly MISSING.
        """
        c_norm = normalize_stock_code(code)
        scenario = self.scenario
        cache = self._kline_cache if period == "day" else self._intraday_cache
        cache_code = code.strip().upper() if period == "day" else c_norm
        now = datetime.now(MARKET_TIMEZONE)
        # The provider returns a full intraday tape regardless of the daily candle limit.
        length = limit if period == "day" else "full"
        cache_key = f"{scenario}:{now.date()}:{cache_code}:{period}:{length}:{is_index}"
        reference = _closed_index(self.latest_snapshot, c_norm, now) if is_index and period == "intraday" else None
        if reference:
            cache = self._closed_indices
            cache_key = self._close_key(c_norm, reference)
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

        lock_key = (asyncio.get_running_loop(), cache_key)
        # Waiters hold the lock alive until the last request finishes.
        lock = self._kline_locks.setdefault(lock_key, asyncio.Lock())
        async with lock:
            cached = cache.get(cache_key)
            if cached is not None:
                return cached
            shared = self.shared_chart_cache
            shared_key = self._shared_chart_key(cache_key)
            if shared is not None:
                cached = await shared.get(shared_key)
                if cached is not None:
                    if reference is None:
                        return cached
                    if _verified_index_close(cached, c_norm, reference):
                        cache[cache_key] = cached
                        return cached
            if cache_key not in self._upstream_chart_misses:
                payload = await self._fetch_live_kline(code, c_norm, period, limit, is_index)
                if payload is not None:
                    # An incomplete response may be shown with its timestamp but must not
                    # shadow a complete close or persist until the next auction.
                    if reference and not _verified_index_close(payload, c_norm, reference):
                        return payload
                    cache[cache_key] = payload
                    if shared is not None:
                        await shared.set(shared_key, payload, int(cache.ttl))
                    return payload
                self._upstream_chart_misses[cache_key] = True

        return {
            "code": c_norm, "name": fallback_name or c_norm, "period": period, "source": "missing",
            "status": "MISSING", "prev_close": None, "limit_up_price": None, "bars": [], "intraday": [],
        }

    async def _fetch_live_kline(
        self, code: str, c_norm: str, period: str, limit: int, is_index: bool
    ) -> dict[str, Any] | None:
        async with httpx.AsyncClient(verify=provider_tls(), follow_redirects=True) as client:
            if period == "intraday":
                res = await fetch_intraday_minute_bars(client, c_norm, is_index=is_index)
                if res:
                    pc = res["prev_close"]
                    lu = float(calc_limit_up_price(pc)) if (not is_index and pc) else None
                    return {
                        "code": c_norm,
                        "name": res["name"],
                        "period": "intraday",
                        "source": res["source"],
                        "status": "OK",
                        "prev_close": pc,
                        "limit_up_price": lu,
                        "bars": [],
                        "intraday": res["intraday"],
                        "trade_date": res.get("trade_date"),
                    }
            else:
                res = await self._fuyao.daily_kline(client, code, count=limit, is_index=is_index)
                if res is None:
                    res = await fetch_daily_kline_bars(client, c_norm, count=limit, is_index=is_index)
                if res:
                    bars = res["bars"]
                    pc = bars[-2]["close"] if len(bars) >= 2 else None
                    lu = float(calc_limit_up_price(pc)) if (not is_index and pc) else None
                    return {
                        "code": c_norm,
                        "name": res["name"],
                        "period": "day",
                        "source": res["source"],
                        "status": "OK",
                        "prev_close": pc,
                        "limit_up_price": lu,
                        "bars": bars,
                        "trade_date": bars[-1]["date"],
                        "intraday": [],
                    }
        return None

    def build_watchlist_live_tick(
        self,
        stock_code: str,
        stock_name: str,
        prev_close: Decimal,
        float_cap_yi: float,
        sector: str,
        trigger_mode: str,
        is_active: bool,
        index_in_list: int = 0,
    ) -> tuple[StockOrderbookTick, dict[str, Any]] | None:
        """
        Return (StockOrderbookTick, extra_orderbook_payload).
        In `live_feed` mode uses real Tencent/EastMoney/Sina L5 orderbook + OrderbookStateTracker.
        """
        code_norm = normalize_stock_code(stock_code)
        if code_norm in self.live_orderbooks and self.live_orderbooks[code_norm].quote_at:
            ob = self.live_orderbooks[code_norm]
            if ob.turnover_pct is None or ob.turnover_pct < 0 or not (ob.reported_prev_close and ob.vwap > 0):
                return None
            meta = self.live_orderbook_meta.get(code_norm, {})
            lu_price = calc_limit_up_price(ob.prev_close)
            tick = StockOrderbookTick(
                stock_code=ob.stock_code,
                stock_name=ob.stock_name or stock_name,
                prev_close=ob.prev_close,
                limit_up_price=lu_price,
                current_price=ob.current_price,
                pct_change=ob.pct_change,
                vwap=ob.vwap,
                turnover_pct=ob.turnover_pct,
                ask1_amount_wan=ob.ask1_amount_wan,
                ask1_decay_3s_pct=meta.get("ask1_decay_3s_pct", 0.0),
                ask1_to_5_total_wan=ob.ask1_to_5_total_wan,
                seal_amount_wan=meta.get("seal_amount_wan", ob.seal_amount_wan),
                float_cap_yi=ob.reported_float_cap_yi or float_cap_yi,
                sealed_seconds=meta.get("sealed_seconds", 0),
                broken_count=meta.get("broken_count", 0),
                max_pullback_after_break_pct=meta.get("max_pullback_after_break_pct", 0.0),
                first_touch_time=meta.get("first_touch_time"),
                sector=sector,
                sector_limit_up_count=next((row.get("limit_up_count") for row in self.latest_snapshot.sectors
                                            if sector and row.get("name") == sector), None),
                trigger_mode=trigger_mode,
                is_in_active_watchlist=is_active,
            )
            extra = {
                "bids": [asdict(b) for b in ob.bids],
                "asks": [asdict(a) for a in ob.asks],
                "orderbook_source": ob.source,
                "quote_time": ob.quote_at.replace(tzinfo=MARKET_TIMEZONE).isoformat() if ob.quote_at else None,
            }
            return tick, extra

        return None

    def get_position_live_price(
        self, stock_code: str, prev_close: Decimal, was_sealed_yesterday: bool
    ) -> dict[str, Any] | None:
        code_norm = normalize_stock_code(stock_code)
        if code_norm in self.live_orderbooks and self.live_orderbooks[code_norm].quote_at:
            ob = self.live_orderbooks[code_norm]
            lu = calc_limit_up_price(ob.prev_close)
            return {
                "prev_close": ob.prev_close,
                "open_price": ob.open_price,
                "current_price": ob.current_price,
                "vwap": ob.vwap,
                "limit_up_price": lu,
                "exact_limit_up_pct": calc_exact_limit_up_pct(ob.prev_close),
                "source": ob.source,
            }

        return None
