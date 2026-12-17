from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import logging
import math
import re
from dataclasses import asdict, replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal, Optional
from uuid import uuid4

import httpx
from cachetools import TTLCache
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool
from sqlalchemy import and_, desc, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import (
    PositionClose,
    PositionCreate,
    PushSubscriptionCreate,
    PushSubscriptionUpdate,
    ReadAlerts,
    TradeLogCreate,
    WatchlistCandidateBatchCreate,
    WatchlistCandidateCreate,
    WatchlistCreate,
    WatchlistUpdate,
)
from app.config import get_settings
from app.access import Access, auth_router, current_access, identify, public_workspace, remember_browser
from app.db.models import AlertHistory, NewsEvent, Position, PushSubscription, TradeLog, WatchlistCandidateBatch, WatchlistPlan
from app.db.position_tracking import get_exit_tracking_parameters, save_exit_tracking_parameters
from app.db.scheduled import remember_auction
from app.db.session import scoped_session, get_db
from app.engine.calculator import (
    calc_effective_single_pos_cap,
    calc_emotion_temperature,
    calc_exact_limit_up_pct,
    calc_limit_up_price,
    calc_trade_fees,
    compute_trade_analytics,
    evaluate_auction_snapshot,
    to_decimal,
)
from app.engine.exit_backtest import (
    CSV_COLUMNS, DEFENSIVE_LIMIT_UP_SELECTION, ExitBacktestRequest, InsufficientMarketSamples, ReplayExpired,
    fixed_exit_parameters, run_exit_backtest, run_market_backtest,
)
from app.engine.exit_timeline import TimelinePhase, TimelineScheme, build_stock_timeline, build_timeline, comparison_csv
from app.engine.position_tracking import DEFAULT_EXIT_TRACKING, ExitTrackingParameters, exit_tracking_blocker, is_exit_tracking_time
from app.engine.rules import MarketRiskEvaluation, PositionExitTick, RuleEngine, RuleSignal
from app.services.transport import provider_tls
from app.services.adapters import LiveOrderbookSnapshot, normalize_stock_code, search_a_share_symbols
from app.services.market_data import (MARKET_TIMEZONE, MarketDataService, entry_status, evaluate_snapshot_risk,
                                      is_current_position_quote, is_recent_book)
from app.services.breadth import breadth
from app.services.etf_board import etf_board
from app.services.market_breadth import BreadthSample, choose as choose_breadth
from app.services import feed_health
from app.services.research import research
from app.services.news_service import serialize_news, sync_live_news_and_announcements, watched_codes
from app.services.limit_up_backtest import prepare_limit_up_backtest, prior_close_references
from app.services.portfolio_backtest import BacktestMarketUnavailable, prepare_position_backtest
from app.services.push_service import allowed_endpoint, push_service
from sqlalchemy.exc import IntegrityError
from urllib.parse import urlparse
from app.services.ws_manager import ws_manager

rule_engine = RuleEngine()
market_service = MarketDataService(rule_engine)

router = APIRouter()
logger = logging.getLogger(__name__)
_display_analytics: TTLCache = TTLCache(maxsize=4, ttl=5)


async def _get_analytics_summary(db: AsyncSession) -> dict[str, Any]:
    res = await db.execute(select(TradeLog).order_by(TradeLog.trade_date.asc(), TradeLog.id.asc()))
    trades = list(res.scalars().all())
    settings = get_settings()
    return compute_trade_analytics(trades, account_capital=settings.default_account_capital)


async def _get_display_analytics(db: AsyncSession) -> dict[str, Any]:
    cache = _display_analytics
    key = (db.get_bind(), db.info["access"].account, get_settings().default_account_capital)
    summary = cache.get(key)
    if summary is None:
        summary = await _get_analytics_summary(db)
        cache[key] = summary
    return summary


def _invalidate_display_analytics() -> None:
    global _display_analytics
    # In-flight reads may finish after a trade commits. They only write to the old cache.
    _display_analytics = TTLCache(maxsize=4, ttl=5)


async def _get_used_position_pct(db: AsyncSession) -> float:
    settings = get_settings()
    res = await db.execute(select(Position).where(Position.status == "OPEN"))
    open_positions = list(res.scalars().all())
    used_value = sum(float(p.buy_price) * p.shares for p in open_positions)
    if settings.default_account_capital <= 0:
        return 0.0
    return round((used_value / settings.default_account_capital) * 100.0, 1)


def _current_risk_eval() -> MarketRiskEvaluation:
    return evaluate_snapshot_risk(rule_engine, market_service.latest_snapshot, datetime.now(MARKET_TIMEZONE))


@router.get("/api/health")
async def health() -> dict[str, Any]:
    cache = market_service.shared_chart_cache
    status = cache.status if cache else ("fallback" if get_settings().redis_url else "local")
    now = datetime.now(MARKET_TIMEZONE)
    return {
        "status": "ok",
        "ws_clients": ws_manager.active_count,
        "market_cache": status,
        "index_cache_restore": market_service.index_cache_restore,
        "annual_history": research.projection,
        "scenario": market_service.scenario,
        "data_source": market_service.latest_snapshot.data_source,
        "data_feeds": {"market_breadth": market_service.breadth.health(now.date()),
                       "short_entry": entry_status(evaluate_snapshot_risk(rule_engine, market_service.latest_snapshot, now))},
        "timestamp": now.isoformat(),
    }


def _plan_day() -> date:
    day = etf_board.plan_day()
    if day is None:
        raise HTTPException(503, "交易日历待确认，暂缓写入预案")
    return day


def public_overview(now: datetime | None = None) -> dict[str, Any]:
    """Identical public projection for HTTP and WS, never including account attributes."""
    snap = market_service.latest_snapshot
    now = now or datetime.now(MARKET_TIMEZONE)
    risk = evaluate_snapshot_risk(rule_engine, snap, now)
    payload = asdict(snap)
    payload.pop("breadth_input", None)
    payload["risk"] = asdict(risk)
    payload["entry_status"] = entry_status(risk)
    point = breadth.point
    census = BreadthSample.census(point)
    snapshot_day = date.fromisoformat(snap.trade_date) if snap.trade_date else now.date()
    live = snap.live_breadth(now)
    _, display = choose_breadth(snapshot_day, now, live or market_service.breadth.latest
                               or BreadthSample.cached(snap.breadth_input), census)
    # Only the exact observation used by this snapshot can be called live here.
    # A newly received value cannot re-date a retained overview or its risk result.
    diagnostic = display.public(now, snapshot_day) if display else None
    if diagnostic and not live and diagnostic["status"] == "fresh":
        diagnostic["status"] = "display_only"
    payload["breadth_summary"] = (live.public(now, snapshot_day) if live else diagnostic)
    payload["breadth"] = point if census and census.evidence.day <= snapshot_day else None
    if snap.scenario == "live_feed" and not live:
        payload.update(up_count=None, down_count=None, flat_count=None, emotion_temp=None)
    if census and census.close and census is display and census.evidence.day == snapshot_day and not live:
        # Preserve the dated review temperature without affecting the engine.
        payload.update(up_count=census.up, down_count=census.down, flat_count=census.flat)
        payload["emotion_temp"] = calc_emotion_temperature(
            census.up, census.down, snap.seal_rate, snap.max_streak, snap.streak_2plus_count,
            snap.yesterday_lu_avg_pct, snap.limit_down_count, snap.big_loss_count,
        )
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    payload["version"] = hashlib.sha256(raw.encode()).hexdigest()[:24]
    return payload


