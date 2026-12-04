from __future__ import annotations

import asyncio
import csv
import json
import logging
import math
import re
from dataclasses import asdict, replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional
from uuid import uuid4

import httpx
from cachetools import TTLCache
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool
from sqlalchemy import desc, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import (
    AuctionCheckItem,
    PositionClose,
    PositionCreate,
    PushSubscriptionCreate,
    PushSubscriptionUpdate,
    ScenarioSwitchRequest,
    TradeLogCreate,
    WatchlistCandidateBatchCreate,
    WatchlistCandidateCreate,
    WatchlistCreate,
    WatchlistUpdate,
)
from app.config import get_settings
from app.db.models import AlertHistory, NewsEvent, Position, PushSubscription, TradeLog, WatchlistCandidateBatch, WatchlistPlan
from app.db.position_tracking import get_exit_tracking_parameters, save_exit_tracking_parameters
from app.db.session import AsyncSessionLocal, get_db
from app.engine.calculator import (
    calc_effective_single_pos_cap,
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
from app.engine.exit_timeline import TimelinePhase, TimelineScheme, build_stock_timeline, build_timeline
from app.engine.position_tracking import DEFAULT_EXIT_TRACKING, ExitTrackingParameters, exit_tracking_blocker, is_exit_tracking_time
from app.engine.rules import MarketRiskEvaluation, PositionExitTick, RuleEngine, RuleSignal
from app.services.adapters import LiveOrderbookSnapshot, normalize_stock_code, search_a_share_symbols
from app.services.market_data import MARKET_TIMEZONE, MarketDataService, evaluate_snapshot_risk, is_current_position_quote
from app.services.news_service import sync_live_news_and_announcements
from app.services.limit_up_backtest import prepare_limit_up_backtest
from app.services.portfolio_backtest import BacktestMarketUnavailable, prepare_position_backtest
from app.services.push_service import push_service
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
    key = (db.get_bind(), get_settings().default_account_capital)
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
    return {
        "status": "ok",
        "ws_clients": ws_manager.active_count,
        "scenario": market_service.scenario,
        "data_source": market_service.latest_snapshot.data_source,
        "timestamp": datetime.now().isoformat(),
    }


@router.get("/api/market/overview")
async def get_market_overview(response: Response, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    today = datetime.now(MARKET_TIMEZONE).date()
    wl_res = await db.execute(
        select(WatchlistPlan).where(WatchlistPlan.trade_date == today)
    )
    plans = list(wl_res.scalars().all())
    valid_plans_count = sum(1 for p in plans if p.is_active and p.auction_status in ("VALID", "WARN_HIGH_OPEN"))

    analytics = await _get_display_analytics(db)
    used_pos_pct = await _get_used_position_pct(db)
    snap = market_service.latest_snapshot
    risk = _current_risk_eval()
    available_cap = max(0, risk.total_pos_cap - int(used_pos_pct))
    effective_single_cap = calc_effective_single_pos_cap(
        risk.single_pos_cap, available_cap, analytics["cooling_off_active"]
    )

    payload = asdict(snap)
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
    return quote


@router.get("/api/quotes/search")
async def search_quotes(q: str = Query(..., min_length=1, max_length=32)) -> dict[str, Any]:
    query = q.strip()
    if not query:
        raise HTTPException(status_code=422, detail="请输入股票简称或代码")
    try:
        async with httpx.AsyncClient() as client:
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
    c_norm = normalize_stock_code(code)
    fallback_name = None
    fallback_pc = None
    if not is_index:
        wl = await db.scalar(
            select(WatchlistPlan).where(WatchlistPlan.stock_code == c_norm).order_by(desc(WatchlistPlan.id))
        )
        if wl:
            fallback_name = wl.stock_name
            fallback_pc = float(wl.prev_close)
    return await market_service.get_kline_data(
        code=code,
        period=period,
        limit=limit,
        is_index=is_index,
        fallback_name=fallback_name,
        fallback_prev_close=fallback_pc,
    )


@router.get("/api/watchlist")
async def list_watchlist(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    today = datetime.now(MARKET_TIMEZONE).date()
    res = await db.execute(
        select(WatchlistPlan).where(WatchlistPlan.trade_date == today).order_by(WatchlistPlan.id.asc())
    )
    plans = list(res.scalars().all())
    if market_service.scenario == "live_feed" and plans:
        missing = [
            p.stock_code
            for p in plans
            if normalize_stock_code(p.stock_code) not in market_service.live_orderbooks
        ]
        if missing:
            await market_service.refresh_live_orderbooks(missing)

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
                NewsEvent.event_type == "ANNOUNCEMENT_RISK",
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
                    "published_at": ev.published_at.isoformat(),
                    "origin_url": ev.origin_url,
                }
            )

    items: list[dict[str, Any]] = []
    for idx, p in enumerate(plans):
        auction_pending = p.auction_status == "PENDING"
        tick, ob_extra = market_service.build_watchlist_live_tick(
            stock_code=p.stock_code,
            stock_name=p.stock_name,
            prev_close=p.prev_close,
            float_cap_yi=p.float_cap_yi,
            sector=p.sector,
            trigger_mode=p.trigger_mode,
            is_active=p.is_active and not auction_pending,
            index_in_list=idx,
        )
        if auction_pending:
            # The latest order book may still be from the previous session before the open.
            tick = replace(tick, prev_close=p.prev_close, limit_up_price=p.limit_up_price, float_cap_yi=p.float_cap_yi)
        eval_res = rule_engine.evaluate_watchlist_tick(
            tick=tick,
            risk=risk,
            broken_rate=snap.broken_rate,
            effective_single_cap=effective_single_cap,
            source_label=snap.data_source_label,
            use_debounce=True,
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
                "auction_pct": p.auction_pct,
                "auction_vol_ratio": p.auction_vol_ratio,
                "auction_status": p.auction_status,
                "auction_note": p.auction_note,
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
                    "status": eval_res["status"],
                    "reverse_veto_reason": eval_res["reverse_veto_reason"],
                    "p0_blocked": eval_res["p0_blocked"],
                    "bids": ob_extra["bids"],
                    "asks": ob_extra["asks"],
                    "orderbook_source": ob_extra["orderbook_source"],
                    "quote_time": ob_extra["quote_time"],
                },
            }
        )

    return {
        "trade_date": today.isoformat(),
        "risk": asdict(risk),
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
        if new_plan.trade_date != datetime.now(MARKET_TIMEZONE).date():
            raise HTTPException(status_code=409, detail="北京时间日期已切换，请刷新后重试")
        stored = await _stage_watchlist_plans(db, new_plan.trade_date, [new_plan])
    return stored[0]


def _watchlist_candidates(today: date) -> tuple[date | None, dict[str, dict[str, Any]], str]:
    snap = market_service.latest_snapshot
    if market_service.scenario != "live_feed" or snap.scenario != "live_feed" or not snap.ladder:
        return None, {}, ""
    try:
        source_date = date.fromisoformat(snap.trade_date)
    except ValueError:
        return None, {}, ""
    if source_date > today:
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
    source = "扶摇涨停池" if snap.pools_source == "fuyao_pools" else "东方财富涨停池"
    return source_date, candidates, source


@router.get("/api/watchlist/candidates")
async def list_watchlist_candidates(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    today = datetime.now(MARKET_TIMEZONE).date()
    source_date, candidates, source = _watchlist_candidates(today)
    updated_at = market_service.latest_snapshot.updated_at if source_date else ""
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

    books = await market_service.refresh_live_orderbooks(pending, quote_filter=usable_quote)
    new_plans = []
    for code in pending:
        book = books.get(code)
        candidate = candidates[code]
        if book is None or not usable_quote(book):
            results[code] = {
                "stock_code": code, "stock_name": candidate["stock_name"],
                "error": "缺少可核实的昨收或流通市值", "status_code": 503,
            }
            continue

        prev_close = _candidate_reference_close(book, source_date, today)
        assert prev_close is not None and book.reported_float_cap_yi is not None
        new_plans.append(WatchlistPlan(
            trade_date=today,
            stock_code=code,
            stock_name=(book.stock_name.strip() or candidate["stock_name"])[:64],
            sector=candidate["sector"][:64],
            board_position="连板",
            prev_close=prev_close,
            limit_up_price=calc_limit_up_price(prev_close),
            float_cap_yi=round(book.reported_float_cap_yi, 2),
            trigger_mode="MODE_B_SEAL",
            reason_tag=f"{candidate['streak']} 连板 · 行情日期 {source_date.isoformat()}",
            reason_source=source,
            auction_status="PENDING",
            auction_note="由实盘连板候选加入，等待当日竞价核对",
            is_active=True,
        ))
    return new_plans, results


@router.post("/api/watchlist/from-candidate")
async def add_watchlist_candidate(
    body: WatchlistCandidateCreate, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    code = _parse_quote_code(body.stock_code)
    today = datetime.now(MARKET_TIMEZONE).date()
    plans, results = await _prepare_candidate_plans(db, [code], today)
    if plans:
        plan, already_added = await _save_watchlist_plan(db, plans[0])
        return _candidate_result(code, plan, already_added)
    result = results[code]
    if "error" in result:
        raise HTTPException(status_code=result["status_code"], detail=result["error"])
    return result


_CANDIDATE_BATCH_LEASE = timedelta(seconds=60)


async def _run_candidate_batch(batch_id: str) -> None:
    started_at = datetime.now(timezone.utc).replace(tzinfo=None)
    async with AsyncSessionLocal() as db:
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
        if day == datetime.now(MARKET_TIMEZONE).date():
            try:
                async with asyncio.timeout(30):
                    plans, results = await _prepare_candidate_plans(db, codes, day)
            except Exception:
                logger.exception("Unable to prepare watchlist batch %s", batch_id)
                await db.rollback()

        async with db.begin():
            await _lock_watchlist_writes(db)
            batch = await db.get(WatchlistCandidateBatch, batch_id, with_for_update=True)
            if batch is None or batch.started_at != started_at or batch.results_json is not None:
                return
            error = "处理失败，请稍后重试"
            if day != datetime.now(MARKET_TIMEZONE).date():
                error = "北京时间日期已切换，请重新加入今日预案"
                results.clear()
            elif plans:
                stored = await _stage_watchlist_plans(db, day, plans)
                results.update({plan.stock_code: _candidate_result(plan.stock_code, plan, duplicate)
                                for plan, duplicate in stored})
            batch.results_json = json.dumps([
                results.get(code, {"stock_code": code, "error": error}) for code in codes
            ], ensure_ascii=False)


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
        id=uuid4().hex, trade_date=datetime.now(MARKET_TIMEZONE).date(), stock_codes_json=json.dumps(codes),
    )
    db.add(batch)
    await db.commit()
    tasks.add_task(_run_candidate_batch, batch.id)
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
        tasks.add_task(_run_candidate_batch, batch.id)
        await db.rollback()
    return payload


@router.post("/api/watchlist")
async def create_watchlist_plan(body: WatchlistCreate, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    code = _parse_quote_code(body.stock_code)
    today = datetime.now(MARKET_TIMEZONE).date()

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
        auction_status="VALID",
        auction_note="手工录入有效预案池（精确涨停价已按交易所规则预计算）",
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
        plan.is_active = body.is_active
    if body.reason_tag is not None:
        plan.reason_tag = body.reason_tag
    await db.commit()
    return {"id": plan.id, "trigger_mode": plan.trigger_mode, "is_active": plan.is_active}


@router.delete("/api/watchlist/{plan_id}")
async def delete_watchlist_plan(plan_id: int, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    plan = await db.get(WatchlistPlan, plan_id)
    if not plan:
        raise HTTPException(status_code=404, detail="预案标的不存在")
    await db.delete(plan)
    await db.commit()
    return {"deleted": plan_id}


@router.post("/api/watchlist/auction-check")
async def run_auction_check(
    items: list[AuctionCheckItem], db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    results = []
    for item in items:
        plan = await db.get(WatchlistPlan, item.plan_id)
        if not plan:
            continue
        status, note = evaluate_auction_snapshot(
            auction_pct=item.auction_pct,
            is_one_word_limit_up=item.is_one_word_limit_up,
            vol_ratio=item.vol_ratio,
        )
        plan.auction_pct = item.auction_pct
        plan.auction_vol_ratio = item.vol_ratio
        plan.auction_status = status
        plan.auction_note = note
        plan.is_active = status in ("VALID", "WARN_HIGH_OPEN")
        results.append({"id": plan.id, "stock_name": plan.stock_name, "status": status, "note": note})
    await db.commit()
    return {"checked": len(results), "results": results}


@router.post("/api/watchlist/sync-auction")
async def sync_auction_from_live_quotes(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """Pull real 09:25 opening price & volume ratio for today's watchlist and apply PRD 4.2 rules."""
    now = datetime.now(MARKET_TIMEZONE)
    today = now.date()
    res = await db.execute(select(WatchlistPlan).where(WatchlistPlan.trade_date == today))
    plans = list(res.scalars().all())
    if not plans:
        return {"total": 0, "checked": 0, "volume_ratio_count": 0, "status": "empty", "results": []}
    if now.time() < time(9, 25):
        return {"total": len(plans), "checked": 0, "volume_ratio_count": 0, "status": "not_ready", "results": []}

    codes = list(dict.fromkeys(normalize_stock_code(plan.stock_code) for plan in plans))
    auction_quotes = await market_service.fetch_final_auction_quotes(codes)
    needs_orderbook = [
        code for code in codes if code not in auction_quotes
        or auction_quotes[code].open_price >= calc_limit_up_price(auction_quotes[code].prev_close)
    ]
    orderbooks = await market_service.refresh_live_orderbooks(needs_orderbook, auction_date=today)
    results = []
    volume_ratio_count = 0
    for plan in plans:
        code = normalize_stock_code(plan.stock_code)
        quote = auction_quotes.get(code)
        ob = orderbooks.get(code)
        auction_book = ob if ob and ob.quote_at and ob.quote_at.time() < time(9, 30) else None
        if quote is not None:
            prev_close = quote.prev_close
            lu = calc_limit_up_price(prev_close)
            opened_at_limit = quote.open_price >= lu
            if opened_at_limit and auction_book is None:
                # A later order book cannot establish whether the auction was sealed.
                continue
            is_one_word = opened_at_limit and auction_book is not None and auction_book.ask1_amount_wan == 0.0
            auction_pct = quote.pct_change
            vol_ratio = quote.volume_ratio
            float_cap_yi = quote.float_cap_yi
            source = "扶摇竞价"
        else:
            if ob is None or ob.prev_close <= 0 or ob.reported_open_price is None:
                continue
            prev_close = ob.prev_close
            lu = calc_limit_up_price(prev_close)
            opened_at_limit = ob.reported_open_price >= lu
            if opened_at_limit and auction_book is None:
                continue
            auction_pct = round(float(((ob.reported_open_price - prev_close) / prev_close) * Decimal("100")), 2)
            is_one_word = opened_at_limit and auction_book is not None and auction_book.ask1_amount_wan == 0.0
            vol_ratio = auction_book.vol_ratio if auction_book is not None else None
            float_cap_yi = ob.float_cap_yi
            source = ob.source
        plan.prev_close = prev_close
        plan.limit_up_price = lu
        plan.float_cap_yi = float_cap_yi or plan.float_cap_yi
        status, note = evaluate_auction_snapshot(
            auction_pct=auction_pct,
            is_one_word_limit_up=is_one_word,
            vol_ratio=vol_ratio,
        )
        plan.auction_pct = auction_pct
        plan.auction_vol_ratio = vol_ratio
        plan.auction_status = status
        plan.auction_note = f"实盘同步（{source}）：{note}"
        plan.is_active = status in ("VALID", "WARN_HIGH_OPEN")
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
    if market_service.scenario == "live_feed" and positions:
        tracking_codes = {
            normalize_stock_code(p.stock_code) for p in positions
            if p.buy_date < now.date() and is_exit_tracking_time(now)
        }
        books = market_service.live_orderbooks
        missing = [
            code for code in {normalize_stock_code(p.stock_code) for p in positions}
            if code not in books or (code in tracking_codes and not is_current_position_quote(books.get(code), now))
        ]
        if missing:
            await market_service.refresh_live_orderbooks(
                missing, quote_filter=lambda book: book.stock_code not in tracking_codes
                or is_current_position_quote(book, datetime.now(MARKET_TIMEZONE)),
            )

    snap = market_service.latest_snapshot
    now = datetime.now(MARKET_TIMEZONE)
    live_feed = market_service.scenario == "live_feed"
    tracking_parameters = await get_exit_tracking_parameters(db) if positions else DEFAULT_EXIT_TRACKING
    items = []
    total_market_value = 0.0
    total_float_pnl = 0.0
    for p in positions:
        live = market_service.get_position_live_price(p.stock_code, p.prev_close, p.was_sealed_yesterday)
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
        "total_market_value": round(total_market_value, 2),
        "total_float_pnl": round(total_float_pnl, 2),
        "items": items,
    }


@router.post("/api/positions")
async def open_position(body: PositionCreate, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    risk = _current_risk_eval()
    snap = market_service.latest_snapshot
    analytics = await _get_analytics_summary(db)
    used_pos_pct = await _get_used_position_pct(db)
    capital = get_settings().default_account_capital

    order_value = body.buy_price * body.shares
    order_pct = (order_value / capital) * 100.0 if capital > 0 else 100.0
    available_cap = max(0, risk.total_pos_cap - int(used_pos_pct))
    effective_single_cap = calc_effective_single_pos_cap(
        risk.single_pos_cap, available_cap, analytics["cooling_off_active"]
    )

    violations: list[str] = []
    if risk.risk_p0_veto:
        violations.append("P0 大盘总闸门否决生效期间禁止开仓")
    if order_pct > effective_single_cap:
        violations.append(
            f"超出允许单票仓位上限（本次 {order_pct:.1f}% > 允许上限 {effective_single_cap}%）"
        )

    if violations and not body.force_override:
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
        buy_date=datetime.now(MARKET_TIMEZONE).date(),
        buy_price=to_decimal(body.buy_price),
        shares=body.shares,
        prev_close=pc,
        limit_up_price=calc_limit_up_price(pc),
        was_sealed_yesterday=body.was_sealed_yesterday,
        board_position=body.board_position,
        trigger_mode=body.trigger_mode,
        emotion_temp_at_buy=snap.emotion_temp,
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
        trade_date=date.today(),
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
        trade_date=date.today(),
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
    event_type: Optional[str] = Query(None),
    stock_code: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(NewsEvent).order_by(NewsEvent.priority.asc(), desc(NewsEvent.published_at))
    if event_type:
        stmt = stmt.where(NewsEvent.event_type == event_type)
    if stock_code:
        stmt = stmt.where(NewsEvent.stock_code == stock_code)
    res = await db.execute(stmt.limit(50))
    events = list(res.scalars().all())
    return {
        "items": [
            {
                "id": e.id,
                "stock_code": e.stock_code,
                "stock_name": e.stock_name,
                "event_type": e.event_type,
                "risk_tags": json.loads(e.risk_tags_json or "[]"),
                "source_name": e.source_name,
                "published_at": e.published_at.isoformat(),
                "title": e.title,
                "summary": e.summary,
                "origin_url": e.origin_url,
                "priority": e.priority,
            }
            for e in events
        ]
    }


@router.post("/api/news/sync")
async def sync_news_live(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """Pull live EastMoney company announcements for watchlist/positions and 7x24 fast news."""
    today = datetime.now(MARKET_TIMEZONE).date()
    wl_res = await db.execute(select(WatchlistPlan.stock_code).where(WatchlistPlan.trade_date == today))
    pos_res = await db.execute(select(Position.stock_code).where(Position.status == "OPEN"))
    codes = list({c for c in list(wl_res.scalars().all()) + list(pos_res.scalars().all()) if c})
    if not codes:
        codes = ["000603", "601100", "002472"]
    stats = await sync_live_news_and_announcements(db, codes)
    return {"codes_checked": codes, **stats}


@router.get("/api/alerts/history")
async def list_alert_history(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    res = await db.execute(select(AlertHistory).order_by(desc(AlertHistory.id)).limit(50))
    rows = list(res.scalars().all())
    return {
        "items": [
            {
                "id": r.id,
                "level": r.level,
                "stock_code": r.stock_code,
                "stock_name": r.stock_name,
                "title": r.title,
                "body": r.body,
                "source_footer": r.source_footer,
                "target_url": r.target_url,
                "channel_summary": r.channel_summary,
                "delivery_status": r.delivery_status,
                "error_detail": r.error_detail,
                "created_at": (
                    (r.created_at if r.created_at.tzinfo else r.created_at.replace(tzinfo=timezone.utc)).isoformat()
                    if r.created_at else None
                ),
            }
            for r in rows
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
                "endpoint": s.endpoint,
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
    existing = await db.scalar(
        select(PushSubscription).where(PushSubscription.endpoint == body.endpoint)
    )
    if existing:
        existing.p256dh = body.p256dh
        existing.auth = body.auth
        existing.device_label = body.device_label
        existing.sub_levels_json = json.dumps(body.sub_levels, ensure_ascii=False)
        existing.dnd_enabled = body.dnd_enabled
        existing.dnd_start = body.dnd_start
        existing.dnd_end = body.dnd_end
        existing.is_active = True
        await db.commit()
        return {"id": existing.id, "synced": True}

    sub = PushSubscription(
        channel_type=body.channel_type,
        endpoint=body.endpoint,
        p256dh=body.p256dh,
        auth=body.auth,
        device_label=body.device_label,
        sub_levels_json=json.dumps(body.sub_levels, ensure_ascii=False),
        dnd_enabled=body.dnd_enabled,
        dnd_start=body.dnd_start,
        dnd_end=body.dnd_end,
        is_active=True,
    )
    db.add(sub)
    await db.commit()
    await db.refresh(sub)
    return {"id": sub.id, "synced": False}


@router.patch("/api/push/subscriptions/{sub_id}")
async def update_subscription(
    sub_id: int, body: PushSubscriptionUpdate, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    sub = await db.get(PushSubscription, sub_id)
    if not sub:
        raise HTTPException(status_code=404, detail="订阅不存在")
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
async def send_test_push() -> dict[str, Any]:
    now_str = datetime.now(MARKET_TIMEZONE).strftime("%H:%M:%S")
    snap = market_service.latest_snapshot
    test_signal = RuleSignal(
        level="P2",
        stock_code="000603",
        stock_name="盛达资源",
        title="【测试通知·模式B】盛达资源（000603）触及精准涨停价",
        body="现价 15.75（+9.99%）｜封单 4,280万｜大盘炸板率 23.8%（允许）｜建议单票仓位 ≤ 20%",
        source_footer=f"行情源：{snap.data_source_label} · {now_str}｜题材归因：有色金属",
        target_url="/watchlist?code=000603",
        signal_type="TEST_PUSH",
    )
    return await push_service.dispatch_signal(test_signal)


@router.post("/api/sim/scenario")
async def switch_scenario(
    body: ScenarioSwitchRequest, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    try:
        snap = market_service.set_scenario(body.scenario)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if body.scenario == "live_feed":
        snap = await market_service.refresh_market_snapshot()
        today = datetime.now(MARKET_TIMEZONE).date()
        wl_res = await db.execute(select(WatchlistPlan.stock_code).where(WatchlistPlan.trade_date == today))
        pos_res = await db.execute(select(Position.stock_code).where(Position.status == "OPEN"))
        codes = list({c for c in list(wl_res.scalars().all()) + list(pos_res.scalars().all()) if c})
        if codes:
            await market_service.refresh_live_orderbooks(codes)

    risk = _current_risk_eval()
    await ws_manager.broadcast("market_overview", asdict(snap))
    return {"scenario": snap.scenario, "risk": asdict(risk), "data_source": snap.data_source}


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await ws_manager.connect(websocket)
    try:
        await websocket.send_text(
            json.dumps(
                {"type": "market_overview", "data": asdict(market_service.latest_snapshot)},
                ensure_ascii=False,
                default=str,
            )
        )
        while True:
            # Keep-alive / client ping listener
            msg = await websocket.receive_text()
            if msg == "ping":
                await websocket.send_text(json.dumps({"type": "pong", "ts": datetime.now().isoformat()}))
    except WebSocketDisconnect:
        await ws_manager.disconnect(websocket)
    except Exception:
        await ws_manager.disconnect(websocket)
