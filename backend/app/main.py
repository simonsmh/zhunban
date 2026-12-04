from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from sqlalchemy import select

from app.api.routes import market_service, router, rule_engine
from app.config import get_settings
from app.db.models import Position, WatchlistPlan
from app.db.position_tracking import get_exit_tracking_parameters
from app.db.session import AsyncSessionLocal, init_db
from app.engine.rules import PositionExitTick
from app.engine.position_tracking import exit_tracking_blocker, is_exit_tracking_time
from app.services.adapters import normalize_stock_code
from app.services.chart_cache import SharedChartCache
from app.services.limit_up_archive import archive_recent_limit_ups
from app.services.market_data import (
    MARKET_TIMEZONE, OFFHOURS_REFRESH_SECONDS, evaluate_snapshot_risk, is_current_position_quote, poll_mode_for,
)
from app.services.news_service import sync_live_news_and_announcements
from app.services.push_service import push_service
from app.services.seed_data import seed_demo_data_if_empty
from app.services.ws_manager import ws_manager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def _scheduled_market_tick() -> None:
    """Single-flight periodic market refresh (5s) + P0 gate transition check + WS broadcast."""
    if market_service.scenario == "live_feed":
        # 交易时段守门：盘中 5 秒高频，收盘后每 5 分钟一次，周末停。
        now = datetime.now(MARKET_TIMEZONE)
        mode = poll_mode_for(now)
        if mode == "off":
            return
        if mode == "slow":
            last = market_service.last_snapshot_at
            if last is not None and (now - last).total_seconds() < OFFHOURS_REFRESH_SECONDS:
                return
    try:
        snap = await market_service.refresh_market_snapshot()
        now = datetime.now(MARKET_TIMEZONE)
        if (
            market_service.scenario == "live_feed"
            and snap.scenario == "live_feed"
            and poll_mode_for(now) == "fast"
            and snap.trade_date == now.date().isoformat()
        ):
            risk = evaluate_snapshot_risk(rule_engine, snap, now)
            p0_sig = rule_engine.check_p0_transition_signal(
                risk=risk,
                source_label=snap.data_source_label,
                now_str=snap.updated_at,
            )
            if p0_sig:
                await push_service.enqueue(p0_sig)

        if ws_manager.active_count > 0:
            await ws_manager.broadcast("market_overview", asdict(snap))
    except Exception as exc:
        logger.exception("Scheduled market tick failed: %s", exc)


async def _scheduled_orderbook_tick() -> None:
    """
    High-frequency (2s) 5-level orderbook poll strictly scoped to active watchlist (<=5)
    and open positions when `scenario == 'live_feed'`.
    Evaluates P2/P3 entry & P1 next-day exit rules and dispatches alerts.
    """
    if market_service.scenario != "live_feed":
        return
    # 盘口只在盘中有实时意义：收盘后/周末直接停，不再每 2 秒扫源站。
    if poll_mode_for(datetime.now(MARKET_TIMEZONE)) != "fast":
        return
    try:
        today = datetime.now(MARKET_TIMEZONE).date()
        async with AsyncSessionLocal() as session:
            wl_res = await session.execute(
                select(WatchlistPlan).where(
                    WatchlistPlan.trade_date == today,
                    WatchlistPlan.is_active.is_(True),
                )
            )
            plans = list(wl_res.scalars().all())
            pos_res = await session.execute(select(Position).where(Position.status == "OPEN"))
            positions = list(pos_res.scalars().all())

        codes = list({p.stock_code for p in plans} | {p.stock_code for p in positions})
        if not codes:
            return

        now = datetime.now(MARKET_TIMEZONE)
        tracking_codes = {
            normalize_stock_code(pos.stock_code) for pos in positions
            if pos.buy_date < now.date() and is_exit_tracking_time(now)
        }
        books = await market_service.refresh_live_orderbooks(
            codes, quote_filter=lambda book: book.stock_code not in tracking_codes
            or is_current_position_quote(book, datetime.now(MARKET_TIMEZONE)),
        )
        now = datetime.now(MARKET_TIMEZONE)
        if market_service.scenario != "live_feed" or poll_mode_for(now) != "fast":
            return

        snap = market_service.latest_snapshot
        risk = evaluate_snapshot_risk(rule_engine, snap, now)

        # Evaluate P2 / P3 on active watchlist
        for idx, p in enumerate(plans):
            if p.auction_status == "PENDING":
                continue
            tick, _extra = market_service.build_watchlist_live_tick(
                stock_code=p.stock_code,
                stock_name=p.stock_name,
                prev_close=p.prev_close,
                float_cap_yi=p.float_cap_yi,
                sector=p.sector,
                trigger_mode=p.trigger_mode,
                is_active=p.is_active,
                index_in_list=idx,
            )
            res = rule_engine.evaluate_watchlist_tick(
                tick=tick,
                risk=risk,
                broken_rate=snap.broken_rate,
                effective_single_cap=risk.single_pos_cap,
                source_label=snap.data_source_label,
                use_debounce=True,
            )
            if res["signal"]:
                await push_service.enqueue(res["signal"])

        if not positions or not is_exit_tracking_time(now):
            return
        async with AsyncSessionLocal() as session:
            tracking_parameters = await get_exit_tracking_parameters(session)

        # Evaluate P1 after T+1 using the same parameters as the portfolio and replay.
        now_t = now.time()
        for pos in positions:
            book = books.get(normalize_stock_code(pos.stock_code))
            if exit_tracking_blocker(now, pos.buy_date, is_current_position_quote(book, now)):
                continue
            live = market_service.get_position_live_price(
                pos.stock_code, pos.prev_close, pos.was_sealed_yesterday
            )
            ex = rule_engine.evaluate_next_day_exit(
                PositionExitTick(
                    stock_code=pos.stock_code,
                    stock_name=pos.stock_name,
                    prev_close=live.get("prev_close", pos.prev_close),
                    open_price=live["open_price"],
                    current_price=live["current_price"],
                    vwap=live["vwap"],
                    limit_up_price=live.get("limit_up_price", pos.limit_up_price),
                    was_sealed_yesterday=pos.was_sealed_yesterday,
                    current_time=now_t,
                ),
                source_label=snap.data_source_label,
                use_debounce=True,
                parameters=tracking_parameters,
            )
            if ex["signal"]:
                await push_service.enqueue(ex["signal"])
    except Exception as exc:
        logger.debug("Scheduled orderbook tick error: %s", exc)


