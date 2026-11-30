from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import market_service, router, rule_engine
from app.config import get_settings
from app.db.session import AsyncSessionLocal, init_db
from app.services.push_service import push_service
from app.services.seed_data import seed_demo_data_if_empty
from app.services.ws_manager import ws_manager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def _scheduled_market_tick() -> None:
    """Single-flight periodic market refresh + P0 gate transition check + WS broadcast."""
    try:
        snap = await market_service.refresh_market_snapshot()
        risk = rule_engine.evaluate_market_p0(
            broken_rate=snap.broken_rate,
            limit_down_count=snap.limit_down_count,
            yesterday_lu_big_loss_ratio=snap.yesterday_lu_big_loss_ratio,
            emotion_temp=snap.emotion_temp,
        )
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


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    await init_db()
    async with AsyncSessionLocal() as session:
        await seed_demo_data_if_empty(session)

    push_service.start()

    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        _scheduled_market_tick,
        "interval",
        seconds=settings.market_poll_seconds,
        id="market_poll",
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    logger.info("Zhunban backend started (single-worker async monolith)")

    try:
        yield
    finally:
        scheduler.shutdown(wait=False)
        await push_service.stop()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="1.2.0",
        lifespan=lifespan,
    )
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
