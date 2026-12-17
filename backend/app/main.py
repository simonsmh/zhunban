from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import date, datetime, time, timedelta
from functools import lru_cache

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select

from app.access import Access, attach_workspace, auth_router, authorize, grants, public_workspace
from app.api.auction_audit import router as auction_audit_router
from app.api.investing import router as investing_router
from app.api.publication import NegotiatedGZip
from app.api.routes import _get_analytics_summary, _get_used_position_pct, market_service, public_overview, router, rule_engine
from app.config import get_settings
from app.db.auction_audit import prune as prune_auction_audit
from app.db.datasets import read_dataset, save_dataset
from app.db.market_archive import archived_pools
from app.db.models import Position, WatchlistPlan
from app.db.position_tracking import get_exit_tracking_parameters
from app.db.scheduled import auction_targets, expire_auction_leases, recipients
from app.db.session import AsyncSessionLocal, init_db, scoped_session
from app.engine.calculator import calc_effective_single_pos_cap
from app.engine.position_tracking import exit_tracking_blocker, is_exit_tracking_time
from app.engine.rules import PositionExitTick, RuleEngine
from app.services.adapters import normalize_stock_code
from app.services.breadth import breadth
from app.services.chart_cache import SharedChartCache
from app.services.etf_board import CALENDAR_PRIMARY, etf_board
from app.services import feed_health
from app.services.fund_data import closed_sessions
from app.services.fund_disclosures import disclosures
from app.services.model_updates import model_updates
from app.services.limit_up_archive import archive_recent_limit_ups
from app.services.market_data import (
    MARKET_TIMEZONE, OFFHOURS_REFRESH_SECONDS, IndexQuote, MarketOverviewSnapshot, evaluate_snapshot_risk,
    is_current_position_quote, is_recent_book, poll_mode_for,
)
from app.services.news_service import sync_live_news_and_announcements, watched_codes
from app.services.push_service import push_service
from app.services.research import research
from app.services.lab import lab
from app.services.overnight import overnight
from app.services.ws_manager import ws_manager

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # Never log destinations containing subscription secrets.
logging.getLogger("apscheduler").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)
MARKET_KEY = "overview.v2"


async def short_accounts(day: date | None) -> dict[str, Access]:
    return {g.account: Access(g) for g in await recipients("stocks", day)}


@lru_cache(maxsize=256)
def _account_rules(account: str) -> RuleEngine:
    return RuleEngine()


async def _scheduled_market_tick(*, force: bool = False) -> None:
    now = datetime.now(MARKET_TIMEZONE)
    mode = poll_mode_for(now)
    last = market_service.last_snapshot_at
    calendar = etf_board.verified_calendar(now.date())
    if not force and last is not None and mode != "fast":
        if (now - last).total_seconds() < OFFHOURS_REFRESH_SECONDS:
            return
        if mode == "off":
            snapshot = market_service.latest_snapshot
            closed = closed_sessions(calendar, now)
            if (closed and snapshot.trade_date == closed[-1].isoformat()
                    and snapshot.seal_rate is not None and snapshot.limit_down_count is not None
                    and snapshot.data_source != "missing"):
                return
    # A fallback history that stops at yesterday is not a current exchange calendar.
    trusted = calendar if etf_board.calendar_source == CALENDAR_PRIMARY or now.date() in calendar else ()
    snap = await market_service.refresh_market_snapshot(tuple(trusted))
    now = datetime.now(MARKET_TIMEZONE)
    if (mode == "fast" and snap.trade_date == now.date().isoformat() and not snap.is_snapshot_delayed
            and time(9, 25) <= now.time() < time(15)):
        risk = evaluate_snapshot_risk(rule_engine, snap, now)
        signal = rule_engine.check_p0_transition_signal(
            risk=risk, source_label=snap.data_source_label, now_str=snap.updated_at,
        )
        if signal:
            await push_service.enqueue(signal)
    await ws_manager.market_update(public_overview)
    if snap.observed_at and snap.trade_date and snap.data_source != "missing" and (mode != "fast" or force):
        payload = asdict(snap)
        payload.pop("breadth_input", None)  # overview.v2 must still load after a rollback.
        await save_dataset(MARKET_KEY, payload)


