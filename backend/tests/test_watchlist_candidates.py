from __future__ import annotations

import asyncio
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import routes
from app.db.models import Base, WatchlistCandidateBatch, WatchlistPlan
from app.db.session import get_db
from app.services.market_data import MarketOverviewSnapshot


PLAN_DATE = date(2026, 12, 2)
SOURCE_DATE = date(2026, 12, 1)


class MarketClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 2, 0, 10, tzinfo=tz)


def candidate(code: str, name: str, sector: str = "机械设备") -> dict[str, str]:
    return {"code": code, "name": name, "sector": sector}


@pytest_asyncio.fixture
async def candidate_api(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'candidates.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    async def database():
        async with sessions() as session:
            yield session

    snapshot = MarketOverviewSnapshot(
        trade_date=SOURCE_DATE.isoformat(),
        updated_at="15:00:00",
        freshness_tag="非今日快照",
        data_source="eastmoney_live",
        data_source_label="实盘·东方财富主源",
        is_snapshot_delayed=True,
        scenario="live_feed",
        ladder=[
            {"streak": 3, "stocks": [
                candidate("600519", "贵州茅台", "酿酒行业"),
                candidate("300001", "创业板"),
                candidate("600100", "*ST测试"),
            ]},
            {"streak": 2, "stocks": [candidate("000603", "盛达资源", "有色金属")]},
        ],
    )
    monkeypatch.setattr(routes, "datetime", MarketClock)
    monkeypatch.setattr(routes.market_service, "scenario", "live_feed")
    monkeypatch.setattr(routes.market_service, "latest_snapshot", snapshot)

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_db] = database
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield client, sessions, snapshot
    finally:
        await engine.dispose()


def mock_quoted_close(
    monkeypatch,
    *,
    quote_at=datetime(2026, 12, 1, 15),
    reported_cap=650.0,
    reported_prev_close=Decimal("99.10"),
):
    book = SimpleNamespace(
        stock_name="贵州茅台",
        stock_code="600519",
        quote_at=quote_at,
        source="tencent_l5",
        prev_close=Decimal("99.10"),
        reported_prev_close=reported_prev_close,
        current_price=Decimal("110.25"),
        float_cap_yi=650.0,
        reported_float_cap_yi=reported_cap,
    )

    async def refresh(codes, *, quote_filter=None):
        assert quote_filter is not None
        return {code: book for code in codes if quote_filter(book)}

    mocked = AsyncMock(side_effect=refresh)
    monkeypatch.setattr(routes.market_service, "refresh_live_orderbooks", mocked)
    return mocked


@pytest.mark.asyncio
async def test_candidates_keep_prior_session_provenance_and_filter_ineligible_rows(candidate_api, monkeypatch):
    client, _, snapshot = candidate_api
    response = await client.get("/api/watchlist/candidates")
    assert response.status_code == 200
    result = response.json()
    assert result["trade_date"] == SOURCE_DATE.isoformat()
    assert result["updated_at"] == "15:00:00"
    assert "东方财富" in result["source"]
    assert [(item["stock_code"], item["streak"], item["in_watchlist"]) for item in result["items"]] == [
        ("600519", 3, False),
        ("000603", 2, False),
    ]

    snapshot.scenario = "launch_window"
    monkeypatch.setattr(routes.market_service, "scenario", "launch_window")
    assert (await client.get("/api/watchlist/candidates")).json()["items"] == []


@pytest.mark.asyncio
async def test_repeated_candidate_clicks_create_one_pending_plan(candidate_api, monkeypatch):
    client, sessions, _ = candidate_api
    mock_quoted_close(monkeypatch)
    request = {"stock_code": "600519"}
    responses = await asyncio.gather(
        client.post("/api/watchlist/from-candidate", json=request),
        client.post("/api/watchlist/from-candidate", json=request),
    )
    assert [response.status_code for response in responses] == [200, 200]
    assert responses[0].json()["id"] == responses[1].json()["id"]
    assert sorted(response.json()["already_added"] for response in responses) == [False, True]

    async with sessions() as session:
        plans = (await session.scalars(select(WatchlistPlan))).all()
    assert len(plans) == 1
    plan = plans[0]
    assert plan.trade_date == PLAN_DATE
    assert plan.stock_code == "600519"
    assert plan.stock_name == "贵州茅台"
    assert plan.prev_close == Decimal("110.25")
    assert plan.limit_up_price == Decimal("121.28")
    assert plan.auction_status == "PENDING"
    assert plan.trigger_mode == "MODE_B_SEAL"
    assert plan.is_active

    listed = (await client.get("/api/watchlist/candidates")).json()["items"]
    assert listed[0]["in_watchlist"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("quote_at", "reported_cap"), [
    (datetime(2026, 11, 30, 15, 8), 650.0),
    (datetime(2026, 12, 1, 15, 8), None),
])
async def test_candidate_rejects_unverified_price_or_market_cap(candidate_api, monkeypatch, quote_at, reported_cap):
    client, sessions, _ = candidate_api
    mock_quoted_close(monkeypatch, quote_at=quote_at, reported_cap=reported_cap)
    response = await client.post("/api/watchlist/from-candidate", json={"stock_code": "600519"})
    assert response.status_code == 503
    async with sessions() as session:
        assert (await session.scalars(select(WatchlistPlan))).all() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("reported_prev_close", [Decimal("98.32"), None])