@auth_router.get("/home")
async def home_session(request: Request, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """First paint uses public fields only. No upstream work or personal portfolio queries."""
    access = identify(request, create=True)
    session = access.describe()
    if not session["public_market"] and not access.allows():
        return session
    preview = {"market": {**public_overview(), "private_account": False}, "sources": feed_health.view()}
    if session["public_market"] or access.allows("long"):
        board = etf_board.view()
        anchor = board["anchor"]
        fund = next((r for r in board["items"] if r["thscode"] == anchor["thscode"]), {})
        preview["funds"] = {
            **{k: board[k] for k in ("date", "slot", "previous_date", "error", "stale", "covered")},
            "total": len(board["items"]), "groups": board["groups"][:3],
            "anchor": {k: v for k, v in anchor.items() if k != "turnover"},
            "row": {k: v for k, v in fund.items() if k != "samples"},
        }
    try:
        async with asyncio.timeout(.2):
            rows = (await db.scalars(select(NewsEvent).where(
                NewsEvent.priority == 2, NewsEvent.external_id.is_not(None),
                NewsEvent.event_type == "CATALYST_NEWS", NewsEvent.source_name.in_(feed_health.NAMES),
            ).order_by(desc(NewsEvent.published_at), desc(NewsEvent.id)).limit(3))).all()
            preview["headlines"] = [
                {k: v for k, v in serialize_news(row).items()
                 if k in ("id", "source_name", "published_at", "title", "important")}
                for row in rows
            ]
    except TimeoutError:
        pass  # The regular scoped feed request runs independently.
    if not access.active:
        return identify(request).describe()
    return {**session, "home": preview}


@router.get("/api/market/overview")
async def get_market_overview(response: Response, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    if not current_access.get().allows("short"):
        return {**public_overview(), "private_account": False}
    today = etf_board.plan_day()
    wl_res = await db.execute(
        select(WatchlistPlan).where(WatchlistPlan.trade_date == today)
    )
    plans = list(wl_res.scalars().all())
    valid_plans_count = sum(1 for p in plans if p.is_active and p.auction_status in ("VALID", "WARN_HIGH_OPEN"))

    analytics = await _get_display_analytics(db)
    used_pos_pct = await _get_used_position_pct(db)
    payload = public_overview()
    risk = payload["risk"]
    available_cap = max(0, risk["total_pos_cap"] - int(used_pos_pct))
    effective_single_cap = calc_effective_single_pos_cap(
        risk["single_pos_cap"], available_cap, analytics["cooling_off_active"]
    )

    payload["private_account"] = True
    payload["plan_date"] = today.isoformat() if today else None
    payload["auction_valid_count"] = valid_plans_count
    payload["auction_total_count"] = len(plans)
    payload["account"] = {
        "capital": get_settings().default_account_capital,
        "used_position_pct": used_pos_pct,
        "available_position_cap": available_cap,
        "effective_single_cap": effective_single_cap,
        "cooling_off_active": analytics["cooling_off_active"],
        "cooling_off_reason": analytics["cooling_off_reason"],
    }
    payload["trade_summary"] = {
        "total_trades": analytics["total_trades"],
        "win_rate": analytics["win_rate"],
        "sample_warning": analytics["sample_warning"],
        "sample_warning_text": analytics["sample_warning_text"],
        "total_net_pnl": analytics["total_net_pnl"],
        "avg_pnl": analytics["avg_pnl"],
        "latest_rolling_ev": analytics["latest_rolling_ev"],
    }
    return payload


_QUOTE_CODE = re.compile(r"(?:SH|SZ|BJ|[01]\.)?([0-9]{6})(?:\.(?:SH|SZ|BJ))?", re.IGNORECASE)
_MAIN_BOARD_CODE = re.compile(r"(?:00[0-3]|60[0135])[0-9]{3}")


def _parse_quote_code(code: str) -> str:
    ticker = _QUOTE_CODE.fullmatch(code.strip())
    if ticker is None:
        raise HTTPException(status_code=422, detail="请输入完整的 6 位股票代码")
    return ticker[1]


@router.get("/api/quotes/lookup")
async def lookup_quote(code: str = Query(..., min_length=6, max_length=12)) -> dict[str, Any]:
    quote = await market_service.lookup_stock_quote(_parse_quote_code(code))
    if not quote:
        raise HTTPException(status_code=404, detail="该代码暂未返回实盘报价，请核对代码或稍后重试")
    target = etf_board.plan_day()
    if target:
        book = market_service.live_orderbooks.get(quote["stock_code"])
        if book and book.quote_at and book.quote_at.date() < target:
            prior = max((d for d in etf_board.calendar if d < target), default=None)
            if prior is None or book.quote_at.date() != prior or book.quote_at.time() < time(15):
                raise HTTPException(503, "缺少上个交易日的收盘价")
            quote.update(prev_close=float(book.current_price), limit_up_price=float(calc_limit_up_price(book.current_price)),
                         exact_limit_up_pct=calc_exact_limit_up_pct(book.current_price))
    return quote


@router.get("/api/quotes/search")
async def search_quotes(q: str = Query(..., min_length=1, max_length=32)) -> dict[str, Any]:
    query = q.strip()
    if not query:
        raise HTTPException(status_code=422, detail="请输入股票简称或代码")
    try:
        async with httpx.AsyncClient(verify=provider_tls()) as client:
            return {"items": await search_a_share_symbols(client, query)}
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(status_code=503, detail="股票搜索源暂不可用，可直接输入六位代码拉取实盘")


@router.get("/api/market/kline")
async def get_market_kline(
    code: str = Query("000001", min_length=6, max_length=12),
    period: str = Query("day", pattern="^(day|intraday)$"),
    limit: int = Query(80, ge=20, le=180),
    is_index: bool = Query(False),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _parse_quote_code(code)
    return await market_service.get_kline_data(
        code=code,
        period=period,
        limit=limit,
        is_index=is_index,
    )


@router.get("/api/watchlist")
async def list_watchlist(tasks: BackgroundTasks, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    today = etf_board.plan_day()
    res = await db.execute(
        select(WatchlistPlan).where(WatchlistPlan.trade_date == today).order_by(WatchlistPlan.id.asc())
    )
    plans = list(res.scalars().all())
    now = datetime.now(MARKET_TIMEZONE)
    auction_ready = today == now.date() and time(9, 25) <= now.time() < time(15)
    auction_auto = get_settings().enable_live_upstream
    if today and auction_auto and any(p.is_active and p.auction_status == "PENDING" for p in plans):
        tasks.add_task(remember_auction, current_access.get(), today, now)
    if auction_ready and auction_auto:
        market_service.auctions.request([p.stock_code for p in plans if p.auction_status == "PENDING"],
                                        now, source="page")
    market_service.request_orderbooks([p.stock_code for p in plans
        if not is_recent_book(market_service.live_orderbooks.get(p.stock_code), now)])

    risk = _current_risk_eval()
    snap = market_service.latest_snapshot
    analytics = await _get_display_analytics(db)
    used_pos_pct = await _get_used_position_pct(db)
    available_cap = max(0, risk.total_pos_cap - int(used_pos_pct))
    effective_single_cap = calc_effective_single_pos_cap(
        risk.single_pos_cap, available_cap, analytics["cooling_off_active"]
    )

    risk_by_code: dict[str, list[dict[str, Any]]] = {}
    if plans:
        news_res = await db.scalars(
            select(NewsEvent).where(
                NewsEvent.event_type == "ANNOUNCEMENT_RISK", NewsEvent.external_id.is_not(None),
                NewsEvent.stock_code.in_({plan.stock_code for plan in plans}),
            ).order_by(desc(NewsEvent.published_at))
        )
        for ev in news_res:
            risk_by_code.setdefault(ev.stock_code, []).append(
                {
                    "id": ev.id,
                    "title": ev.title,
                    "risk_tags": json.loads(ev.risk_tags_json or "[]"),
                    "source_name": ev.source_name,
                    "published_at": ev.published_at.replace(tzinfo=MARKET_TIMEZONE).isoformat(),
                    "origin_url": ev.origin_url,
                }
            )

    items: list[dict[str, Any]] = []
    for idx, p in enumerate(plans):
        auction_pending = p.auction_status == "PENDING"
        # Market observation is independent of the account's manual review.
        observed = market_service.auctions.get(today, p.stock_code) if auction_pending and auction_ready else None
        state = "checked"
        if auction_pending:
            state = observed.state if observed else "before"
            if observed and not auction_auto and not observed.quote:
                state = "manual"
        quote = observed.quote if observed else None
        auction = {
            "auction_pct": quote.pct_change if quote else p.auction_pct,
            "auction_vol_ratio": quote.volume_ratio if quote else p.auction_vol_ratio,
            "auction_quote_state": state,
            "auction_quote_source": quote.source if quote else None,
            "auction_status": p.auction_status, "auction_note": p.auction_note,
        }
        live_tick = market_service.build_watchlist_live_tick(
            stock_code=p.stock_code,
            stock_name=p.stock_name,
            prev_close=p.prev_close,
            float_cap_yi=p.float_cap_yi,
            sector=p.sector,
            trigger_mode=p.trigger_mode,
            is_active=p.is_active and p.auction_status in ("VALID", "WARN_HIGH_OPEN"),
            index_in_list=idx,
        )
        if live_tick is None:
            items.append({
                "id": p.id, "trade_date": str(p.trade_date), "stock_code": p.stock_code,
                "stock_name": p.stock_name, "sector": p.sector, "board_position": p.board_position,
                "prev_close": float(p.prev_close), "limit_up_price": float(p.limit_up_price),
                "exact_limit_up_pct": calc_exact_limit_up_pct(p.prev_close), "float_cap_yi": p.float_cap_yi,
                **auction,
                "trigger_mode": p.trigger_mode, "reason_tag": p.reason_tag, "reason_source": p.reason_source,
                "is_active": p.is_active, "risk_announcements": risk_by_code.get(p.stock_code, []), "live": None,
            })
            continue
        tick, ob_extra = live_tick
        recent = today == now.date() and is_recent_book(market_service.live_orderbooks.get(p.stock_code), now)
        if not recent:
            tick = replace(tick, is_in_active_watchlist=False)
        if auction_pending:
            # The latest order book may still be from the previous session before the open.
            tick = replace(tick, prev_close=p.prev_close, limit_up_price=p.limit_up_price, float_cap_yi=p.float_cap_yi)
        eval_res = rule_engine.evaluate_watchlist_tick(
            tick=tick,
            risk=risk,
            broken_rate=snap.broken_rate,
            effective_single_cap=effective_single_cap,
            source_label=snap.data_source_label,
            use_debounce=False,
        )
        items.append(
            {
                "id": p.id,
                "trade_date": str(p.trade_date),
                "stock_code": p.stock_code,
                "stock_name": tick.stock_name,
                "sector": p.sector,
                "board_position": p.board_position,
                "prev_close": float(tick.prev_close),
                "limit_up_price": float(tick.limit_up_price),
                "exact_limit_up_pct": calc_exact_limit_up_pct(tick.prev_close),
                "float_cap_yi": tick.float_cap_yi,
                **auction,
                "trigger_mode": p.trigger_mode,
                "reason_tag": p.reason_tag,
                "reason_source": p.reason_source,
                "is_active": p.is_active,
                "risk_announcements": risk_by_code.get(p.stock_code, []),
                "live": {
                    "current_price": float(tick.current_price),
                    "pct_change": tick.pct_change,
                    "vwap": float(tick.vwap),
                    "vwap_bias_pct": eval_res["vwap_bias_pct"],
                    "dist_to_lu_pct": eval_res["dist_to_lu_pct"],
                    "turnover_pct": tick.turnover_pct,
                    "ask1_amount_wan": tick.ask1_amount_wan,
                    "ask1_decay_3s_pct": tick.ask1_decay_3s_pct,
                    "ask1_to_5_total_wan": tick.ask1_to_5_total_wan,
                    "seal_amount_wan": tick.seal_amount_wan,
                    "sealed_seconds": tick.sealed_seconds,
                    "broken_count": tick.broken_count,
                    "max_pullback_after_break_pct": tick.max_pullback_after_break_pct,
                    "status": eval_res["status"] if recent else "STALE",
                    "stale": not recent,
                    "reverse_veto_reason": eval_res["reverse_veto_reason"],
                    "p0_blocked": eval_res["p0_blocked"] or not recent,
                    "bids": ob_extra["bids"],
                    "asks": ob_extra["asks"],
                    "orderbook_source": ob_extra["orderbook_source"],
                    "quote_time": ob_extra["quote_time"],
                },
            }
        )

    return {
        "trade_date": today.isoformat() if today else None,
        "auction_ready": auction_ready,
        "auction_auto": auction_auto,
        "risk": asdict(risk),
        "entry_status": entry_status(risk),
        "effective_single_cap": effective_single_cap,
        "cooling_off_active": analytics["cooling_off_active"],
        "data_source_label": snap.data_source_label,
        "is_snapshot_delayed": snap.is_snapshot_delayed,
        "items": items,
    }


async def _day_watchlist(db: AsyncSession, day: date) -> list[WatchlistPlan]:
    return list(await db.scalars(
        select(WatchlistPlan).where(WatchlistPlan.trade_date == day).order_by(WatchlistPlan.id)
    ))


def _watchlist_by_code(plans: list[WatchlistPlan]) -> dict[str, WatchlistPlan]:
    by_code = {}
    for plan in plans:
        match = _QUOTE_CODE.fullmatch(plan.stock_code.strip())
        if match:
            by_code.setdefault(match[1], plan)
    return by_code


async def _lock_watchlist_writes(db: AsyncSession) -> None:
    # Serialize duplicate checks across concurrent plan inserts.
    database = db.get_bind().dialect.name
    if database == "postgresql":
        await db.execute(text("SELECT pg_advisory_xact_lock(674089162)"))
    elif database == "sqlite":
        await db.execute(text("BEGIN IMMEDIATE"))


async def _stage_watchlist_plans(
    db: AsyncSession, day: date, new_plans: list[WatchlistPlan]
) -> list[tuple[WatchlistPlan, bool]]:
    plans_by_code = _watchlist_by_code(await _day_watchlist(db, day))
    stored = []
    for plan in new_plans:
        existing = plans_by_code.get(plan.stock_code)
        if existing is not None:
            stored.append((existing, True))
        else:
            db.add(plan)
            plans_by_code[plan.stock_code] = plan
            stored.append((plan, False))
    await db.flush()
    return stored


async def _save_watchlist_plan(db: AsyncSession, new_plan: WatchlistPlan) -> tuple[WatchlistPlan, bool]:
    async with db.begin():
        await _lock_watchlist_writes(db)
        if new_plan.trade_date != _plan_day():
            raise HTTPException(status_code=409, detail="北京时间日期已切换，请刷新后重试")
        stored = await _stage_watchlist_plans(db, new_plan.trade_date, [new_plan])
    plan, duplicate = stored[0]
    if plan.is_active and plan.auction_status == "PENDING":
        await remember_auction(current_access.get(), plan.trade_date, datetime.now(MARKET_TIMEZONE))
    return plan, duplicate


def _watchlist_candidates(today: date) -> tuple[date | None, dict[str, dict[str, Any]], str]:
    snap = market_service.latest_snapshot
    if market_service.scenario != "live_feed" or snap.scenario != "live_feed" or not snap.ladder:
        return None, {}, ""
    try:
        source_date = date.fromisoformat(snap.trade_date)
    except ValueError:
        return None, {}, ""
    previous = max((day for day in etf_board.calendar if day < today), default=None)
    if source_date not in {today, previous}:
        return None, {}, ""

    candidates = {}
    for tier in snap.ladder:
        if tier["streak"] < 2:
            continue
        for stock in tier["stocks"]:
            code, name = stock["code"], stock["name"]
            if _MAIN_BOARD_CODE.fullmatch(code) and name and "ST" not in name.upper():
                candidates.setdefault(code, {
                    "stock_code": code,
                    "stock_name": name,
                    "sector": stock.get("sector") or "行业未分类",
                    "streak": tier["streak"],
                })
    source = {"fuyao_pools": "扶摇涨停池", "eastmoney_pools": "东方财富涨停池",
              "fuyao_archive": "扶摇涨停收盘归档", "eastmoney_archive": "东方财富涨停收盘归档"}.get(
                  snap.pools_source, "涨停池")
    return source_date, candidates, source


@router.get("/api/watchlist/candidates")
async def list_watchlist_candidates(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    today = etf_board.plan_day() or datetime.now(MARKET_TIMEZONE).date()
    source_date, candidates, source = _watchlist_candidates(today)
    snap = market_service.latest_snapshot
    updated_at = snap.updated_at if source_date and not (snap.pools_source or "").endswith("_archive") else ""
    plans = _watchlist_by_code(await _day_watchlist(db, today)) if candidates else {}
    return {
        "items": [dict(item, in_watchlist=code in plans) for code, item in candidates.items()],
        "trade_date": source_date.isoformat() if source_date else "",
        "updated_at": updated_at,
        "source": source,
    }


def _candidate_reference_close(book: LiveOrderbookSnapshot, source_date: date, today: date) -> Decimal | None:
    if book.quote_at is None or not (source_date <= book.quote_at.date() <= today):
        return None
    if book.quote_at.date() == today:
        close = book.reported_prev_close
    elif book.quote_at.time() >= time(15, 0):
        close = book.current_price
    else:
        return None
    return close if close is not None and close.is_finite() and close > 0 else None


def _candidate_result(code: str, plan: WatchlistPlan, already_added: bool) -> dict[str, Any]:
    return {"id": plan.id, "stock_code": code, "stock_name": plan.stock_name, "already_added": already_added}


async def _prepare_candidate_plans(
    db: AsyncSession, codes: list[str], today: date
) -> tuple[list[WatchlistPlan], dict[str, dict[str, Any]]]:
    existing = _watchlist_by_code(await _day_watchlist(db, today))
    results = {code: _candidate_result(code, existing[code], True) for code in codes if code in existing}
    await db.rollback()

    source_date, candidates, source = _watchlist_candidates(today)
    pending = []
    for code in codes:
        if code in results:
            continue
        if code not in candidates:
            results[code] = {"stock_code": code, "error": "最新实盘连板候选中暂无该标的，请刷新候选列表", "status_code": 404}
        else:
            pending.append(code)
    if not pending or source_date is None:
        return [], results

    def usable_quote(book: LiveOrderbookSnapshot) -> bool:
        cap = book.reported_float_cap_yi
        return (
            cap is not None and math.isfinite(cap) and cap >= 0.01
            and _candidate_reference_close(book, source_date, today) is not None
        )

    archived = await prior_close_references(db, pending, source_date, today)
    await db.rollback()
    missing = [code for code in pending if code not in archived]
    books = await market_service.refresh_live_orderbooks(missing, quote_filter=usable_quote) if missing else {}
    new_plans = []
    for code in pending:
        book = books.get(code)
        candidate = candidates[code]
        name = candidate["stock_name"]
        if code in archived:
            prev_close, cap, reason_source = archived[code]
        elif book and usable_quote(book):
            prev_close = _candidate_reference_close(book, source_date, today)
            assert prev_close is not None and book.reported_float_cap_yi is not None
            cap = round(book.reported_float_cap_yi, 2)
            name = book.stock_name.strip() or name
            reason_source = source
        else:
            results[code] = {
                "stock_code": code, "stock_name": candidate["stock_name"],
                "error": "缺少可核实的昨收或流通市值", "status_code": 503,
            }
            continue

        new_plans.append(WatchlistPlan(
            trade_date=today,
            stock_code=code,
            stock_name=name[:64],
            sector=candidate["sector"][:64],
            board_position="连板",
            prev_close=prev_close,
            limit_up_price=calc_limit_up_price(prev_close),
            float_cap_yi=cap,
            trigger_mode="MODE_B_SEAL",
            reason_tag=f"{candidate['streak']} 连板 · 行情日期 {source_date.isoformat()}",
            reason_source=reason_source,
            auction_status="PENDING",
            auction_note="前日收盘已核对，等待当日竞价" if code in archived else "由连板候选加入，等待当日竞价核对",
            is_active=True,
        ))
    return new_plans, results


@router.post("/api/watchlist/from-candidate")
async def add_watchlist_candidate(
    body: WatchlistCandidateCreate, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    code = _parse_quote_code(body.stock_code)
    today = _plan_day()
    plans, results = await _prepare_candidate_plans(db, [code], today)
    if plans:
        plan, already_added = await _save_watchlist_plan(db, plans[0])
        return _candidate_result(code, plan, already_added)
    result = results[code]
    if "error" in result:
        raise HTTPException(status_code=result["status_code"], detail=result["error"])
    return result


_CANDIDATE_BATCH_LEASE = timedelta(seconds=60)


async def _run_candidate_batch(batch_id: str, access: Access) -> None:
    if not access.allows("short", "write"):
        return
    started_at = datetime.now(timezone.utc).replace(tzinfo=None)
    async with scoped_session(access) as db:
        async with db.begin():
            claimed = (await db.execute(
                update(WatchlistCandidateBatch).where(
                    WatchlistCandidateBatch.id == batch_id,
                    WatchlistCandidateBatch.results_json.is_(None),
                    or_(WatchlistCandidateBatch.started_at.is_(None),
                        WatchlistCandidateBatch.started_at <= started_at - _CANDIDATE_BATCH_LEASE),
                ).values(started_at=started_at).returning(
                    WatchlistCandidateBatch.trade_date, WatchlistCandidateBatch.stock_codes_json
                )
            )).one_or_none()
        if claimed is None:
            return

        day, codes_json = claimed
        codes = json.loads(codes_json)
        plans: list[WatchlistPlan] = []
        results: dict[str, dict[str, Any]] = {}
        if day == etf_board.plan_day():
            try:
                async with asyncio.timeout(30):
                    plans, results = await _prepare_candidate_plans(db, codes, day)
            except Exception:
                logger.exception("Unable to prepare watchlist batch %s", batch_id)
                await db.rollback()

        stored = []
        async with db.begin():
            await _lock_watchlist_writes(db)
            batch = await db.get(WatchlistCandidateBatch, batch_id, with_for_update=True)
            if batch is None or batch.started_at != started_at or batch.results_json is not None:
                return
            error = "处理失败，请稍后重试"
            if day != etf_board.plan_day() or not access.allows("short", "write"):
                error = "预案交易日或权限已变化，请刷新后重新提交"
                results.clear()
            elif plans:
                stored = await _stage_watchlist_plans(db, day, plans)
                results.update({plan.stock_code: _candidate_result(plan.stock_code, plan, duplicate)
                                for plan, duplicate in stored})
            batch.results_json = json.dumps([
                results.get(code, {"stock_code": code, "error": error}) for code in codes
            ], ensure_ascii=False)
        if plans:
            if any(p.is_active and p.auction_status == "PENDING" for p, _ in stored):
                await remember_auction(access, day, datetime.now(MARKET_TIMEZONE))
            await ws_manager.account_changed(access, "watchlist")


def _candidate_batch_payload(batch: WatchlistCandidateBatch) -> dict[str, Any]:
    return {
        "id": batch.id,
        "stock_codes": json.loads(batch.stock_codes_json),
        "results": json.loads(batch.results_json) if batch.results_json is not None else None,
    }


@router.post("/api/watchlist/candidate-batches", status_code=202)
async def start_candidate_batch(
    body: WatchlistCandidateBatchCreate, tasks: BackgroundTasks, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    codes = list(dict.fromkeys(_parse_quote_code(code) for code in body.stock_codes))
    batch = WatchlistCandidateBatch(
        id=uuid4().hex, trade_date=_plan_day(), stock_codes_json=json.dumps(codes),
    )
    db.add(batch)
    await db.commit()
    tasks.add_task(_run_candidate_batch, batch.id, current_access.get())
    return _candidate_batch_payload(batch)


@router.get("/api/watchlist/candidate-batches/{batch_id}")
async def get_candidate_batch(
    batch_id: str, tasks: BackgroundTasks, response: Response, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    batch = await db.get(WatchlistCandidateBatch, batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="未找到这批候选任务，请重新提交")
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - _CANDIDATE_BATCH_LEASE
    payload = _candidate_batch_payload(batch)
    if batch.results_json is None and (batch.started_at is None or batch.started_at <= cutoff):
        # A status check can resume an interrupted batch after its processing lease expires.
        tasks.add_task(_run_candidate_batch, batch.id, current_access.get())
        await db.rollback()
    return payload


@router.post("/api/watchlist")
async def create_watchlist_plan(body: WatchlistCreate, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    code = _parse_quote_code(body.stock_code)
    if not _MAIN_BOARD_CODE.fullmatch(code) or "ST" in body.stock_name.upper() or not body.stock_name.strip():
        raise HTTPException(422, "预案仅支持沪深主板非 ST 股票")
    today = _plan_day()

    pc = to_decimal(body.prev_close)
    lu = calc_limit_up_price(pc)
    plan = WatchlistPlan(
        trade_date=today,
        stock_code=code,
        stock_name=body.stock_name.strip(),
        sector=body.sector.strip(),
        board_position=body.board_position,
        prev_close=pc,
        limit_up_price=lu,
        float_cap_yi=body.float_cap_yi,
        trigger_mode=body.trigger_mode,
        reason_tag=body.reason_tag,
        reason_source=body.reason_source,
        auction_status="PENDING",
        auction_note="手工录入，等待目标交易日竞价核对",
        is_active=True,
    )
    plan, _ = await _save_watchlist_plan(db, plan)
    return {
        "id": plan.id,
        "stock_code": plan.stock_code,
        "stock_name": plan.stock_name,
        "prev_close": float(plan.prev_close),
        "limit_up_price": float(plan.limit_up_price),
        "exact_limit_up_pct": calc_exact_limit_up_pct(plan.prev_close),
    }


@router.patch("/api/watchlist/{plan_id}")
async def update_watchlist_plan(
    plan_id: int, body: WatchlistUpdate, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    plan = await db.get(WatchlistPlan, plan_id)
    if not plan:
        raise HTTPException(status_code=404, detail="预案标的不存在")
    if body.trigger_mode is not None:
        if body.trigger_mode not in ("MODE_A_SWEEP", "MODE_B_SEAL"):
            raise HTTPException(status_code=400, detail="trigger_mode 须为 MODE_A_SWEEP 或 MODE_B_SEAL")
        plan.trigger_mode = body.trigger_mode
    if body.is_active is not None:
        if body.is_active and plan.auction_status not in ("PENDING", "VALID", "WARN_HIGH_OPEN"):
            raise HTTPException(409, "竞价核对未通过，不能启用该预案")
        plan.is_active = body.is_active
    if body.reason_tag is not None:
        plan.reason_tag = body.reason_tag
    await db.commit()
    if plan.is_active and plan.auction_status == "PENDING" and plan.trade_date == etf_board.plan_day():
        await remember_auction(current_access.get(), plan.trade_date, datetime.now(MARKET_TIMEZONE))
    return {"id": plan.id, "trigger_mode": plan.trigger_mode, "is_active": plan.is_active}


@router.delete("/api/watchlist/{plan_id}")
async def delete_watchlist_plan(plan_id: int, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    plan = await db.get(WatchlistPlan, plan_id)
    if not plan:
        raise HTTPException(status_code=404, detail="预案标的不存在")
    await db.delete(plan)
    await db.commit()
    return {"deleted": plan_id}


@router.post("/api/watchlist/sync-auction")
async def sync_auction_from_live_quotes(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """Pull real 09:25 opening price & volume ratio for today's watchlist and apply PRD 4.2 rules."""
    now = datetime.now(MARKET_TIMEZONE)
    today = now.date()
    res = await db.execute(select(WatchlistPlan).where(WatchlistPlan.trade_date == today))
    plans = list(res.scalars().all())
    if not plans:
        return {"total": 0, "checked": 0, "volume_ratio_count": 0, "status": "empty", "results": []}
    if not time(9, 25) <= now.time() < time(15) or today != etf_board.plan_day():
        return {"total": len(plans), "checked": 0, "volume_ratio_count": 0, "status": "not_ready", "results": []}

    codes = [plan.stock_code for plan in plans]
    # Reuse the scheduler/GET single flight. A slow backup may finish for the
    # next poll, but cannot hold this POST beyond the frontend request budget.
    jobs = market_service.auctions.request(codes, now, source="manual")
    if jobs:
        await asyncio.wait(jobs, timeout=12)
    if today != etf_board.plan_day():
        return {"total": len(plans), "checked": 0, "volume_ratio_count": 0, "status": "not_ready", "results": []}
    results = []
    volume_ratio_count = 0
    for plan in plans:
        observed = market_service.auctions.get(today, plan.stock_code)
        quote = observed.quote
        if observed.state != "ready" or quote is None:
            continue
        lu = calc_limit_up_price(quote.prev_close)
        if quote.open_price >= lu and observed.sealed is None:
            continue
        auction_pct, vol_ratio = quote.pct_change, quote.volume_ratio
        is_one_word = observed.sealed is True
        source = quote.source
        plan.prev_close = quote.prev_close
        plan.limit_up_price = lu
        plan.float_cap_yi = quote.float_cap_yi or plan.float_cap_yi
        status, note = evaluate_auction_snapshot(
            auction_pct=auction_pct,
            is_one_word_limit_up=is_one_word,
            vol_ratio=vol_ratio,
        )
        plan.auction_pct = auction_pct
        plan.auction_vol_ratio = vol_ratio
        plan.auction_status = status
        plan.auction_note = f"实盘同步（{source}）：{note}"
        plan.is_active = plan.is_active and status in ("VALID", "WARN_HIGH_OPEN")
        if vol_ratio is not None:
            volume_ratio_count += 1
        results.append(
            {
                "id": plan.id,
                "stock_code": plan.stock_code,
                "stock_name": plan.stock_name,
                "auction_pct": auction_pct,
                "status": status,
                "note": plan.auction_note,
            }
        )
    await db.commit()
    return {
        "total": len(plans),
        "checked": len(results),
        "volume_ratio_count": volume_ratio_count,
        "status": "complete" if len(results) == len(plans) else "partial" if results else "unavailable",
        "results": results,
    }


@router.get("/api/portfolio/exit-tracking")
async def read_exit_tracking(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    parameters = await get_exit_tracking_parameters(db)
    return {
        "parameters": parameters, "defaults": DEFAULT_EXIT_TRACKING, "csv_columns": CSV_COLUMNS,
        "limit_up_defensive_preset": {
            "exit_policy": "fixed_bracket", "fixed_exit": fixed_exit_parameters(),
            "selection": DEFENSIVE_LIMIT_UP_SELECTION.model_dump(mode="json"), "horizon_minutes": 30,
        },
    }


@router.put("/api/portfolio/exit-tracking")
async def update_exit_tracking(
    parameters: ExitTrackingParameters, db: AsyncSession = Depends(get_db),
) -> ExitTrackingParameters:
    await save_exit_tracking_parameters(db, parameters)
    return parameters


@router.post("/api/portfolio/exit-backtest")
@router.post("/api/backtests/exit")
async def exit_backtest(request: ExitBacktestRequest, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    baseline = await get_exit_tracking_parameters(db)
    await db.rollback()
    try:
        if request.source == "limit_up":
            histories, coverage = await prepare_limit_up_backtest(db, request, datetime.now(MARKET_TIMEZONE))
            return await run_in_threadpool(run_market_backtest, request, baseline, histories, coverage)
        if request.source == "positions":
            histories, coverage = await prepare_position_backtest(db, request, datetime.now(MARKET_TIMEZONE))
            return await run_in_threadpool(run_market_backtest, request, baseline, histories, coverage)
        return await run_in_threadpool(run_exit_backtest, request, baseline)
    except BacktestMarketUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except InsufficientMarketSamples as exc:
        raise HTTPException(status_code=422, detail={
            "message": str(exc),
            "coverage": exc.coverage.model_dump(mode="json"),
            "replay_id": exc.replay_id,
            "timeline_id": exc.timeline_id,
        }) from exc
    except ReplayExpired as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except (ValueError, csv.Error) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/backtests/exit/ledger")
async def read_comparison_ledger(timeline_id: str = Query(pattern=r"^[0-9a-f]{32}$")) -> Response:
    try:
        content = await run_in_threadpool(comparison_csv, timeline_id)
    except ReplayExpired as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(content, media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="short-comparison.csv"'})


@router.get("/api/backtests/exit/timeline")
async def read_exit_timeline(
    timeline_id: str = Query(pattern=r"^[0-9a-f]{32}$"),
    phase: TimelinePhase = "full",
    scheme: TimelineScheme = "experiment",
    sample_id: int | None = Query(default=None, ge=0),
) -> dict[str, Any]:
    try:
        if sample_id is not None:
            return await run_in_threadpool(build_stock_timeline, timeline_id, phase, scheme, sample_id)
        return await run_in_threadpool(build_timeline, timeline_id, phase, scheme)
    except ReplayExpired as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/api/positions")
async def list_positions(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    res = await db.execute(select(Position).where(Position.status == "OPEN").order_by(desc(Position.id)))
    positions = list(res.scalars().all())
    now = datetime.now(MARKET_TIMEZONE)
    market_service.request_orderbooks([p.stock_code for p in positions
        if not is_recent_book(market_service.live_orderbooks.get(normalize_stock_code(p.stock_code)), now)])

    snap = market_service.latest_snapshot
    now = datetime.now(MARKET_TIMEZONE)
    live_feed = market_service.scenario == "live_feed"
    tracking_parameters = await get_exit_tracking_parameters(db) if positions else DEFAULT_EXIT_TRACKING
    items = []
    missing = 0
    total_market_value = 0.0
    total_float_pnl = 0.0
    for p in positions:
        live = market_service.get_position_live_price(p.stock_code, p.prev_close, p.was_sealed_yesterday)
        book = market_service.live_orderbooks.get(normalize_stock_code(p.stock_code))
        if not live or not is_recent_book(book, now):
            missing += 1
            items.append({
                "id": p.id, "stock_code": p.stock_code, "stock_name": p.stock_name, "buy_date": str(p.buy_date),
                "buy_price": float(p.buy_price), "shares": p.shares, "prev_close": float(p.prev_close),
                "limit_up_price": float(p.limit_up_price), "was_sealed_yesterday": p.was_sealed_yesterday,
                "board_position": p.board_position, "trigger_mode": p.trigger_mode, "is_disciplined": p.is_disciplined,
                "violation_reason": p.violation_reason, "current_price": None, "open_price": None, "vwap": None,
                "market_value": None, "float_pnl": None, "float_pnl_pct": None,
                "quote_time": book.quote_at.replace(tzinfo=MARKET_TIMEZONE).isoformat() if book and book.quote_at else None,
                "exit_discipline": {"tier": "MISSING", "action": "WAIT_QUOTE", "open_pct": None,
                                    "current_pct": None, "below_vwap": None, "guidance": "报价过期或缺失，暂停估值与离场提醒"},
            })
            continue
        cur_price = live["current_price"]
        live_pc = live.get("prev_close", p.prev_close)
        live_lu = live.get("limit_up_price", p.limit_up_price)
        exit_eval = rule_engine.evaluate_next_day_exit(
            PositionExitTick(
                stock_code=p.stock_code,
                stock_name=p.stock_name,
                prev_close=live_pc,
                open_price=live["open_price"],
                current_price=cur_price,
                vwap=live["vwap"],
                limit_up_price=live_lu,
                was_sealed_yesterday=p.was_sealed_yesterday,
                current_time=now.time() if live_feed else time(9, 48),
            ),
            source_label=snap.data_source_label,
            use_debounce=False,
            parameters=tracking_parameters,
        )
        if live_feed:
            book = market_service.live_orderbooks.get(normalize_stock_code(p.stock_code))
            blocker = exit_tracking_blocker(now, p.buy_date, is_current_position_quote(book, now))
            if blocker is not None:
                exit_eval["action"], exit_eval["guidance"] = blocker
        mv = float(cur_price) * p.shares
        cost = float(p.buy_price) * p.shares
        float_pnl = round(mv - cost, 2)
        float_pnl_pct = round((float_pnl / cost) * 100.0, 2) if cost > 0 else 0.0
        total_market_value += mv
        total_float_pnl += float_pnl

        items.append(
            {
                "id": p.id,
                "stock_code": p.stock_code,
                "stock_name": p.stock_name,
                "buy_date": str(p.buy_date),
                "buy_price": float(p.buy_price),
                "shares": p.shares,
                "prev_close": float(p.prev_close),
                "limit_up_price": float(p.limit_up_price),
                "was_sealed_yesterday": p.was_sealed_yesterday,
                "board_position": p.board_position,
                "trigger_mode": p.trigger_mode,
                "is_disciplined": p.is_disciplined,
                "violation_reason": p.violation_reason,
                "quote_time": book.quote_at.replace(tzinfo=MARKET_TIMEZONE).isoformat(),
                "current_price": float(cur_price),
                "open_price": float(live["open_price"]),
                "vwap": float(live["vwap"]),
                "market_value": round(mv, 2),
                "float_pnl": float_pnl,
                "float_pnl_pct": float_pnl_pct,
                "exit_discipline": {
                    "tier": exit_eval["tier"],
                    "action": exit_eval["action"],
                    "open_pct": exit_eval["open_pct"],
                    "current_pct": exit_eval["current_pct"],
                    "below_vwap": exit_eval["below_vwap"],
                    "guidance": exit_eval["guidance"],
                },
            }
        )

    return {
        "missing_quotes": missing,
        "total_market_value": None if missing else round(total_market_value, 2),
        "total_float_pnl": None if missing else round(total_float_pnl, 2),
        "items": items,
    }


@router.post("/api/positions")
async def open_position(body: PositionCreate, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    analytics = await _get_analytics_summary(db)
    used_pos_pct = await _get_used_position_pct(db)
    capital = get_settings().default_account_capital
    snap = market_service.latest_snapshot
    now = datetime.now(MARKET_TIMEZONE)
    risk = evaluate_snapshot_risk(rule_engine, snap, now)

    order_value = body.buy_price * body.shares
    order_pct = (order_value / capital) * 100.0 if capital > 0 else 100.0
    available_cap = max(0, risk.total_pos_cap - int(used_pos_pct))
    effective_single_cap = calc_effective_single_pos_cap(
        risk.single_pos_cap, available_cap, analytics["cooling_off_active"]
    )

    violations: list[str] = []
    if entry_status(risk) == "data_missing":
        violations.append("行情风控数据未通过核验，未获开仓信号")
    elif risk.risk_p0_veto:
        violations.append("P0 大盘总闸门否决生效期间禁止开仓")
    if order_pct > effective_single_cap:
        violations.append(
            f"超出允许单票仓位上限（本次 {order_pct:.1f}% > 允许上限 {effective_single_cap}%）"
        )

    if violations and (not body.force_override or risk.risk_p0_veto):
        raise HTTPException(
            status_code=403,
            detail={
                "message": "风控拦截：" + "；".join(violations),
                "violations": violations,
                "effective_single_cap": effective_single_cap,
                "order_pct": round(order_pct, 1),
            },
        )

    pc = to_decimal(body.prev_close)
    pos = Position(
        stock_code=body.stock_code.strip(),
        stock_name=body.stock_name.strip(),
        buy_date=now.date(),
        buy_price=to_decimal(body.buy_price),
        shares=body.shares,
        prev_close=pc,
        limit_up_price=calc_limit_up_price(pc),
        was_sealed_yesterday=body.was_sealed_yesterday,
        board_position=body.board_position,
        trigger_mode=body.trigger_mode,
        emotion_temp_at_buy=(snap.emotion_temp if snap.scenario != "live_feed" or snap.live_breadth(now) else None),
        emotion_cycle_at_buy=risk.cycle_code,
        market_seal_rate_at_buy=snap.seal_rate,
        is_disciplined=len(violations) == 0,
        violation_reason="；".join(violations) if violations else None,
        status="OPEN",
    )
    db.add(pos)
    await db.commit()
    await db.refresh(pos)
    return {
        "id": pos.id,
        "is_disciplined": pos.is_disciplined,
        "violation_reason": pos.violation_reason,
    }


@router.post("/api/positions/{position_id}/close")
async def close_position(
    position_id: int, body: PositionClose, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    pos = await db.get(Position, position_id)
    if not pos or pos.status != "OPEN":
        raise HTTPException(status_code=404, detail="持仓不存在或已平仓")

    fees = calc_trade_fees(pos.buy_price, body.sell_price, pos.shares)
    log = TradeLog(
        stock_code=pos.stock_code,
        stock_name=pos.stock_name,
        trade_date=datetime.now(MARKET_TIMEZONE).date(),
        buy_price=pos.buy_price,
        sell_price=to_decimal(body.sell_price),
        shares=pos.shares,
        commission=fees.commission,
        transfer_fee=fees.transfer_fee,
        stamp_duty=fees.stamp_duty,
        fee_total=fees.fee_total,
        gross_pnl=fees.gross_pnl,
        net_pnl=fees.net_pnl,
        pnl_pct=fees.pnl_pct,
        emotion_temp=pos.emotion_temp_at_buy,
        emotion_cycle=pos.emotion_cycle_at_buy,
        market_seal_rate=pos.market_seal_rate_at_buy,
        board_position=pos.board_position,
        trigger_mode=pos.trigger_mode,
        was_broken_board=body.was_broken_board or (not pos.was_sealed_yesterday),
        is_disciplined=pos.is_disciplined,
        violation_reason=pos.violation_reason,
    )
    pos.status = "CLOSED"
    db.add(log)
    await db.commit()
    _invalidate_display_analytics()
    await db.refresh(log)
    return {
        "trade_id": log.id,
        "net_pnl": float(log.net_pnl),
        "pnl_pct": log.pnl_pct,
        "fee_total": float(log.fee_total),
    }


@router.get("/api/trades")
async def list_trades(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    res = await db.execute(select(TradeLog).order_by(desc(TradeLog.trade_date), desc(TradeLog.id)))
    trades = list(res.scalars().all())
    return {
        "items": [
            {
                "id": t.id,
                "stock_code": t.stock_code,
                "stock_name": t.stock_name,
                "trade_date": str(t.trade_date),
                "buy_price": float(t.buy_price),
                "sell_price": float(t.sell_price),
                "shares": t.shares,
                "commission": float(t.commission),
                "transfer_fee": float(t.transfer_fee),
                "stamp_duty": float(t.stamp_duty),
                "fee_total": float(t.fee_total),
                "gross_pnl": float(t.gross_pnl),
                "net_pnl": float(t.net_pnl),
                "pnl_pct": t.pnl_pct,
                "emotion_temp": t.emotion_temp,
                "emotion_cycle": t.emotion_cycle,
                "market_seal_rate": t.market_seal_rate,
                "board_position": t.board_position,
                "trigger_mode": t.trigger_mode,
                "was_broken_board": t.was_broken_board,
                "is_disciplined": t.is_disciplined,
                "violation_reason": t.violation_reason,
            }
            for t in trades
        ]
    }


@router.post("/api/trades")
async def create_trade_log(body: TradeLogCreate, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    snap = market_service.latest_snapshot
    risk = _current_risk_eval()
    fees = calc_trade_fees(body.buy_price, body.sell_price, body.shares)
    log = TradeLog(
        stock_code=body.stock_code.strip(),
        stock_name=body.stock_name.strip(),
        trade_date=datetime.now(MARKET_TIMEZONE).date(),
        buy_price=to_decimal(body.buy_price),
        sell_price=to_decimal(body.sell_price),
        shares=body.shares,
        commission=fees.commission,
        transfer_fee=fees.transfer_fee,
        stamp_duty=fees.stamp_duty,
        fee_total=fees.fee_total,
        gross_pnl=fees.gross_pnl,
        net_pnl=fees.net_pnl,
        pnl_pct=fees.pnl_pct,
        emotion_temp=snap.emotion_temp,
        emotion_cycle=risk.cycle_code,
        market_seal_rate=snap.seal_rate,
        board_position=body.board_position,
        trigger_mode=body.trigger_mode,
        was_broken_board=body.was_broken_board,
        is_disciplined=body.is_disciplined,
        violation_reason=body.violation_reason,
    )
    db.add(log)
    await db.commit()
    _invalidate_display_analytics()
    await db.refresh(log)
    return {"id": log.id, "net_pnl": float(log.net_pnl), "fee_total": float(log.fee_total)}


@router.get("/api/trades/analytics")
async def get_trade_analytics(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _get_display_analytics(db)


@router.get("/api/news")
async def list_news(
    event_id: int | None = Query(None, ge=1),
    event_type: Optional[str] = Query(None),
    stock_code: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    codes = await watched_codes(db) if current_access.get().allows("short") else set()
    stmt = select(NewsEvent).where(
        NewsEvent.external_id.is_not(None), or_(NewsEvent.priority != 1, NewsEvent.stock_code.in_(codes))
    ).order_by(desc(NewsEvent.published_at), desc(NewsEvent.id))
    if event_id is not None:
        stmt = stmt.where(NewsEvent.id == event_id)
    if event_type:
        stmt = stmt.where(NewsEvent.event_type == event_type)
    if stock_code:
        stmt = stmt.where(NewsEvent.stock_code == stock_code)
    if codes and event_id is None:
        # Keep recent announcements accessible even during a high-volume news cycle.
        announcements = (await db.scalars(stmt.where(NewsEvent.priority == 1).limit(80))).all()
        flashes = (await db.scalars(stmt.where(NewsEvent.priority == 2).limit(250 - len(announcements)))).all()
        events = sorted([*announcements, *flashes], key=lambda e: (e.published_at, e.id), reverse=True)
    else:
        events = (await db.scalars(stmt.limit(250))).all()
    return {"items": [serialize_news(e) for e in events], "sources": feed_health.view()}


@router.post("/api/news/sync")
async def sync_news_live(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    codes = sorted(await watched_codes(db)) if current_access.get().allows("short") else []
    await db.rollback()
    stats = await sync_live_news_and_announcements(db, codes)
    return {"codes_checked": codes, **stats}


def _visible_alerts(*, unread: bool):
    access = current_access.get()
    scope = and_(AlertHistory.account_id == access.account, AlertHistory.member_id == access.user,
                 AlertHistory.strategy.in_(["shared", *access.grant.strategies]))
    if not unread:
        return scope
    # Earlier scoped receipts have a channel summary but no explicit inbox flag.
    inbox = or_(AlertHistory.in_inbox.is_(True),
                and_(AlertHistory.in_inbox.is_(None), AlertHistory.channel_summary.startswith("站内")))
    return and_(scope, inbox, AlertHistory.read_at.is_(None))


@router.get("/api/alerts/unread")
async def unread_alerts(db: AsyncSession = Depends(get_db)) -> dict[str, int]:
    count = await db.scalar(select(func.count(AlertHistory.id)).where(_visible_alerts(unread=True)))
    return {"count": count or 0}


@router.post("/api/alerts/read")
async def read_alerts(body: ReadAlerts, db: AsyncSession = Depends(get_db)) -> dict[str, int]:
    # Mark only explicitly viewed IDs. A concurrently arriving alert must stay unread.
    statement = update(AlertHistory).where(
        _visible_alerts(unread=True), AlertHistory.id.in_(set(body.ids))
    ).values(read_at=datetime.now(timezone.utc).replace(tzinfo=None)).returning(AlertHistory.id)
    changed = list((await db.execute(statement)).scalars())
    await db.commit()
    if changed:
        await ws_manager.broadcast("inbox_changed", {"ids": changed}, recipient=current_access.get())
    return {"updated": len(changed)}


@router.get("/api/alerts/history")
async def list_alert_history(
    before: int | None = Query(None, gt=0, le=2_147_483_647), unread: bool = False,
    strategy: Literal["long", "short", "shared"] | None = None, db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    query = select(AlertHistory).where(_visible_alerts(unread=unread))
    if strategy:
        # Narrow the caller's visible records before taking the page, never widen their grant.
        query = query.where(AlertHistory.strategy == strategy)
    if before is not None:
        query = query.where(AlertHistory.id < before)
    rows = list(await db.scalars(query.order_by(desc(AlertHistory.id)).limit(51)))
    return {
        "before": rows[49].id if len(rows) > 50 else None,
        "items": [
            {
                "id": r.id,
                "unread": r.read_at is None and (r.in_inbox if r.in_inbox is not None
                                                else r.channel_summary.startswith("站内")),
                "level": r.level,
                "stock_code": r.stock_code,
                "stock_name": r.stock_name,
                "title": r.title,
                "body": r.body,
                "source_footer": r.source_footer,
                "target_url": r.target_url,
                "channel_summary": r.channel_summary,
                "delivery_status": r.delivery_status,
                "strategy": r.strategy,
                "error_detail": r.error_detail,
                "created_at": (
                    (r.created_at if r.created_at.tzinfo else r.created_at.replace(tzinfo=timezone.utc)).isoformat()
                    if r.created_at else None
                ),
            }
            for r in rows[:50]
        ]
    }


@router.get("/api/push/vapid-public-key")
async def get_vapid_public_key() -> dict[str, str]:
    return {"public_key": push_service.vapid_public_key}


@router.get("/api/push/subscriptions")
async def list_push_subscriptions(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    res = await db.execute(select(PushSubscription).order_by(desc(PushSubscription.id)))
    subs = list(res.scalars().all())
    return {
        "items": [
            {
                "id": s.id,
                "channel_type": s.channel_type,
                "endpoint": urlparse(s.endpoint).hostname if s.channel_type != "INBOX" else "",
                "strategy": s.strategy,
                "important_only": s.important_only,
                "news_keywords": json.loads(s.news_keywords_json or "[]"),
                "device_label": s.device_label,
                "sub_levels": json.loads(s.sub_levels_json or "{}"),
                "dnd_enabled": s.dnd_enabled,
                "dnd_start": s.dnd_start,
                "dnd_end": s.dnd_end,
                "is_active": s.is_active,
                "updated_at": s.updated_at.isoformat() if s.updated_at else None,
            }
            for s in subs
        ]
    }


@router.post("/api/push/subscriptions")
async def create_or_sync_subscription(
    body: PushSubscriptionCreate, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    viewer = current_access.get()
    strategy = body.strategy or ("both" if viewer.allows("short") and viewer.allows("long") else
                                 "short" if viewer.allows("short") else "long")
    _validate_strategy(strategy)
    if body.channel_type == "INBOX":
        endpoint = f"inbox://{viewer.account}/{viewer.user}"
    else:
        endpoint = body.endpoint
        if public_workspace() or not get_settings().external_push_enabled:
            raise HTTPException(403, "服务端尚未开放外部推送")
        if not allowed_endpoint(body.channel_type, endpoint):
            raise HTTPException(422, "仅支持已配置域名的 HTTPS 终端")
        if body.channel_type == "WEBPUSH" and not (
                body.p256dh and body.auth and push_service.vapid_private_key and push_service.vapid_public_key):
            raise HTTPException(422, "缺少 Web Push 订阅或稳定的 VAPID 密钥")
    sub = await db.scalar(select(PushSubscription).where(PushSubscription.endpoint == endpoint))
    synced = sub is not None
    if sub is None:
        sub = PushSubscription(endpoint=endpoint, channel_type=body.channel_type, strategy=strategy,
                               device_label=body.device_label, dnd_enabled=body.dnd_enabled,
                               dnd_start=body.dnd_start, dnd_end=body.dnd_end, important_only=body.important_only,
                               news_keywords_json=json.dumps(body.news_keywords, ensure_ascii=False),
                               sub_levels_json=json.dumps(body.sub_levels))
        db.add(sub)
    elif sub.channel_type != body.channel_type:
        raise HTTPException(409, "请核对已有订阅类型")
    # A browser resync must not override deliberate mutes, hours or disabled channels.
    sub.p256dh, sub.auth = body.p256dh, body.auth
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "该终端已绑定，请在原账户解除后重试") from exc
    return {"id": sub.id, "synced": synced}


def _validate_strategy(strategy: str) -> None:
    viewer = current_access.get()
    scopes = ("long", "short") if strategy == "both" else (strategy,)
    if not all(viewer.allows(name, "subscribe") for name in scopes):
        raise HTTPException(403, "当前账户未授予此策略的订阅权限")


@router.patch("/api/push/subscriptions/{sub_id}")
async def update_subscription(
    sub_id: int, body: PushSubscriptionUpdate, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    sub = await db.get(PushSubscription, sub_id)
    if not sub:
        raise HTTPException(status_code=404, detail="订阅不存在")
    if body.strategy is not None:
        _validate_strategy(body.strategy)
        sub.strategy = body.strategy
    if body.important_only is not None:
        sub.important_only = body.important_only
    if body.news_keywords is not None:
        sub.news_keywords_json = json.dumps(body.news_keywords, ensure_ascii=False)
    if body.device_label is not None:
        sub.device_label = body.device_label
    if body.sub_levels is not None:
        sub.sub_levels_json = json.dumps(body.sub_levels, ensure_ascii=False)
    if body.dnd_enabled is not None:
        sub.dnd_enabled = body.dnd_enabled
    if body.dnd_start is not None:
        sub.dnd_start = body.dnd_start
    if body.dnd_end is not None:
        sub.dnd_end = body.dnd_end
    if body.is_active is not None:
        sub.is_active = body.is_active
    await db.commit()
    return {"id": sub.id, "is_active": sub.is_active}


@router.delete("/api/push/subscriptions/{sub_id}")
async def delete_subscription(sub_id: int, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    sub = await db.get(PushSubscription, sub_id)
    if not sub:
        raise HTTPException(status_code=404, detail="订阅不存在")
    await db.delete(sub)
    await db.commit()
    return {"deleted": sub_id}


@router.post("/api/push/test")
async def send_test_push(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """Exercise only the initiating user's inbox with an actual published flash."""
    event = await db.scalar(select(NewsEvent).where(
        NewsEvent.priority == 2, NewsEvent.external_id.is_not(None),
    ).order_by(desc(NewsEvent.published_at)))
    if not event:
        raise HTTPException(409, "暂无可用于验证的快讯")
    signal = RuleSignal(
        level="NEWS", stock_code=None, stock_name=None,
        title="站内核验 · " + event.title[:220], body=(event.summary or event.title)[:400],
        source_footer=f"{event.source_name} · {event.published_at:%Y-%m-%d %H:%M}",
        target_url=f"/news?event={event.id}", signal_type="INBOX_CHECK", event_key=f"verify:{event.id}",
    )
    await db.rollback()
    return await push_service.dispatch_signal(signal, current_access.get(), "", inbox_only=True)


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await ws_manager.connect(websocket)
    remember_browser(current_access.get())
    try:
        await websocket.send_text(
            json.dumps(
                {"type": "market_overview", "data": public_overview()},
                ensure_ascii=False,
                default=str,
            )
        )
        while True:
            # Keep-alive / client ping listener
            msg = await websocket.receive_text()
            if not current_access.get().active:
                await websocket.close(code=1008)
                break
            if msg == "ping":
                remember_browser(current_access.get())
                await websocket.send_text(json.dumps({"type": "pong", "ts": datetime.now(MARKET_TIMEZONE).isoformat()}))
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        await ws_manager.disconnect(websocket)