async def _scheduled_auction_tick(*, retry: bool = False) -> None:
    now = datetime.now(MARKET_TIMEZONE)
    source = "retry" if retry else "scheduled"
    if not time(9, 25) <= now.time() < time(15) or now.weekday() >= 5:
        return
    opening_cron = not retry and now.time() < time(9, 30)
    if opening_cron:
        # This must precede the calendar and workspace checks. Neither outcome
        # nor the presence of any target affects the public heartbeat.
        market_service.auctions.audit.heartbeat(now)
    try:
        if not retry and now.time() >= time(9, 30):
            outcome = "outside_window"
        elif etf_board.plan_day() != now.date():
            outcome = "calendar_skip"
        else:
            codes = await auction_targets(now)
            if codes:
                market_service.auctions.request(codes, now, source=source)
                return
            outcome = "no_scope" if codes is None else "no_pending"
    except Exception:
        # No SQL parameters, exceptions or account identifiers in collection logs.
        outcome = "scan_error"
    if opening_cron:
        market_service.auctions.audit.add(now.date(), **{outcome: 1})
    logger.log(logging.WARNING if outcome == "scan_error" else logging.INFO,
               "auction_dispatch source=%s at=%s outcome=%s queued=0",
               source, now.isoformat(timespec="seconds"), outcome)


async def _expire_auction_hints() -> None:
    await expire_auction_leases(datetime.now(MARKET_TIMEZONE))


async def _scheduled_orderbook_tick() -> None:
    now = datetime.now(MARKET_TIMEZONE)
    if poll_mode_for(now) != "fast" or not time(9, 25) <= now.time() < time(15):
        return
    scopes, codes = [], set()
    for account, access in (await short_accounts(now.date())).items():
        async with scoped_session(access) as db:
            plans = (await db.scalars(select(WatchlistPlan).where(
                WatchlistPlan.trade_date == now.date(), WatchlistPlan.is_active.is_(True),
                WatchlistPlan.auction_status.in_(("VALID", "WARN_HIGH_OPEN")),
            ))).all()
            positions = (await db.scalars(select(Position).where(Position.status == "OPEN"))).all()
            if not plans and not positions:
                continue
            analytics = await _get_analytics_summary(db)
            used = await _get_used_position_pct(db)
            settings = await get_exit_tracking_parameters(db)
            scopes.append((account, plans, positions, analytics, used, settings))
            codes.update(p.stock_code for p in [*plans, *positions])
    if not codes:
        return
    books = await market_service.refresh_live_orderbooks(list(codes))
    now = datetime.now(MARKET_TIMEZONE)
    snap = market_service.latest_snapshot
    if poll_mode_for(now) != "fast" or now.date().isoformat() != snap.trade_date:
        return
    risk = evaluate_snapshot_risk(rule_engine, snap, now)
    for account, plans, positions, analytics, used, tracking in scopes:
        rules = _account_rules(account)
        cap = calc_effective_single_pos_cap(risk.single_pos_cap, max(0, risk.total_pos_cap - int(used)),
                                            analytics["cooling_off_active"])
        for p in plans:
            if risk.risk_p0_veto or cap <= 0 or not is_recent_book(books.get(normalize_stock_code(p.stock_code)), now):
                continue
            live_tick = market_service.build_watchlist_live_tick(
                p.stock_code, p.stock_name, p.prev_close, p.float_cap_yi, p.sector, p.trigger_mode, p.is_active,
            )
            if live_tick:
                result = rules.evaluate_watchlist_tick(
                    tick=live_tick[0], risk=risk, broken_rate=snap.broken_rate, effective_single_cap=cap,
                    source_label=snap.data_source_label, use_debounce=True,
                )
                if result["signal"]:
                    await push_service.enqueue(result["signal"], account)
        if not is_exit_tracking_time(now):
            continue
        for p in positions:
            book = books.get(normalize_stock_code(p.stock_code))
            if exit_tracking_blocker(now, p.buy_date, is_current_position_quote(book, now)):
                continue
            live = market_service.get_position_live_price(p.stock_code, p.prev_close, p.was_sealed_yesterday)
            if not live:
                continue
            result = rules.evaluate_next_day_exit(
                PositionExitTick(
                    stock_code=p.stock_code, stock_name=p.stock_name, prev_close=live["prev_close"],
                    open_price=live["open_price"], current_price=live["current_price"], vwap=live["vwap"],
                    limit_up_price=live["limit_up_price"], was_sealed_yesterday=p.was_sealed_yesterday,
                    current_time=now.time(),
                ),
                source_label=live["source"], use_debounce=True, parameters=tracking,
            )
            if result["signal"]:
                await push_service.enqueue(result["signal"], account)


async def _scheduled_news_sync() -> None:
    codes = set()
    for access in (await short_accounts(etf_board.plan_day())).values():
        async with scoped_session(access) as db:
            codes.update(await watched_codes(db))
    async with AsyncSessionLocal() as session:
        await sync_live_news_and_announcements(session, sorted(codes))