async def test_same_day_candidate_requires_reported_previous_close(candidate_api, monkeypatch, reported_prev_close):
    class MarketMorning(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 2, 10, tzinfo=tz)

    client, sessions, _ = candidate_api
    monkeypatch.setattr(routes, "datetime", MarketMorning)
    mock_quoted_close(
        monkeypatch,
        quote_at=datetime(2026, 12, 2, 9, 59),
        reported_prev_close=reported_prev_close,
    )
    response = await client.post("/api/watchlist/from-candidate", json={"stock_code": "600519"})
    async with sessions() as session:
        plan = await session.scalar(select(WatchlistPlan))
    if reported_prev_close is None:
        assert response.status_code == 503
        assert plan is None
    else:
        assert response.status_code == 200
        assert plan.prev_close == reported_prev_close


@pytest.mark.asyncio
async def test_manual_and_candidate_accept_more_than_five_daily_plans(candidate_api, monkeypatch):
    client, sessions, _ = candidate_api
    mock_quoted_close(monkeypatch)
    for code in ("600100", "600101", "600102", "600103", "600104", "600105"):
        manual = await client.post("/api/watchlist", json={
            "stock_code": code, "stock_name": "测试标的", "prev_close": 10,
        })
        assert manual.status_code == 200, manual.text

    candidate = await client.post("/api/watchlist/from-candidate", json={"stock_code": "600519"})
    assert candidate.status_code == 200, candidate.text
    assert candidate.json()["already_added"] is False
    retry = await client.post("/api/watchlist/from-candidate", json={"stock_code": "600519"})
    assert retry.status_code == 200, retry.text
    assert retry.json()["already_added"] is True
    assert retry.json()["id"] == candidate.json()["id"]
    async with sessions() as session:
        assert len((await session.scalars(select(WatchlistPlan))).all()) == 7


@pytest.mark.asyncio
async def test_candidate_batch_reads_quotes_once_and_keeps_partial_results(candidate_api, monkeypatch):
    client, sessions, snapshot = candidate_api
    monkeypatch.setattr(routes, "AsyncSessionLocal", sessions)
    snapshot.ladder[1]["stocks"].append(candidate("600001", "待核验标的"))
    manual = await client.post("/api/watchlist", json={
        "stock_code": "000603", "stock_name": "盛达资源", "prev_close": 10,
    })
    assert manual.status_code == 200
    quote = SimpleNamespace(
        quote_at=datetime(2026, 12, 1, 15), current_price=Decimal("110.25"),
        reported_float_cap_yi=650.0, stock_name="贵州茅台",
    )

    async def refresh(codes, *, quote_filter):
        assert codes == ["600519", "600001"]
        assert quote_filter(quote)
        return {"600519": quote}

    quotes = AsyncMock(side_effect=refresh)
    monkeypatch.setattr(routes.market_service, "refresh_live_orderbooks", quotes)

    response = await client.post("/api/watchlist/candidate-batches", json={
        "stock_codes": ["600519.SH", "000603", "600519", "600001", "300001"],
    })
    assert response.status_code == 202
    batch = response.json()
    assert batch["results"] is None
    assert batch["stock_codes"] == ["600519", "000603", "600001", "300001"]

    status = await client.get(f"/api/watchlist/candidate-batches/{batch['id']}")
    results = status.json()["results"]
    assert results[0]["already_added"] is False
    assert results[1]["already_added"] is True
    assert results[2]["status_code"] == 503
    assert results[3]["status_code"] == 404
    quotes.assert_awaited_once()
    async with sessions() as session:
        plan = await session.get(WatchlistPlan, results[0]["id"])
        assert plan.auction_status == "PENDING"
        assert plan.prev_close == Decimal("110.25")


@pytest.mark.asyncio
@pytest.mark.parametrize("batch_date", [PLAN_DATE, SOURCE_DATE])
async def test_candidate_batch_status_resumes_expired_attempt(candidate_api, monkeypatch, batch_date):
    client, sessions, _ = candidate_api
    monkeypatch.setattr(routes, "AsyncSessionLocal", sessions)
    quotes = mock_quoted_close(monkeypatch)
    async with sessions.begin() as session:
        session.add(WatchlistCandidateBatch(
            id="interrupted-batch", trade_date=batch_date,
            stock_codes_json='["600519"]', started_at=datetime(2026, 12, 1),
        ))

    path = "/api/watchlist/candidate-batches/interrupted-batch"
    assert (await client.get(path)).json()["results"] is None
    result = (await client.get(path)).json()["results"][0]
    if batch_date == PLAN_DATE:
        assert result["already_added"] is False
        quotes.assert_awaited_once()
    else:
        assert "日期已切换" in result["error"]
        quotes.assert_not_awaited()
