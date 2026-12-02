from __future__ import annotations

import asyncio
import logging
import math
import random
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Optional
from weakref import WeakValueDictionary
from zoneinfo import ZoneInfo

from cachetools import TTLCache
import httpx

from app.engine.calculator import (
    calc_emotion_temperature,
    calc_exact_limit_up_pct,
    calc_limit_up_price,
    to_decimal,
)
from app.engine.rules import MarketRiskEvaluation, RuleEngine, StockOrderbookTick
from app.engine.position_tracking import EXIT_START
from app.services.adapters import (
    LiveOrderbookSnapshot,
    OrderbookLevel,
    OrderbookStateTracker,
    UpstreamCircuitBreaker,
    _enrich_kline_indicators,
    fetch_daily_kline_bars,
    fetch_eastmoney_indices_and_breadth,
    fetch_eastmoney_orderbook_single,
    fetch_intraday_minute_bars,
    fetch_live_pools_bundle,
    fetch_market_breadth_xuangubao,
    fetch_sina_orderbooks_batch,
    fetch_tencent_indices_and_turnover,
    fetch_tencent_orderbooks_batch,
    normalize_stock_code,
)
from app.services.chart_cache import SharedChartCache
from app.services.fuyao import AUCTION_END, AuctionQuote, FuyaoMarketData

logger = logging.getLogger(__name__)
MARKET_TIMEZONE = ZoneInfo("Asia/Shanghai")

# 交易时段轮询档位（源站限流防护：东财公开接口无明文限额，盘后空转是 502 主因之一）
# fast: 盘中 09:15-15:05，高频轮询；slow: 收盘后/盘前，每 5 分钟刷新一次收盘定稿；
# off: 周六日，全停（快照保持上一个交易日收盘定稿）。
MARKET_OPEN = time(9, 15)
MARKET_CLOSE = time(15, 5)
OFFHOURS_REFRESH_SECONDS = 300
POOLS_CACHE_KEY = "zhunban:pools_bundle:v1"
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
# 涨跌家数缓存键（按交易日分键，避免跨日串值）：收盘后选股宝宽度接口
# 时有时无，取到就存，取不到时用当日缓存值兜底，避免情绪温度直接归零。
# （Portainer 轮询自动部署冒烟测试 2026-11-30；探测 3：Source interval 已开，确认轮询生效）
BREADTH_CACHE_KEY = "zhunban:breadth:v1"


def poll_mode_for(now: datetime) -> str:
    """返回当前时刻的轮询档位：fast | slow | off。`now` 须带 Asia/Shanghai 时区。"""
    if now.weekday() >= 5:
        return "off"
    t = now.time()
    if MARKET_OPEN <= t < MARKET_CLOSE:
        return "fast"
    return "slow"