async def _scheduled_limit_up_archive() -> None:
    try:
        async with AsyncSessionLocal() as session:
            saved = await archive_recent_limit_ups(session, datetime.now(MARKET_TIMEZONE))
        if saved:
            logger.info("Archived %d completed stock minute sessions", saved)
        prior = market_service.latest_snapshot
        await _restore_closed_ladder()
        if market_service.latest_snapshot is not prior:
            await ws_manager.market_update(public_overview)
    except Exception as exc:
        logger.warning("Minute archive unavailable, will retry: %s", type(exc).__name__)


async def _scheduled_breadth() -> None:
    today = datetime.now(MARKET_TIMEZONE).date()
    known = etf_board.verified_calendar(today)
    if await breadth.refresh(known):
        await ws_manager.market_update(public_overview)


async def _scheduled_investing() -> None:
    last = etf_board.board["updated_at"]
    await etf_board.refresh()
    if last != etf_board.board["updated_at"]:
        await ws_manager.broadcast("etf_changed", {"version": etf_board.board["updated_at"]})
        await push_service.funds(etf_board.view())
    await research.update(etf_board.archive)
    await research.freeze_targets()


async def _scheduled_turnover() -> None:
    # Minute archives may take many upstream calls. They must not block the live board or open check.
    if await etf_board.refresh_turnover():
        await ws_manager.broadcast("etf_changed", {"version": etf_board.turnover["as_of"]})


async def _scheduled_disclosures() -> None:
    calendar = etf_board.verified_calendar(datetime.now(MARKET_TIMEZONE).date())
    if await disclosures.refresh(calendar):
        await ws_manager.broadcast("etf_changed", {"version": datetime.now(MARKET_TIMEZONE).isoformat()})


async def _scheduled_research_notices() -> None:
    calendar = etf_board.verified_calendar(datetime.now(MARKET_TIMEZONE).date())
    events = disclosures.updates(calendar)
    if not research.error:
        events.extend(model_updates(research.report))
    await push_service.opt_in_updates(events, "long")


async def _scheduled_feed_alerts() -> None:
    await feed_health.publish_changes()
    await push_service.opt_in_updates(feed_health.updates(), "")


async def _scheduled_overnight() -> None:
    await overnight.refresh(etf_board.archive.get("board", {}).get("date"))


async def _restore_closed_ladder() -> None:
    now = datetime.now(MARKET_TIMEZONE)
    closed = closed_sessions(etf_board.calendar, now)
    if not closed:
        return
    latest = closed[-1]
    # The last two complete lists cover weekend review and the next trading morning.
    async with AsyncSessionLocal() as session:
        market_service.closed_pools = await archived_pools(session, closed[-2:][0], latest)
    prior = market_service.latest_snapshot
    if prior.trade_date > latest.isoformat() or (
        prior.trade_date == latest.isoformat() and prior.pools_source
        and sum(len(row["stocks"]) for row in prior.ladder) == prior.streak_2plus_count
    ):
        return
    pool = market_service.closed_pools.get(latest)
    if pool:
        market_service.restore_closed_pool(pool)