async def _scheduled_news_sync() -> None:
    """Periodic (120s) sync of real EastMoney announcements & 7x24 fast news in live_feed mode."""
    if market_service.scenario != "live_feed":
        return
    try:
        today = datetime.now(MARKET_TIMEZONE).date()
        async with AsyncSessionLocal() as session:
            wl_res = await session.execute(select(WatchlistPlan.stock_code).where(WatchlistPlan.trade_date == today))
            pos_res = await session.execute(select(Position.stock_code).where(Position.status == "OPEN"))
            codes = list({c for c in list(wl_res.scalars().all()) + list(pos_res.scalars().all()) if c})
            if codes:
                await sync_live_news_and_announcements(session, codes)
    except Exception as exc:
        logger.debug("Scheduled news sync error: %s", exc)


async def _scheduled_limit_up_archive() -> None:
    try:
        async with AsyncSessionLocal() as session:
            saved = await archive_recent_limit_ups(session, datetime.now(MARKET_TIMEZONE))
        if saved:
            logger.info("Archived %d completed stock minute sessions", saved)
    except Exception as exc:
        logger.warning("Limit-up minute archive sync failed (will retry): %s", exc)


async def _warm_live_market() -> None:
    try:
        snap = await market_service.refresh_market_snapshot()
        if market_service.scenario != "live_feed":
            return
        if ws_manager.active_count:
            await ws_manager.broadcast("market_overview", asdict(snap))
        today = datetime.now(MARKET_TIMEZONE).date()
        async with AsyncSessionLocal() as session:
            wl_res = await session.execute(select(WatchlistPlan.stock_code).where(WatchlistPlan.trade_date == today))
            pos_res = await session.execute(select(Position.stock_code).where(Position.status == "OPEN"))
            codes = list({code for code in (*wl_res.scalars(), *pos_res.scalars()) if code})
        if codes and market_service.scenario == "live_feed":
            await market_service.refresh_live_orderbooks(codes)
    except Exception as exc:
        logger.warning("Initial live_feed warmup failed (will retry on schedule): %s", exc)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    await init_db()
    async with AsyncSessionLocal() as session:
        await seed_demo_data_if_empty(session)

    push_service.start()

    # Redis 缓存必须在预热之前挂好：预热要读 Redis 里的涨停池、写涨跌家数；
    # 挂晚了，每次重启后的第一份快照都只能现拉上游，收盘后常缺字段导致 UNKNOWN。
    if settings.redis_url:
        market_service.shared_chart_cache = SharedChartCache(settings.redis_url)

    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        _scheduled_market_tick,
        "interval",
        seconds=settings.market_poll_seconds,
        id="market_poll",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        _scheduled_orderbook_tick,
        "interval",
        seconds=settings.watchlist_poll_seconds,
        id="orderbook_poll",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        _scheduled_news_sync,
        "interval",
        seconds=max(60, settings.news_poll_seconds),
        id="news_sync",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        _scheduled_limit_up_archive, "interval", hours=1, next_run_time=datetime.now(MARKET_TIMEZONE),
        id="limit_up_archive", max_instances=1, coalesce=True, misfire_grace_time=None,
    )
    logger.info("Zhunban backend started (single-worker async monolith + real L5 orderbook scheduler)")

    scheduler_started = False

    async def start_market_jobs() -> None:
        nonlocal scheduler_started
        if market_service.scenario == "live_feed":
            await _warm_live_market()
        scheduler.start()
        scheduler_started = True

    startup_task = asyncio.create_task(start_market_jobs(), name="market-warmup")
    try:
        yield
    finally:
        startup_task.cancel()
        await asyncio.gather(startup_task, return_exceptions=True)
        if scheduler_started:
            scheduler.shutdown(wait=False)
        await push_service.stop()
        if market_service.shared_chart_cache is not None:
            await market_service.shared_chart_cache.close()
            market_service.shared_chart_cache = None


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="1.3.0",
        lifespan=lifespan,
    )
    app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=3)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list + ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(router)
    return app


app = create_app()