def is_current_position_quote(book: LiveOrderbookSnapshot | None, now: datetime) -> bool:
    return (
        book is not None and book.quote_at is not None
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
    data_source: str  # eastmoney_live / tencent_fallback / fuyao_index / simulated_replay / missing
    data_source_label: str
    is_snapshot_delayed: bool
    scenario: str
    pools_source: str | None = None

    # 1. 顶部指数区
    indices: list[IndexQuote] = field(default_factory=list)
    # 2. 量能区 (万亿元, 沪深两市不含北交所)
    turnover_trillion: Optional[float] = None
    # 3. 情绪仪表盘
    emotion_temp: Optional[float] = None
    # 4. 市场宽度区
    up_count: Optional[int] = None
    down_count: Optional[int] = None
    flat_count: Optional[int] = None
    limit_up_count: Optional[int] = None
    limit_down_count: Optional[int] = None
    broken_board_count: Optional[int] = None
    seal_rate: Optional[float] = None
    broken_rate: Optional[float] = None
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


def evaluate_snapshot_risk(
    rule_engine: RuleEngine, snapshot: MarketOverviewSnapshot, now: datetime,
) -> MarketRiskEvaluation:
    if snapshot.scenario == "live_feed" and snapshot.trade_date != now.date().isoformat():
        return rule_engine.evaluate_market_p0(None, None, None, None)
    return rule_engine.evaluate_market_p0(
        snapshot.broken_rate, snapshot.limit_down_count,
        snapshot.yesterday_lu_big_loss_ratio, snapshot.emotion_temp,
    )


def _can_cache_pools(pools: dict[str, Any] | None, now: datetime) -> bool:
    if pools is None or not _is_complete_pools_bundle(pools):
        return False
    trade_date = pools.get("trade_date")
    today = now.date().isoformat()
    return isinstance(trade_date, str) and (
        trade_date < today if now.time() < AUCTION_END else trade_date == today
    )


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
        self.scenario: str = "live_feed"  # live_feed | launch_window | climax_p0_veto | ebb_nuclear | data_missing
        self.em_breaker = UpstreamCircuitBreaker(fail_threshold=3, open_seconds=60.0)
        self.orderbook_tracker = OrderbookStateTracker()
        self._fuyao = FuyaoMarketData()
        self.shared_chart_cache: SharedChartCache | None = None
        self._tick_counter: int = 0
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
        self._fuyao_pools_cache: TTLCache[tuple[date, bool], dict[str, Any]] = TTLCache(maxsize=2, ttl=30)
        self.last_snapshot_at: datetime | None = None
        self._kline_cache: TTLCache[str, dict[str, Any]] = TTLCache(maxsize=128, ttl=120)
        self._intraday_cache: TTLCache[str, dict[str, Any]] = TTLCache(maxsize=128, ttl=20)
        self._upstream_chart_misses: TTLCache[str, bool] = TTLCache(maxsize=128, ttl=2)
        self.latest_snapshot: MarketOverviewSnapshot = self._build_scenario_snapshot("data_missing")
        self.latest_snapshot.scenario = "live_feed"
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
        if time(9, 15) <= t <= time(15, 0):
            return "盘中实时"
        if t >= time(15, 35):
            return "收盘定稿"
        return "非今日快照"

    def _build_intraday_series(self, base_price: float, drift_pct: float) -> list[dict[str, Any]]:
        today = date.today()
        start_dt = datetime.combine(today, time(9, 30))
        points: list[dict[str, Any]] = []
        price = base_price
        rng = random.Random(int(today.strftime("%Y%m%d")) + int(drift_pct * 100))
        steps = 80
        cum_pv = 0.0
        for i in range(steps):
            dt = start_dt + timedelta(minutes=i)
            ts = int(dt.timestamp())
            step_drift = (base_price * (drift_pct / 100.0)) / steps
            noise = rng.uniform(-base_price * 0.0012, base_price * 0.0012)
            wave = math.sin(i / 8.0) * base_price * 0.0018
            price = round(price + step_drift + noise + wave * 0.08, 2)
            cum_pv += price
            vwap = round(cum_pv / (i + 1), 2)
            vol = round(rng.uniform(1200, 9600) * (1.5 if i < 15 else 1.0), 0)
            points.append(
                {
                    "time": ts,
                    "label": dt.strftime("%H:%M"),
                    "value": price,
                    "price": price,
                    "vwap": vwap,
                    "volume": vol,
                }
            )
        return points

    def _build_scenario_snapshot(self, scenario: str) -> MarketOverviewSnapshot:
        now = datetime.now(MARKET_TIMEZONE)
        now_str = now.strftime("%H:%M:%S")
        today_str = now.date().isoformat()
        jitter = (self._tick_counter % 5 - 2) * 0.04

        if scenario == "data_missing":
            risk_eval = self.rule_engine.evaluate_market_p0(None, None, None, None)
            return MarketOverviewSnapshot(
                trade_date=today_str,
                updated_at=now_str,
                freshness_tag="盘中实时",
                data_source="missing",
                data_source_label="主备行情源均不可用（数据缺失）",
                is_snapshot_delayed=True,
                scenario=scenario,
                indices=[
                    IndexQuote("000001", "上证指数", None, None, None, "MISSING"),
                    IndexQuote("399001", "深证成指", None, None, None, "MISSING"),
                    IndexQuote("399006", "创业板指", None, None, None, "MISSING"),
                ],
                turnover_trillion=None,
                emotion_temp=None,
                up_count=None,
                down_count=None,
                flat_count=None,
                limit_up_count=None,
                limit_down_count=None,
                broken_board_count=None,
                seal_rate=None,
                broken_rate=None,
                yesterday_lu_avg_pct=None,
                yesterday_lu_big_loss_ratio=None,
                max_streak=None,
                streak_2plus_count=None,
                top_sector=None,
                top_sector_count=None,
                big_loss_count=None,
                risk=asdict(risk_eval),
                ladder=[],
                sectors=[],
                intraday_series=[],
            )

        if scenario == "climax_p0_veto":
            limit_up = 45
            broken = 63
            seal_rate = round((limit_up / (limit_up + broken)) * 100.0, 1)
            broken_rate = round(100.0 - seal_rate, 1)
            limit_down = 9
            big_loss = 21
            up_count = 3420
            down_count = 1580
            ylu_big_loss_ratio = 28.4
            temp = 87.0
            risk_eval = self.rule_engine.evaluate_market_p0(
                broken_rate=broken_rate,
                limit_down_count=limit_down,
                yesterday_lu_big_loss_ratio=ylu_big_loss_ratio,
                emotion_temp=temp,
            )
            return MarketOverviewSnapshot(
                trade_date=today_str,
                updated_at=now_str,
                freshness_tag="盘中实时",
                data_source="eastmoney_live",
                data_source_label="东方财富实时（演练：高潮分歧P0熔断）",
                is_snapshot_delayed=True,
                scenario=scenario,
                indices=[
                    IndexQuote("000001", "上证指数", round(3392.45 + jitter, 2), round(0.84 + jitter * 0.1, 2), 28.26),
                    IndexQuote("399001", "深证成指", round(10812.30 + jitter, 2), round(1.12 + jitter * 0.1, 2), 119.75),
                    IndexQuote("399006", "创业板指", round(2265.18 + jitter, 2), round(1.45 + jitter * 0.1, 2), 32.38),
                ],
                turnover_trillion=1.86,
                emotion_temp=temp,
                up_count=up_count,
                down_count=down_count,
                flat_count=112,
                limit_up_count=limit_up,
                limit_down_count=limit_down,
                broken_board_count=broken,
                seal_rate=seal_rate,
                broken_rate=broken_rate,
                yesterday_lu_avg_pct=1.82,
                yesterday_lu_big_loss_ratio=ylu_big_loss_ratio,
                max_streak=6,
                streak_2plus_count=16,
                top_sector="AI算力",
                top_sector_count=11,
                big_loss_count=big_loss,
                risk=asdict(risk_eval),
                ladder=[
                    {"streak": 6, "stocks": [{"code": "002261", "name": "拓维信息", "sector": "AI算力"}]},
                    {"streak": 4, "stocks": [{"code": "600410", "name": "华胜天成", "sector": "AI算力"}, {"code": "000603", "name": "盛达资源", "sector": "有色金属"}]},
                    {"streak": 3, "stocks": [{"code": "002195", "name": "岩山科技", "sector": "AI应用"}, {"code": "603019", "name": "中科曙光", "sector": "AI算力"}]},
                    {"streak": 2, "stocks": [{"code": "000977", "name": "浪潮信息", "sector": "AI算力"}, {"code": "600536", "name": "中国软件", "sector": "信创"}]},
                ],
                sectors=[
                    {"name": "AI算力", "limit_up_count": 11, "avg_pct": 4.26},
                    {"name": "有色金属", "limit_up_count": 8, "avg_pct": 3.18},
                    {"name": "人形机器人", "limit_up_count": 6, "avg_pct": 2.41},
                    {"name": "低空经济", "limit_up_count": 5, "avg_pct": 1.95},
                ],
                intraday_series=self._build_intraday_series(3364.19, 0.84),
            )

        if scenario == "ebb_nuclear":
            limit_up = 22
            broken = 29
            seal_rate = round((limit_up / (limit_up + broken)) * 100.0, 1)
            broken_rate = round(100.0 - seal_rate, 1)
            limit_down = 18
            big_loss = 34
            up_count = 980
            down_count = 4010
            ylu_big_loss_ratio = 42.5
            temp = calc_emotion_temperature(up_count, down_count, seal_rate, 3, 4, -2.6, limit_down, big_loss)
            risk_eval = self.rule_engine.evaluate_market_p0(
                broken_rate=broken_rate,
                limit_down_count=limit_down,
                yesterday_lu_big_loss_ratio=ylu_big_loss_ratio,
                emotion_temp=temp,
            )
            return MarketOverviewSnapshot(
                trade_date=today_str,
                updated_at=now_str,
                freshness_tag="盘中实时",
                data_source="tencent_fallback",
                data_source_label="腾讯备源快照（演练：退潮核按钮）",
                is_snapshot_delayed=True,
                scenario=scenario,
                indices=[
                    IndexQuote("000001", "上证指数", round(3258.12 + jitter, 2), round(-1.62 + jitter * 0.1, 2), -53.65),
                    IndexQuote("399001", "深证成指", round(10218.40 + jitter, 2), round(-2.14 + jitter * 0.1, 2), -223.45),
                    IndexQuote("399006", "创业板指", round(2102.85 + jitter, 2), round(-2.68 + jitter * 0.1, 2), -57.90),
                ],
                turnover_trillion=1.24,
                emotion_temp=temp,
                up_count=up_count,
                down_count=down_count,
                flat_count=122,
                limit_up_count=limit_up,
                limit_down_count=limit_down,
                broken_board_count=broken,
                seal_rate=seal_rate,
                broken_rate=broken_rate,
                yesterday_lu_avg_pct=-2.6,
                yesterday_lu_big_loss_ratio=ylu_big_loss_ratio,
                max_streak=3,
                streak_2plus_count=4,
                top_sector="黄金概念",
                top_sector_count=4,
                big_loss_count=big_loss,
                risk=asdict(risk_eval),
                ladder=[
                    {"streak": 3, "stocks": [{"code": "600547", "name": "山东黄金", "sector": "黄金概念"}]},
                    {"streak": 2, "stocks": [{"code": "002155", "name": "湖南黄金", "sector": "黄金概念"}]},
                ],
                sectors=[
                    {"name": "黄金概念", "limit_up_count": 4, "avg_pct": 2.12},
                    {"name": "电力", "limit_up_count": 3, "avg_pct": 0.85},
                ],
                intraday_series=self._build_intraday_series(3311.77, -1.62),
            )

        # Default: launch_window
        limit_up = 64
        broken = 20
        seal_rate = round((limit_up / (limit_up + broken)) * 100.0, 1)
        broken_rate = round(100.0 - seal_rate, 1)
        limit_down = 3
        big_loss = 6
        up_count = 3680
        down_count = 1320
        ylu_big_loss_ratio = 8.5
        temp = calc_emotion_temperature(up_count, down_count, seal_rate, 5, 14, 2.85, limit_down, big_loss)
        risk_eval = self.rule_engine.evaluate_market_p0(
            broken_rate=broken_rate,
            limit_down_count=limit_down,
            yesterday_lu_big_loss_ratio=ylu_big_loss_ratio,
            emotion_temp=temp,
        )
        return MarketOverviewSnapshot(
            trade_date=today_str,
            updated_at=now_str,
            freshness_tag="盘中实时",
            data_source="eastmoney_live",
            data_source_label="演练快照（启动发酵）",
            is_snapshot_delayed=True,
            scenario=scenario,
            indices=[
                IndexQuote("000001", "上证指数", round(3356.82 + jitter, 2), round(0.76 + jitter * 0.08, 2), 25.32),
                IndexQuote("399001", "深证成指", round(10684.55 + jitter, 2), round(1.18 + jitter * 0.08, 2), 124.60),
                IndexQuote("399006", "创业板指", round(2238.40 + jitter, 2), round(1.52 + jitter * 0.08, 2), 33.51),
            ],
            turnover_trillion=1.58,
            emotion_temp=temp,
            up_count=up_count,
            down_count=down_count,
            flat_count=115,
            limit_up_count=limit_up,
            limit_down_count=limit_down,
            broken_board_count=broken,
            seal_rate=seal_rate,
            broken_rate=broken_rate,
            yesterday_lu_avg_pct=2.85,
            yesterday_lu_big_loss_ratio=ylu_big_loss_ratio,
            max_streak=5,
            streak_2plus_count=14,
            top_sector="人形机器人",
            top_sector_count=13,
            big_loss_count=big_loss,
            risk=asdict(risk_eval),
            ladder=[
                {"streak": 5, "stocks": [{"code": "002472", "name": "双环传动", "sector": "人形机器人"}]},
                {"streak": 4, "stocks": [{"code": "603728", "name": "鸣志电器", "sector": "人形机器人"}]},
                {"streak": 3, "stocks": [{"code": "000603", "name": "盛达资源", "sector": "有色金属"}, {"code": "002896", "name": "中大力德", "sector": "人形机器人"}]},
                {"streak": 2, "stocks": [{"code": "601100", "name": "恒立液压", "sector": "人形机器人"}, {"code": "002261", "name": "拓维信息", "sector": "AI算力"}, {"code": "600580", "name": "卧龙电驱", "sector": "人形机器人"}]},
            ],
            sectors=[
                {"name": "人形机器人", "limit_up_count": 13, "avg_pct": 4.82},
                {"name": "AI算力", "limit_up_count": 9, "avg_pct": 3.65},
                {"name": "有色金属", "limit_up_count": 7, "avg_pct": 2.94},
                {"name": "低空经济", "limit_up_count": 5, "avg_pct": 2.31},
            ],
            intraday_series=self._build_intraday_series(3331.50, 0.76),
        )

    async def _fetch_indices_and_breadth(
        self, client: httpx.AsyncClient, shared: SharedChartCache | None
    ) -> tuple[dict[str, Any] | None, dict[str, int] | None]:
        cache_key = f"{INDICES_CACHE_KEY}:fuyao" if self._fuyao.enabled else INDICES_CACHE_KEY
        idx_payload: Optional[dict[str, Any]] = None
        if shared is not None:
            idx_payload = await shared.get_json(cache_key)
        if idx_payload is None:
            idx_payload = await self._fuyao.index_snapshot(client)
            if idx_payload is None and self.em_breaker.allow_request():
                idx_payload = await fetch_eastmoney_indices_and_breadth(client)
                if idx_payload:
                    self.em_breaker.record_success()
                else:
                    self.em_breaker.record_failure()

            if idx_payload is None:
                idx_payload = await fetch_tencent_indices_and_turnover(client)

            if idx_payload is not None and shared is not None:
                await shared.set_json(cache_key, idx_payload, 5)

        breadth = None
        if idx_payload is None or idx_payload.get("up_count") is None or idx_payload.get("down_count") is None:
            breadth = await fetch_market_breadth_xuangubao(client)
            if breadth is None and (idx_payload or {}).get("source") == "fuyao_index" and self.em_breaker.allow_request():
                breadth = await fetch_eastmoney_indices_and_breadth(client)
                if breadth:
                    self.em_breaker.record_success()
                else:
                    self.em_breaker.record_failure()
        return idx_payload, breadth

    async def _fetch_preferred_pools(self, client: httpx.AsyncClient, now: datetime) -> dict[str, Any] | None:
        if not self._fuyao.enabled:
            return await fetch_live_pools_bundle(client)
        key = (now.date(), now.time() >= AUCTION_END)
        preferred = self._fuyao_pools_cache.get(key)
        if preferred is not None:
            return preferred
        preferred = await self._fuyao.limit_pools(client, now)
        if _is_complete_pools_bundle(preferred):
            self._fuyao_pools_cache[key] = preferred
            return preferred
        fallback = await fetch_live_pools_bundle(client)
        return max(
            (bundle for bundle in (preferred, fallback) if bundle is not None),
            key=lambda bundle: (bundle["trade_date"], _is_complete_pools_bundle(bundle)),
            default=None,
        )

    async def refresh_market_snapshot(self) -> MarketOverviewSnapshot:
        """
        Single-flight market refresh.
        In `live_feed` mode: queries real EastMoney/Tencent/Xuangubao APIs concurrently
        with 3-strike circuit breaker and strict MISSING sentinels (no zero-fill).
        """
        async with self._get_lock('main'):
            self._tick_counter += 1
            if self.scenario != "live_feed":
                self.latest_snapshot = self._build_scenario_snapshot(self.scenario)
                return self.latest_snapshot

            now_dt = datetime.now(MARKET_TIMEZONE)
            shared = self.shared_chart_cache
            pools_key = f"{POOLS_CACHE_KEY}:fuyao" if self._fuyao.enabled else POOLS_CACHE_KEY
            async with httpx.AsyncClient(follow_redirects=True) as client:
                # 2. ZT/ZB/DT pools：收盘后池子冻结，先用进程内缓存，再用 Redis
                # 共享缓存（盘中 30 秒 / 收盘后 1 小时），都 miss 才打东财。
                # Redis 里不完整的池子视为 miss：现拉一次，拉到完整的再写回覆盖坏键。
                pools: Optional[dict[str, Any]] = None
                pools_from_redis = False
                if (
                    self._pools_cache is not None
                    and self._pools_cache_date == now_dt.date()
                    and now_dt.time() >= MARKET_CLOSE
                    and _can_cache_pools(self._pools_cache, now_dt)
                    and (not self._fuyao.enabled or self._pools_cache.get("source") == "fuyao_pools")
                ):
                    pools = self._pools_cache
                elif shared is not None:
                    cached_pools = await shared.get_json(pools_key)
                    if _can_cache_pools(cached_pools, now_dt):
                        pools = cached_pools
                        pools_from_redis = True

                # 3. Concurrently fetch pools (if not cached), breadth fallback, and intraday series
                pools_task = asyncio.sleep(0, result=pools) if pools is not None else self._fetch_preferred_pools(client, now_dt)
                (idx_payload, breadth_fallback), pools, chart = await asyncio.gather(
                    self._fetch_indices_and_breadth(client, shared),
                    pools_task,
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

            if self.scenario != "live_feed":
                return self.latest_snapshot

            if idx_payload is None and pools is None:
                snap = self._build_scenario_snapshot("data_missing")
                snap.scenario = "live_feed"
                self.latest_snapshot = snap
                self._pool_by_code = {}
                self.last_snapshot_at = datetime.now(MARKET_TIMEZONE)
                return snap

            now_str = datetime.now(MARKET_TIMEZONE).strftime("%H:%M:%S")
            trade_date_str = (pools or {}).get("trade_date") or now_dt.date().isoformat()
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

            up_count = (idx_payload or {}).get("up_count")
            down_count = (idx_payload or {}).get("down_count")
            flat_count = (idx_payload or {}).get("flat_count")
            if (up_count is None or down_count is None) and isinstance(breadth_fallback, dict):
                up_count = breadth_fallback.get("up_count")
                down_count = breadth_fallback.get("down_count")
                flat_count = breadth_fallback.get("flat_count")
            if not is_today:
                up_count = down_count = flat_count = None

            # 宽度兜底：取到了就写 Redis（盘中 5 分钟 TTL，收盘后 12 小时——
            # 收盘值是当日定稿，整晚复用都有效）；取不到且当日有缓存就用缓存值。
            breadth_key = f"{BREADTH_CACHE_KEY}:{trade_date_str}"
            if up_count is not None and down_count is not None:
                if shared is not None:
                    breadth_ttl = 43200 if now_dt.time() >= MARKET_CLOSE else 300
                    await shared.set_json(
                        breadth_key,
                        {"up_count": up_count, "down_count": down_count, "flat_count": flat_count},
                        breadth_ttl,
                    )
            elif shared is not None:
                cached_breadth = await shared.get_json(breadth_key)
                if isinstance(cached_breadth, dict):
                    if up_count is None:
                        up_count = cached_breadth.get("up_count")
                    if down_count is None:
                        down_count = cached_breadth.get("down_count")
                    if flat_count is None:
                        flat_count = cached_breadth.get("flat_count")
                    logger.debug("Breadth fallback to Redis cache for %s", trade_date_str)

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
                labels.append("扶摇涨跌停池" if pool_source == "fuyao_pools" else "东财涨跌停池")

            series = []
            if chart:
                try:
                    series_date = date.fromisoformat(str(chart["trade_date"]))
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
                freshness_tag=self._get_freshness_tag(trade_date_str),
                data_source=index_source or pool_source or "missing",
                data_source_label="实盘·" + "+".join(labels),
                is_snapshot_delayed=not is_today or pools is None,
                scenario="live_feed",
                pools_source=pool_source,
                indices=indices,
                turnover_trillion=(idx_payload or {}).get("turnover_trillion"),
                emotion_temp=emotion_temp,
                up_count=up_count,
                down_count=down_count,
                flat_count=flat_count,
                limit_up_count=limit_up_count,
                limit_down_count=limit_down_count,
                broken_board_count=broken_board_count,
                seal_rate=seal_rate,
                broken_rate=broken_rate,
                yesterday_lu_avg_pct=ylu_avg,
                yesterday_lu_big_loss_ratio=ylu_big_loss_ratio,
                max_streak=max_streak,
                streak_2plus_count=streak_2plus,
                top_sector=(pools or {}).get("top_sector"),
                top_sector_count=(pools or {}).get("top_sector_count"),
                top_sector_source="口径：扶摇行业" if pool_source == "fuyao_pools" else "口径：东方财富行业/概念",
                big_loss_count=big_loss_count,
                ladder=(pools or {}).get("ladder", []),
                sectors=(pools or {}).get("sectors", []),
                intraday_series=series,
                intraday_source=chart["source"] if series else None,
                intraday_prev_close=chart["prev_close"] if series else None,
            )
            self.latest_snapshot.risk = asdict(evaluate_snapshot_risk(self.rule_engine, self.latest_snapshot, now_dt))
            self.last_snapshot_at = datetime.now(MARKET_TIMEZONE)
            return self.latest_snapshot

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
            if quote_filter is not None and not quote_filter(book):
                return False
            if auction_date is None:
                return True
            return (
                book.quote_at is not None
                and book.quote_at.date() == auction_date
                and book.quote_at.time() >= time(9, 25)
                and book.reported_open_price is not None
                and book.reported_open_price.is_finite()
                and book.reported_open_price > 0
            )

        async with self._get_lock('ob'):
            fetched: dict[str, LiveOrderbookSnapshot] = {}
            async with httpx.AsyncClient(follow_redirects=True) as client:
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

            for code, ob in fetched.items():
                self.live_orderbooks[code] = ob
                self.live_orderbook_meta[code] = self.orderbook_tracker.update(
                    ob, pool_meta=self._pool_by_code.get(code)
                )

            return fetched

    async def fetch_final_auction_quotes(self, codes: list[str]) -> dict[str, AuctionQuote]:
        async with httpx.AsyncClient() as client:
            return await self._fuyao.auction_quotes(client, codes)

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
            "float_cap_yi": ob.float_cap_yi,
            "vol_ratio": ob.vol_ratio,
            "bids": [asdict(b) for b in ob.bids],
            "asks": [asdict(a) for a in ob.asks],
            "source": ob.source,
            "quote_time": ob.quote_time,
        }

    def _build_demo_daily_bars(
        self, code: str, base_close: float, count: int = 60, drift_bias: float = 0.0015
    ) -> list[dict[str, Any]]:
        """Deterministic OHLCV daily K-line bars for simulated demo scenarios."""
        rng = random.Random(f"kline:{code}:{self.scenario}")
        today = date.today()
        trading_days: list[date] = []
        cursor = today
        while len(trading_days) < count:
            if cursor.weekday() < 5:
                trading_days.append(cursor)
            cursor -= timedelta(days=1)
        trading_days.reverse()

        closes_rev = [base_close]
        for _ in range(count - 1):
            prev = closes_rev[-1] / (1.0 + rng.uniform(-0.025, 0.028) + drift_bias)
            closes_rev.append(max(1.0, prev))
        closes = list(reversed(closes_rev))

        bars: list[dict[str, Any]] = []
        for idx, d in enumerate(trading_days):
            c = round(closes[idx], 2)
            prev_c = closes[idx - 1] if idx > 0 else c * 0.99
            o = round(prev_c * (1.0 + rng.uniform(-0.014, 0.014)), 2)
            hi = round(max(o, c) * (1.0 + rng.uniform(0.002, 0.024)), 2)
            lo = round(min(o, c) * (1.0 - rng.uniform(0.002, 0.022)), 2)
            vol = round(rng.uniform(180000, 820000) * (1.4 if abs(c - o) / max(0.01, o) > 0.03 else 1.0), 0)
            bars.append(
                {
                    "date": d.isoformat(),
                    "open": o,
                    "close": c,
                    "high": hi,
                    "low": lo,
                    "volume": vol,
                }
            )
        return _enrich_kline_indicators(bars)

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
        in `data_missing` returns MISSING status (no zero-fill).
        """
        c_norm = normalize_stock_code(code)
        scenario = self.scenario
        if scenario == "data_missing":
            return {
                "code": c_norm,
                "name": fallback_name or c_norm,
                "period": period,
                "source": "missing",
                "status": "MISSING",
                "prev_close": None,
                "limit_up_price": None,
                "bars": [],
                "intraday": [],
            }

        cache = self._kline_cache if period == "day" else self._intraday_cache
        cache_code = code.strip().upper() if period == "day" else c_norm
        market_date = datetime.now(MARKET_TIMEZONE).date()
        cache_key = f"{scenario}:{market_date}:{cache_code}:{period}:{limit}:{is_index}"
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

        if scenario == "live_feed":
            lock_key = (asyncio.get_running_loop(), cache_key)
            # Waiters hold the lock alive until the last request finishes.
            lock = self._kline_locks.setdefault(lock_key, asyncio.Lock())
            async with lock:
                cached = cache.get(cache_key)
                if cached is not None:
                    return cached
                shared = self.shared_chart_cache
                shared_key = f"zhunban:kline:v1:{self._fuyao.enabled}:{cache_key}"
                if shared is not None:
                    cached = await shared.get(shared_key)
                    if cached is not None:
                        return cached
                if cache_key not in self._upstream_chart_misses:
                    payload = await self._fetch_live_kline(code, c_norm, period, limit, is_index)
                    if payload is not None:
                        cache[cache_key] = payload
                        if shared is not None:
                            await shared.set(shared_key, payload, int(cache.ttl))
                        return payload
                    self._upstream_chart_misses[cache_key] = True

        # Scenario-aligned server-provided series for simulated/offline modes
        idx_map = {q.code: q for q in self.latest_snapshot.indices}
        if is_index and c_norm in idx_map and idx_map[c_norm].price is not None:
            base_price = float(idx_map[c_norm].price or 3350.0)
            pct = float(idx_map[c_norm].pct_change or 0.7)
            name = idx_map[c_norm].name
        else:
            base_price = float(fallback_prev_close or 15.0)
            pct = 4.5 if scenario != "ebb_nuclear" else -2.2
            name = fallback_name or c_norm

        lu_price = float(calc_limit_up_price(base_price)) if not is_index else None
        if period == "intraday":
            prev_c = round(base_price / (1.0 + pct / 100.0), 2) if is_index else base_price
            pts = self._build_intraday_series(prev_c, pct)
            intraday_pts = [
                {
                    "time": pt["label"],
                    "price": pt["price"],
                    "vwap": pt["vwap"],
                    "volume": pt["volume"],
                }
                for pt in pts
            ]
            payload = {
                "code": c_norm,
                "name": name,
                "period": "intraday",
                "source": "server_snapshot",
                "status": "OK",
                "prev_close": prev_c,
                "limit_up_price": lu_price,
                "bars": [],
                "intraday": intraday_pts,
            }
            if scenario != "live_feed":
                cache[cache_key] = payload
            return payload

        drift = -0.002 if scenario == "ebb_nuclear" else 0.0018
        bars = self._build_demo_daily_bars(c_norm, base_price, count=limit, drift_bias=drift)
        payload = {
            "code": c_norm,
            "name": name,
            "period": "day",
            "source": "server_snapshot",
            "status": "OK",
            "prev_close": bars[-2]["close"] if len(bars) >= 2 else base_price,
            "limit_up_price": lu_price,
            "bars": bars,
            "intraday": [],
        }
        if scenario != "live_feed":
            cache[cache_key] = payload
        return payload

    async def _fetch_live_kline(
        self, code: str, c_norm: str, period: str, limit: int, is_index: bool
    ) -> dict[str, Any] | None:
        async with httpx.AsyncClient(follow_redirects=True) as client:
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
                    }
            else:
                res = await self._fuyao.daily_kline(client, code, count=limit, is_index=is_index)
                if res is None:
                    res = await fetch_daily_kline_bars(client, c_norm, count=limit, is_index=is_index)
                if res:
                    bars = res["bars"]
                    pc = bars[-2]["close"] if len(bars) >= 2 else bars[-1]["open"]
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
                        "intraday": [],
                    }
        return None

    def set_scenario(self, scenario: str) -> MarketOverviewSnapshot:
        valid = {"launch_window", "climax_p0_veto", "ebb_nuclear", "data_missing", "live_feed"}
        if scenario not in valid:
            raise ValueError(f"Unsupported scenario: {scenario}")
        self.scenario = scenario
        if scenario != "live_feed":
            self.latest_snapshot = self._build_scenario_snapshot(scenario)
        else:
            self.latest_snapshot.scenario = "live_feed"
        return self.latest_snapshot

    def _synthesize_l5_levels(
        self, cur_price: Decimal, lu_price: Decimal, seal_wan: float, ask1_wan: float
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Build clean 5-level Bid/Ask ladder for demo scenarios."""
        cp = float(cur_price)
        bids: list[dict[str, Any]] = []
        asks: list[dict[str, Any]] = []
        if cur_price >= lu_price and seal_wan > 0:
            for i in range(5):
                p = round(cp - i * 0.01, 2)
                amt = round(seal_wan if i == 0 else max(80.0, seal_wan * (0.14 / (i + 1))), 1)
                hands = int((amt * 10000.0) / (p * 100.0)) if p > 0 else 0
                bids.append({"price": p, "hands": hands, "amount_wan": amt})
                asks.append({"price": 0.0, "hands": 0, "amount_wan": 0.0})
        else:
            for i in range(5):
                bp = round(cp - i * 0.01, 2)
                b_amt = round(max(65.0, 260.0 - i * 35.0), 1)
                bids.append(
                    {"price": bp, "hands": int((b_amt * 10000.0) / (bp * 100.0)), "amount_wan": b_amt}
                )
                ap = round(min(float(lu_price), cp + (i + 1) * 0.01), 2)
                a_amt = round(ask1_wan if i == 0 else max(90.0, ask1_wan * (0.65 + i * 0.12)), 1)
                asks.append(
                    {"price": ap, "hands": int((a_amt * 10000.0) / (ap * 100.0)), "amount_wan": a_amt}
                )
        return bids, asks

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
    ) -> tuple[StockOrderbookTick, dict[str, Any]]:
        """
        Return (StockOrderbookTick, extra_orderbook_payload).
        In `live_feed` mode uses real Tencent/EastMoney/Sina L5 orderbook + OrderbookStateTracker.
        """
        code_norm = normalize_stock_code(stock_code)
        if self.scenario == "live_feed" and code_norm in self.live_orderbooks:
            ob = self.live_orderbooks[code_norm]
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
                float_cap_yi=ob.float_cap_yi or float_cap_yi,
                sealed_seconds=meta.get("sealed_seconds", 0),
                broken_count=meta.get("broken_count", 0),
                max_pullback_after_break_pct=meta.get("max_pullback_after_break_pct", 0.0),
                first_touch_time=meta.get("first_touch_time"),
                sector=sector,
                sector_limit_up_count=self.latest_snapshot.top_sector_count or 0,
                trigger_mode=trigger_mode,
                is_in_active_watchlist=is_active,
            )
            extra = {
                "bids": [asdict(b) for b in ob.bids],
                "asks": [asdict(a) for a in ob.asks],
                "orderbook_source": ob.source,
                "quote_time": ob.quote_time,
            }
            return tick, extra

        # Deterministic demo scenario states
        lu_price = calc_limit_up_price(prev_close)
        slot = index_in_list % 5
        wobble = Decimal(str(((self._tick_counter + index_in_list) % 3 - 1) * 0.01))

        if slot == 0:
            cur_price = lu_price
            vwap = (prev_close * Decimal("1.062")).quantize(Decimal("0.01"))
            ask1_wan = 0.0
            ask1_decay = 100.0
            ask1_5_wan = 0.0
            seal_wan = 4280.0 + (self._tick_counter % 7) * 65.0
            sealed_sec = 48 + (self._tick_counter * 2) % 90
            broken_cnt = 0
            pullback = 0.0
            turnover = 14.2
            first_touch = time(9, 42)
        elif slot == 1:
            cur_price = lu_price - Decimal("0.01")
            vwap = (prev_close * Decimal("1.055")).quantize(Decimal("0.01"))
            ask1_wan = 320.0
            ask1_decay = 68.5
            ask1_5_wan = 980.0
            seal_wan = 0.0
            sealed_sec = 0
            broken_cnt = 0
            pullback = 0.0
            turnover = 18.6
            first_touch = time(9, 54)
        elif slot == 2:
            cur_price = (prev_close * Decimal("1.0865") + wobble).quantize(Decimal("0.01"))
            if cur_price >= lu_price:
                cur_price = lu_price - Decimal("0.05")
            vwap = (prev_close * Decimal("1.048")).quantize(Decimal("0.01"))
            ask1_wan = 640.0
            ask1_decay = 22.0
            ask1_5_wan = 2460.0
            seal_wan = 0.0
            sealed_sec = 0
            broken_cnt = 0
            pullback = 0.0
            turnover = 11.8
            first_touch = None
        elif slot == 3:
            cur_price = lu_price
            vwap = (prev_close * Decimal("1.071")).quantize(Decimal("0.01"))
            ask1_wan = 0.0
            ask1_decay = 95.0
            ask1_5_wan = 0.0
            seal_wan = 2950.0
            sealed_sec = 25
            broken_cnt = 1
            pullback = 1.42
            turnover = 22.4
            first_touch = time(10, 12)
        else:
            cur_price = lu_price
            vwap = (prev_close * Decimal("1.068")).quantize(Decimal("0.01"))
            ask1_wan = 0.0
            ask1_decay = 80.0
            ask1_5_wan = 0.0
            seal_wan = 1120.0
            sealed_sec = 18
            broken_cnt = 3
            pullback = 3.8
            turnover = 37.8
            first_touch = time(10, 35)

        pct = float(((cur_price - prev_close) / prev_close) * Decimal("100"))
        tick = StockOrderbookTick(
            stock_code=stock_code,
            stock_name=stock_name,
            prev_close=prev_close,
            limit_up_price=lu_price,
            current_price=cur_price,
            pct_change=round(pct, 2),
            vwap=vwap,
            turnover_pct=turnover,
            ask1_amount_wan=ask1_wan,
            ask1_decay_3s_pct=ask1_decay,
            ask1_to_5_total_wan=ask1_5_wan,
            seal_amount_wan=seal_wan,
            float_cap_yi=float_cap_yi,
            sealed_seconds=sealed_sec,
            broken_count=broken_cnt,
            max_pullback_after_break_pct=pullback,
            first_touch_time=first_touch,
            sector=sector,
            sector_limit_up_count=self.latest_snapshot.top_sector_count or 8,
            trigger_mode=trigger_mode,
            is_in_active_watchlist=is_active,
        )
        bids, asks = self._synthesize_l5_levels(cur_price, lu_price, seal_wan, ask1_wan)
        extra = {
            "bids": bids,
            "asks": asks,
            "orderbook_source": "simulated_l5",
            "quote_time": datetime.now().strftime("%H:%M:%S"),
        }
        return tick, extra

    def get_position_live_price(
        self, stock_code: str, prev_close: Decimal, was_sealed_yesterday: bool
    ) -> dict[str, Any]:
        code_norm = normalize_stock_code(stock_code)
        if self.scenario == "live_feed" and code_norm in self.live_orderbooks:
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

        pc = to_decimal(prev_close)
        lu = calc_limit_up_price(pc)
        if not was_sealed_yesterday:
            open_p = (pc * Decimal("0.964")).quantize(Decimal("0.01"))
            vwap = (pc * Decimal("0.972")).quantize(Decimal("0.01"))
            cur_p = (pc * Decimal("0.958")).quantize(Decimal("0.01"))
        else:
            open_p = (pc * Decimal("1.042")).quantize(Decimal("0.01"))
            vwap = (pc * Decimal("1.051")).quantize(Decimal("0.01"))
            cur_p = (pc * Decimal("1.064")).quantize(Decimal("0.01"))
        return {
            "prev_close": pc,
            "open_price": open_p,
            "current_price": cur_p,
            "vwap": vwap,
            "limit_up_price": lu,
            "exact_limit_up_pct": calc_exact_limit_up_pct(pc),
            "source": "simulated_l5",
        }