async def _restore() -> None:
    prior = await read_dataset(MARKET_KEY)
    if prior:
        prior["indices"] = [IndexQuote(**q) for q in prior["indices"]]
        prior["is_snapshot_delayed"] = True
        prior["freshness_tag"] = "上次快照"
        snap = MarketOverviewSnapshot(**prior)
        snap.risk = asdict(evaluate_snapshot_risk(rule_engine, snap, datetime.now(MARKET_TIMEZONE)))
        market_service.latest_snapshot = snap
    await asyncio.gather(etf_board.restore(), disclosures.restore(), breadth.restore(),
                         overnight.restore(), feed_health.restore())
    await _restore_closed_ladder()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    grants()
    if settings.environment == "production" and "database_url" not in settings.model_fields_set:
        logger.warning("DATABASE_URL not configured. Using local SQLite. A container replacement may lose data.")
    await init_db()
    await _restore()
    # The full return audit is CPU-bound. Serve the restored market and news immediately.
    restore_task = asyncio.create_task(research.restore(), name="restore-verified-research")
    lab_task = asyncio.create_task(lab.run(), name="verified-interactive-backtest")
    if settings.redis_url:
        try:
            market_service.shared_chart_cache = SharedChartCache(settings.redis_url)
            market_service.shared_chart_cache.start()
        except (TypeError, ValueError):
            logger.warning("Invalid REDIS_URL. Using local market cache.")
    charts_task = asyncio.create_task(market_service.restore_index_closes(), name="restore-closed-indices")
    # Worker tasks do all upstream IO, independent of the initial page and of each other.
    scheduler = AsyncIOScheduler(timezone=MARKET_TIMEZONE,
                                 job_defaults={"max_instances": 1, "coalesce": True, "misfire_grace_time": 30})
    first = datetime.now(MARKET_TIMEZONE)
    scheduler.add_job(prune_auction_audit, "cron", hour=15, minute=5, id="auction_audit_cleanup",
                      next_run_time=first)
    if settings.enable_live_upstream:
        market_service.auctions.audit.enabled = True
        scheduler.add_job(_scheduled_market_tick, "interval", seconds=max(5, settings.market_poll_seconds),
                          id="market", next_run_time=first)
        scheduler.add_job(_scheduled_auction_tick, "cron", day_of_week="mon-fri", hour=9,
                          minute="25-29", second="0,20,40", id="auction")
        scheduler.add_job(_scheduled_auction_tick, "interval", seconds=180, id="auction_retry",
                          kwargs={"retry": True}, next_run_time=first)
        scheduler.add_job(_expire_auction_hints, "cron", hour=15, minute=5, id="auction_cleanup")
        scheduler.add_job(_scheduled_orderbook_tick, "interval", seconds=max(2, settings.watchlist_poll_seconds),
                          id="orderbook")
        scheduler.add_job(_scheduled_news_sync, "interval", seconds=max(30, settings.news_poll_seconds),
                          id="news", next_run_time=first)
        scheduler.add_job(_scheduled_feed_alerts, "interval", seconds=30, id="feed_alerts")
        scheduler.add_job(_scheduled_limit_up_archive, "interval", hours=1, id="archive", next_run_time=first)
        scheduler.add_job(_scheduled_investing, "interval", seconds=30, id="investing", next_run_time=first)
        scheduler.add_job(_scheduled_turnover, "interval", seconds=120, id="turnover", next_run_time=first)
        scheduler.add_job(research.observe_open, "interval", args=[etf_board.api], seconds=30, id="open", next_run_time=first)
        # The paired open has a 14-minute window. Never queue it behind full-catalogue collection.
        scheduler.add_job(research.refresh_pair, "interval", args=[etf_board.api], seconds=30, id="paired",
                          next_run_time=first + timedelta(seconds=15))
        scheduler.add_job(_scheduled_disclosures, "interval", minutes=5, id="disclosures", next_run_time=first)
        scheduler.add_job(_scheduled_research_notices, "interval", seconds=30, id="research_notices")
        scheduler.add_job(_scheduled_breadth, "interval", seconds=60, id="breadth", next_run_time=first)
        if settings.hithink_finance_api_key.get_secret_value():
            scheduler.add_job(_scheduled_overnight, "interval", minutes=5, id="overnight", next_run_time=first)
        if settings.external_push_enabled and not public_workspace():
            scheduler.add_job(push_service.drain, "interval", seconds=5, id="deliveries")
    scheduler.start()
    try:
        yield
    finally:
        scheduler.shutdown(wait=False)
        restore_task.cancel()
        lab_task.cancel()
        charts_task.cancel()
        await asyncio.gather(restore_task, lab_task, charts_task, return_exceptions=True)
        await market_service.stop()
        if market_service.shared_chart_cache:
            await market_service.shared_chart_cache.close()
            market_service.shared_chart_cache = None


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, version="2.0.0", lifespan=lifespan)
    app.add_middleware(NegotiatedGZip, minimum_size=1000, compresslevel=3)
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origin_list, allow_credentials=True,
                       allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"], allow_headers=["Content-Type", "If-None-Match"],
                       expose_headers=["ETag"])
    @app.middleware("http")
    async def no_shared_api_cache(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            attach_workspace(request, response)
            response.headers["Cache-Control"] = "private, no-store"
            response.headers.add_vary_header("Cookie")
        return response

    @app.exception_handler(RequestValidationError)
    async def protect_secrets(request: Request, exc: RequestValidationError):
        if request.url.path.startswith(("/api/session", "/api/push/")):
            return JSONResponse({"detail": "请检查授权或订阅参数"}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    app.include_router(auction_audit_router)  # Independent of browser/workspace access.
    app.include_router(auth_router)
    app.include_router(router, dependencies=[Depends(authorize)])
    app.include_router(investing_router, dependencies=[Depends(authorize)])
    return app


app = create_app()
