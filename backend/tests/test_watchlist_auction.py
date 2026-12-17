"""Opening auction: isolated ASGI + in-memory SQL, no external calls or app database."""
import asyncio
import logging
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import access as auth, main
from app.access import Access, WORKSPACE, browser_grant, current_access
from app.api import routes
from app.config import Settings
from app.db import auction_audit, scheduled
from app.db.models import AuctionLease, Base, WatchlistPlan
from app.db.session import ScopedSession, get_db
from app.engine.rules import RuleEngine
from app.services import auction, fuyao, market_data
from app.services.fuyao import AuctionQuote, SHANGHAI


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.at.astimezone(tz) if tz else cls.at.replace(tzinfo=None)


@pytest.fixture
def market(monkeypatch):
    Clock.at = datetime(2026, 12, 15, 9, 26, tzinfo=SHANGHAI)
    for module in (auction, routes, main, fuyao, market_data):
        monkeypatch.setattr(module, "datetime", Clock)
    monkeypatch.setattr(routes.etf_board, "plan_day", lambda: Clock.at.date())
    svc = market_data.MarketDataService(RuleEngine())
    monkeypatch.setattr(routes, "market_service", svc)
    monkeypatch.setattr(main, "market_service", svc)
    monkeypatch.setattr(svc, "request_orderbooks", lambda codes: None)
    monkeypatch.setattr(svc, "refresh_live_orderbooks", AsyncMock(return_value={}))
    monkeypatch.setattr(svc, "fetch_final_auction_quotes", AsyncMock(return_value={}))
    # No real clients or proxy credentials for the fallback tests.
    for var in ("ALL_PROXY", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"):
        monkeypatch.delenv(var, raising=False)
        monkeypatch.delenv(var.lower(), raising=False)
    return svc


def quote(pct):
    return AuctionQuote(Decimal(100), Decimal(100 + pct), pct, 1.5, 20)


def book(stamp, opening=110, *, ask=0):
    return SimpleNamespace(
        stock_code="600519", quote_at=stamp, reported_prev_close=Decimal(100),
        reported_open_price=Decimal(opening), current_price=Decimal(83), amount_wan=10,
        source="tencent_l5", vol_ratio=2, reported_float_cap_yi=20,
        asks=[SimpleNamespace(hands=ask)], bids=[SimpleNamespace(price=opening, hands=4)],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("preexisting", [False, True])
async def test_background_scheduler_then_get_then_manual_review(market, monkeypatch, caplog, preexisting):
    caplog.set_level(logging.INFO, logger="app.services.auction")
    # No page is open at 09:25. The scheduler must fetch for authorized, pending rows,
    # not grant a signal, create a position or modify the user's plan.
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, sync_session_class=ScopedSession, expire_on_commit=False)
    access = Access(browser_grant("A" * 43))

    async def db_override():
        async with factory(info={"access": current_access.get()}) as db:
            yield db

    monkeypatch.setattr(scheduled, "engine", engine)
    monkeypatch.setattr(scheduled, "_renewed", auth.TTLCache(maxsize=256, ttl=600))
    monkeypatch.setattr(auth, "_browsers", auth.TTLCache(maxsize=256, ttl=86400))
    monkeypatch.setattr(main.push_service, "enqueue", AsyncMock())
    market.fetch_final_auction_quotes.return_value = {"600519": quote(0)}
    app = main.create_app()
    app.dependency_overrides[get_db] = db_override
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                     cookies={WORKSPACE: "A" * 43}) as client:
            Clock.at = Clock.at.replace(minute=24)
            r = await client.post("/api/watchlist", json={
                "stock_code": "1.600519", "stock_name": "测试", "prev_close": 100, "float_cap_yi": 20,
            })
            assert r.status_code == 200, r.text
            # Creation itself is sufficient, even before the first visit.
            async with engine.begin() as conn:
                assert await conn.scalar(select(AuctionLease.account_id)) == access.account
                if preexisting:
                    # A plan predating the migration has no scheduling hint.
                    await conn.execute(delete(AuctionLease))
                    scheduled._renewed.clear()
                    auth._browsers.clear()
            if preexisting:
                assert await scheduled.auction_targets(Clock.at) is None
            before = (await client.get("/api/watchlist")).json()
            assert not before["auction_ready"] and before["items"][0]["auction_quote_state"] == "before"
            await main._scheduled_auction_tick()
            market.fetch_final_auction_quotes.assert_not_awaited()
            # Simulate a worker restart with no open tab. The scheduler must
            # not need a GET, and must not recreate a browser session or grant.
            auth._browsers.clear()
            Clock.at = Clock.at.replace(minute=25)
            await main._scheduled_auction_tick()
            assert not auth.grants()
            assert market.auctions._tasks
            await asyncio.gather(*set(market.auctions._tasks.values()))
            await main._scheduled_auction_tick()
            market.fetch_final_auction_quotes.assert_awaited_once()
            main.push_service.enqueue.assert_not_awaited()
            async with factory(info={"access": access}) as db:
                stored = (await db.scalars(select(WatchlistPlan))).one()
                assert stored.auction_status == "PENDING" and stored.auction_pct is None
            item = (await client.get("/api/watchlist")).json()["items"][0]
            assert item["auction_pct"] == 0 and item["auction_quote_state"] == "ready"
            assert item["auction_status"] == "PENDING" and item["live"] is None
            # No record or personal scope can spill into a second workspace.
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as other:
                assert (await other.get("/api/watchlist")).json()["items"] == []
            result = (await client.post("/api/watchlist/sync-auction")).json()
            assert result["status"] == "complete" and result["checked"] == 1
            item = (await client.get("/api/watchlist")).json()["items"][0]
            assert item["auction_status"] == "VALID" and item["auction_quote_state"] == "checked"
            market.fetch_final_auction_quotes.assert_awaited_once()
            # A new intraday entry is also requested by GET, without a scheduler tick.
            r = await client.post("/api/watchlist", json={
                "stock_code": "000001.SZ", "stock_name": "测试二", "prev_close": 100, "float_cap_yi": 20,
            })
            assert r.status_code == 200
            market.fetch_final_auction_quotes.return_value = {"000001": quote(-4)}
            await client.get("/api/watchlist")
            await asyncio.gather(*set(market.auctions._tasks.values()))
            added = (await client.get("/api/watchlist")).json()["items"][1]
            assert added["auction_pct"] == -4 and added["auction_status"] == "PENDING"
            assert market.fetch_final_auction_quotes.await_count == 2
            reviewed = (await client.post("/api/watchlist/sync-auction")).json()
            assert reviewed["results"][1]["status"] == "EXCLUDED_LOW_OPEN"
            assert any("source=scheduled" in m and "new_quotes=1" in m for m in caplog.messages)
            assert any("source=page" in m and "new_quotes=1" in m for m in caplog.messages)
            assert any("source=manual" in m and "cached=2" in m for m in caplog.messages)
            assert all(marker not in caplog.text for marker in ("600519", "000001", access.account, "A" * 43))
    finally:
        await market.stop()
        await engine.dispose()


@pytest.mark.asyncio
async def test_deduplicate_and_backoff_then_retry_and_daily_rollover(market, monkeypatch):
    timer = [0]
    monkeypatch.setattr(auction, "monotonic", lambda: timer[0])
    feed = market.auctions
    jobs = feed.request(["1.600519", "600519.SH", "SH600519", "600519", "000001"], Clock.at)
    assert jobs == feed.request(["600519"], Clock.at)
    assert feed.get(Clock.at.date(), "600519").state == "loading"
    await asyncio.gather(*jobs)
    assert market.fetch_final_auction_quotes.await_args.args[0] == ["600519", "000001"]
    assert feed.get(Clock.at.date(), "600519").state == "failed"
    assert not feed.request(["600519"], Clock.at)
    timer[0] = 21
    market.fetch_final_auction_quotes.return_value = {"600519": quote(1)}
    await asyncio.gather(*feed.request(["600519"], Clock.at))
    assert feed.get(Clock.at.date(), "600519").quote.pct_change == 1
    timer[0] = 3600
    assert not feed.request(["600519"], Clock.at)
    Clock.at += timedelta(days=1)
    assert not feed.get(Clock.at.date(), "600519").quote
    assert feed.request(["600519"], Clock.at)
    await market.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("hhmm", [(9, 24), (15, 0), (20, 0)])
async def test_scheduler_skips_outside_target_session(market, monkeypatch, hhmm):
    monkeypatch.setattr(main, "auction_targets", AsyncMock(return_value=[]))
    Clock.at = Clock.at.replace(hour=hhmm[0], minute=hhmm[1])
    await main._scheduled_auction_tick()
    Clock.at = Clock.at.replace(hour=9, minute=25)
    monkeypatch.setattr(routes.etf_board, "plan_day", lambda: Clock.at.date() + timedelta(days=1))
    await main._scheduled_auction_tick()
    main.auction_targets.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("offset", [-1440, -2, 1, 4, 200])
async def test_reject_wrong_day_pre_final_future_and_continuous_books(market, offset):
    market.refresh_live_orderbooks.return_value = {"600519": book(Clock.at + timedelta(minutes=offset), 101)}
    await asyncio.gather(*market.auctions.request(["600519"], Clock.at))
    assert market.auctions.get(Clock.at.date(), "600519").quote is None


@pytest.mark.asyncio
async def test_real_window_book_uses_reported_open_not_current_price(market):
    market.refresh_live_orderbooks.return_value = {"600519": book(Clock.at, 101)}
    await asyncio.gather(*market.auctions.request(["600519"], Clock.at))
    result = market.auctions.get(Clock.at.date(), "600519")
    assert result.state == "ready" and result.quote.pct_change == 1 and result.quote.volume_ratio == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("ask", [0, 4])
async def test_capture_limit_book_before_continuous_trading(market, ask):
    market.fetch_final_auction_quotes.return_value = {"600519": quote(10)}
    market.refresh_live_orderbooks.return_value = {"600519": book(Clock.at, ask=ask)}
    await asyncio.gather(*market.auctions.request(["600519"], Clock.at))
    Clock.at = Clock.at.replace(hour=13)
    assert not market.auctions.request(["600519"], Clock.at)
    held = market.auctions.get(Clock.at.date(), "600519")
    assert held.state == "ready" and held.sealed is (ask == 0)


@pytest.mark.asyncio
async def test_book_timeout_cannot_discard_final_price(market):
    market.fetch_final_auction_quotes.return_value = {"600519": quote(10)}
    market.refresh_live_orderbooks.side_effect = httpx.ReadTimeout("timeout")
    await asyncio.gather(*market.auctions.request(["600519"], Clock.at))
    result = market.auctions.get(Clock.at.date(), "600519")
    assert result.state == "needs_book" and result.quote.pct_change == 10


@pytest.mark.asyncio
@pytest.mark.parametrize(("rows", "state"), [
    (["2026-12-15 09:25,101,101,0,100", "2026-12-15 09:26,101,101,50,101"], "ready"),
    (["2026-12-15 09:25,101,101,50,101"], "ready"),
    (["2026-12-14 09:25,101,101,50,101"], "missing"),
    (["2026-12-15 09:25,101,101,0,100", "2026-12-15 09:30,101,101,50,101"], "missing"),
    (["2026-12-15 09:25,101,101,1,101", "2026-12-15 09:26,100,100,2,100"], "missing"),
    (None, "failed"),
])
async def test_late_backup_requires_a_dated_executed_print(market, rows, state):
    def respond(request):
        assert request.url.params["iscca"] == "1" and request.url.params["secid"] == "1.600519"
        if not rows:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": {"code": "600519", "market": 1, "preClose": 100, "trends": rows}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await auction.dated_print(client, "600519", Clock.at.date())
    assert result.state == state
    if state == "ready":
        assert result.quote.pct_change == 1 and result.quote.volume_ratio is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "state"), [(200, "not_ready"), (429, "failed"), (401, "failed")])
async def test_provider_unavailable_vs_not_ready_and_batching(market, monkeypatch, status, state):
    monkeypatch.setattr(fuyao, "_quota", fuyao.ProviderQuota(capacity=10))
    monkeypatch.setattr(fuyao, "get_settings", lambda: Settings(hithink_finance_api_key="fixture"))
    batches = []
    def respond(request):
        assert request.url.path == "/api/a-share/auction/snapshot"
        assert request.url.params["stage"] == "final"
        batches.append(request.url.params["thscodes"].split(","))
        return httpx.Response(status, json={"code": 0, "data": {"data_status": "not_ready"}})
    issues = {}
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        codes = ["600519", "000001", "600519"] + [f"601{i:03d}" for i in range(100)]
        rows = await fuyao.FuyaoMarketData().auction_quotes(client, codes, issues=issues)
    assert not rows and issues.get("600519", "failed") == state
    assert batches[0][:2] == ["600519.SH", "000001.SZ"]
    assert [len(b) for b in batches] == ([100] if status == 429 else [100, 2])


@pytest.mark.asyncio
@pytest.mark.parametrize(("offset", "patch"), [
    (-1440, {}), (-2, {}), (1440, {}), (0, {"trade_date": "20261214"}),
    (0, {"thscode": "600519.SZ"}), (0, {"auction_volume": 0}),
    (0, {"auction_price": None, "open_price": 101, "last_price": 101}),
    (0, {"auction_pct": 8}), (0, {"pre_close_price": 0}),
])
async def test_final_requires_same_session_matching_symbol_and_consistent_values(market, monkeypatch, offset, patch):
    monkeypatch.setattr(fuyao, "get_settings", lambda: Settings(hithink_finance_api_key="fixture"))
    stamp = int((Clock.at + timedelta(minutes=offset)).timestamp() * 1000)
    def respond(request):
        row = {"thscode": "600519.SH", "auction_price": 101, "pre_close_price": 100, "auction_pct": 1, **patch}
        return httpx.Response(200, json={"code": 0, "data": {
            "timestamp": stamp, "auction_phase": "closed", "data_status": "final", "item": [row],
        }})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        assert not await fuyao.FuyaoMarketData().auction_quotes(client, ["600519"])


@pytest.mark.asyncio
async def test_late_fetch_ignores_regular_book_and_respects_backup_throttle(market, monkeypatch):
    Clock.at = Clock.at.replace(hour=13, minute=55)
    market.live_orderbooks["600519"] = book(Clock.at, 101)
    backup = AsyncMock(return_value=auction.Evidence("throttled"))
    monkeypatch.setattr(auction, "dated_print", backup)
    await asyncio.gather(*market.auctions.request(["600519", "600518", "600517", "600516"], Clock.at))
    assert backup.await_count == 3
    assert market.auctions.get(Clock.at.date(), "600519").state == "failed"
    assert not market.auctions.get(Clock.at.date(), "600516").quote
    market.refresh_live_orderbooks.assert_not_awaited()


@pytest.mark.asyncio
async def test_late_limit_print_is_visible_without_auto_confirmation(market, monkeypatch):
    Clock.at = Clock.at.replace(hour=13, minute=55)
    market.live_orderbooks["600519"] = book(Clock.at, 110)
    monkeypatch.setattr(auction, "dated_print", AsyncMock(return_value=auction.Evidence("ready", quote(10))))
    await asyncio.gather(*market.auctions.request(["600519"], Clock.at))
    evidence = market.auctions.get(Clock.at.date(), "600519")
    assert evidence.state == "needs_book" and evidence.quote.pct_change == 10 and evidence.sealed is None
    plan = SimpleNamespace(stock_code="600519", auction_status="PENDING", is_active=True)
    db = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: [plan]))), commit=AsyncMock())
    assert (await routes.sync_auction_from_live_quotes(db))["checked"] == 0
    assert plan.auction_status == "PENDING"


@pytest.mark.asyncio
@pytest.mark.parametrize("warm", [True, False])
async def test_empty_first_book_does_not_mask_executed_backup(market, monkeypatch, warm):
    # A newer empty book already in the ordinary price cache should not
    # block a different vendor's genuine 09:25 auction observation.
    empty = book(Clock.at, 101)
    empty.amount_wan = 0
    if warm:
        market.live_orderbooks["600519"] = empty
    final = book(Clock.at - timedelta(seconds=1), 102)
    market.refresh_live_orderbooks = market_data.MarketDataService.refresh_live_orderbooks.__get__(market)
    monkeypatch.setattr(market_data, "fetch_eastmoney_orderbook_single", AsyncMock(return_value=empty))
    monkeypatch.setattr(market_data, "fetch_tencent_orderbooks_batch", AsyncMock(return_value={"600519": final}))
    monkeypatch.setattr(market_data, "fetch_sina_orderbooks_batch", AsyncMock(return_value={}))
    monkeypatch.setattr(market.orderbook_tracker, "update", lambda *a, **kw: {})
    await asyncio.gather(*market.auctions.request(["600519"], Clock.at))
    observed = market.auctions.get(Clock.at.date(), "600519")
    assert observed.state == "ready" and observed.quote.pct_change == 2
    market_data.fetch_tencent_orderbooks_batch.assert_awaited_once()
    market_data.fetch_sina_orderbooks_batch.assert_not_awaited()
    if warm:
        assert market.live_orderbooks["600519"] is empty


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["page", "scheduled", "manual", "retry"])
async def test_only_the_initiator_can_claim_new_quotes(market, monkeypatch, caplog, first):
    caplog.set_level(logging.INFO, logger="app.services.auction")
    monkeypatch.setattr(main, "auction_targets", AsyncMock(return_value=["600519"]))
    market.fetch_final_auction_quotes.return_value = {"600519": quote(1)}
    if first in ("scheduled", "retry"):
        await main._scheduled_auction_tick(retry=first == "retry")
    else:
        market.auctions.request(["600519"], Clock.at, source=first)
    # The mocked eligibility scan never yields, so these all join one task.
    await main._scheduled_auction_tick()
    market.auctions.request(["600519"], Clock.at, source="page")
    market.auctions.request(["600519"], Clock.at, source="manual")
    await asyncio.gather(*set(market.auctions._tasks.values()))
    await main._scheduled_auction_tick()
    market.fetch_final_auction_quotes.assert_awaited_once()
    messages = [m for m in caplog.messages if m.startswith("auction_result")]
    assert len(messages) == 1 and "source=" + first + " " in messages[0]
    assert "attempted=1 new_quotes=1 reused_book=0 ready=1" in messages[0]
    assert any("source=scheduled" in m and "queued=0 cached=0 joined=1" in m for m in caplog.messages)
    assert any("source=scheduled" in m and "queued=0 cached=1 joined=0" in m for m in caplog.messages)
    assert "600519" not in caplog.text


@pytest.mark.asyncio
async def test_schedule_records_empty_scope_no_pending_skips_and_failure(market, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="app.main")
    monkeypatch.setattr(main, "auction_targets", AsyncMock(side_effect=[None, [], RuntimeError("private-600519")]))
    for _ in range(3):
        await main._scheduled_auction_tick()
    Clock.at = Clock.at.replace(minute=30)
    await main._scheduled_auction_tick()
    monkeypatch.setattr(routes.etf_board, "plan_day", lambda: None)
    await main._scheduled_auction_tick(retry=True)
    for state in ("no_scope", "no_pending", "calendar_skip", "outside_window", "scan_error"):
        assert f"outcome={state} queued=0" in caplog.text
    assert "source=retry" in caplog.text and "600519" not in caplog.text
    market.fetch_final_auction_quotes.assert_not_awaited()


@pytest.mark.asyncio
async def test_partial_quotes_empty_failed_and_cached_book_are_not_overcounted(market, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="app.services.auction")
    market.live_orderbooks["600519"] = book(Clock.at, 103)

    async def primary(codes, *, issues):
        issues.update({"600520": "not_ready", "600521": "missing"})
        return {"600522": quote(10)}

    market.fetch_final_auction_quotes.side_effect = primary
    codes = ["600519", "600520", "600521", "600522", "600523"]
    timer = [0]
    monkeypatch.setattr(auction, "monotonic", lambda: timer[0])
    await asyncio.gather(*market.auctions.request(codes, Clock.at, source="scheduled"))
    assert "attempted=5 new_quotes=2 reused_book=1 ready=1 needs_book=1 empty=2 failed=1" in caplog.text
    assert not market.auctions.request(codes, Clock.at, source="scheduled")
    assert "queued=0 cached=1 joined=0 backoff=4" in caplog.text
    timer[0] += 20
    await asyncio.gather(*market.auctions.request(["600522"], Clock.at, source="scheduled"))
    assert "attempted=1 new_quotes=0 reused_book=0 ready=0 needs_book=1" in caplog.text
    assert not any(c in caplog.text for c in codes)


@pytest.mark.asyncio
async def test_adapter_error_does_not_log_payload_or_prevent_fallback(market, caplog):
    caplog.set_level(logging.INFO, logger="app.services.auction")
    market.fetch_final_auction_quotes.side_effect = RuntimeError("token 600519 private")
    market.refresh_live_orderbooks.return_value = {"600519": book(Clock.at, 101)}
    await asyncio.gather(*market.auctions.request(["600519"], Clock.at, source="scheduled"))
    assert "new_quotes=1 reused_book=0 ready=1" in caplog.text
    assert not any(term in caplog.text for term in ("token", "600519", "private"))


@pytest.mark.asyncio
async def test_queued_cron_does_not_count_late_or_throttle_actual_recovery(market, caplog):
    caplog.set_level(logging.INFO, logger="app.services.auction")
    jobs = market.auctions.request(["600519"], Clock.at, source="scheduled")
    Clock.at = Clock.at.replace(minute=30)
    await asyncio.gather(*jobs)
    market.fetch_final_auction_quotes.assert_not_awaited()
    assert "outcome=skipped attempted=0 new_quotes=0" in caplog.text
    market.fetch_final_auction_quotes.return_value = {"600519": quote(1)}
    await asyncio.gather(*market.auctions.request(["600519"], Clock.at, source="retry"))
    assert any("source=retry" in m and "new_quotes=1" in m for m in caplog.messages)


@pytest.mark.asyncio
async def test_cold_start_is_time_bounded_scoped_and_never_manufactures_grants(market, monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    monkeypatch.setattr(scheduled, "engine", engine)
    monkeypatch.setattr(scheduled, "_renewed", auth.TTLCache(maxsize=256, ttl=600))
    monkeypatch.setattr(auth, "_browsers", auth.TTLCache(maxsize=256, ttl=86400))
    a, b, expired, untracked = [Access(browser_grant(k * 43)) for k in "ABCD"]
    day = Clock.at.date()

    def row(account, code, **overrides):
        return {"account_id": account, "stock_code": code, "stock_name": "test", "prev_close": 100,
                "float_cap_yi": 10, "limit_up_price": 110, "trade_date": day, "is_active": True,
                "auction_status": "PENDING", **overrides}
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(WatchlistPlan.__table__.insert(), [
                row(a.account, "600519"), row(a.account, "600520", is_active=False),
                row(a.account, "600521", auction_status="VALID"), row(a.account, "600522", trade_date=day + timedelta(days=1)),
                row(b.account, "600519"), row(b.account, "600523"), row(expired.account, "600524"),
                row(untracked.account, "600525"), row(None, "600526"),
            ])
        await scheduled.remember_auction(expired, day, Clock.at - timedelta(hours=24))
        assert await scheduled.auction_targets(Clock.at) is None
        await scheduled.remember_auction(a, day, Clock.at - timedelta(hours=1))
        await scheduled.remember_auction(b, day, Clock.at)
        assert await scheduled.auction_targets(Clock.at) == ["600519", "600523"]
        assert not auth.grants() and not await scheduled.recipients("stocks", day)
        # An active browser takes priority over restored accounts at the cap.
        monkeypatch.setattr(scheduled, "BROWSER_LIMIT", 1)
        auth.remember_browser(a)
        assert await scheduled.auction_targets(Clock.at) == ["600519"]
        auth._browsers.clear()
        assert await scheduled.auction_targets(Clock.at) == ["600519", "600523"]
        await scheduled.expire_auction_leases(Clock.at.replace(hour=15, minute=5))
        assert await scheduled.auction_targets(Clock.at) is None
        # Repeated browser polling is rate-limited. A new day is a different key.
        await scheduled.remember_auction(a, day, Clock.at)
        assert await scheduled.auction_targets(Clock.at) is None
        await scheduled.remember_auction(a, day + timedelta(days=1), Clock.at.replace(hour=16))
        assert await scheduled.auction_targets(Clock.at) is None
        assert await scheduled.auction_targets(Clock.at + timedelta(days=1)) == ["600522"]
        # A token-only deployment never consults browser eligibility.
        monkeypatch.setattr(scheduled, "public_workspace", lambda: False)
        assert await scheduled.auction_targets(Clock.at + timedelta(days=1)) is None
        monkeypatch.setattr(scheduled, "grants", lambda: (untracked.grant, b.grant.model_copy(
            update={"strategies": frozenset({"long"})}),))
        assert await scheduled.auction_targets(Clock.at) == ["600525"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_actual_cron_and_retry_triggers_are_independent(market, monkeypatch):
    # Register the real AsyncIOScheduler without starting any background jobs.
    scheduler = main.AsyncIOScheduler(timezone=SHANGHAI)
    monkeypatch.setattr(scheduler, "start", lambda: None)
    monkeypatch.setattr(scheduler, "shutdown", lambda **kwargs: None)
    monkeypatch.setattr(main, "AsyncIOScheduler", lambda **kwargs: scheduler)
    monkeypatch.setattr(main, "init_db", AsyncMock())
    monkeypatch.setattr(main, "_restore", AsyncMock())
    monkeypatch.setattr(main, "get_settings", lambda: Settings(hithink_finance_api_key=""))
    monkeypatch.setattr(main.research, "restore", AsyncMock())
    monkeypatch.setattr(main.lab, "run", AsyncMock())
    monkeypatch.setattr(market, "restore_index_closes", AsyncMock())
    async with main.lifespan(main.app):
        assert scheduler.get_job("auction_audit_cleanup").func is auction_audit.prune
        assert market.auctions.audit.enabled
        cron = scheduler.get_job("auction")
        retry = scheduler.get_job("auction_retry")
        assert cron.func is retry.func is main._scheduled_auction_tick
        assert cron.kwargs == {} and retry.kwargs == {"retry": True}
        assert retry.trigger.interval == timedelta(seconds=180)
        initial = Clock.at.replace(minute=25, second=0)
        tick = cron.trigger.get_next_fire_time(None, initial)
        for n in range(15):
            assert tick == initial + timedelta(seconds=20 * n)
            tick = cron.trigger.get_next_fire_time(tick, tick + timedelta(microseconds=1))
        assert tick == initial + timedelta(days=1)
    assert not market.auctions.audit.enabled


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["page", "manual", "retry", "scheduled"])
async def test_scheduled_telemetry_only_credits_its_own_new_ready_quote(market, monkeypatch, first):
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with db.begin() as conn:
        await conn.run_sync(auction_audit.table.create)
    monkeypatch.setattr(auction_audit, "engine", db)
    monkeypatch.setattr(auction_audit, "datetime", Clock)
    monkeypatch.setattr(main, "auction_targets", AsyncMock(return_value=["600519"]))
    market.auctions.audit.enabled = True
    market.fetch_final_auction_quotes.return_value = {"600519": quote(0)}
    try:
        if first in ("scheduled", "retry"):
            await main._scheduled_auction_tick(retry=first == "retry")
        else:
            market.auctions.request(["600519"], Clock.at, source=first)
        await main._scheduled_auction_tick()
        await asyncio.gather(*set(market.auctions._tasks.values()))
        await main._scheduled_auction_tick()
        await market.stop()
        public = (await auction_audit.summary(operator=False))["days"]
        assert public == [{"date": Clock.at.date().isoformat(), "observed_slots": 1}]
        stats = (await auction_audit.summary(operator=True))["days"][0]
        assert stats["cached"] == stats["joined"] == 1
        assert stats["fresh_quotes"] == stats["fresh_ready"] == stats["finished"] == int(first == "scheduled")
        assert stats["queued"] == stats["attempted"] == stats["batches"] == int(first == "scheduled")
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_cron_pulse_before_scan_skip_error_and_late_completion(market, monkeypatch):
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with db.begin() as conn:
        await conn.run_sync(auction_audit.table.create)
    monkeypatch.setattr(auction_audit, "engine", db)
    monkeypatch.setattr(auction_audit, "datetime", Clock)
    market.auctions.audit.enabled = True
    targets = AsyncMock(side_effect=[None, [], RuntimeError("private"), ["600519", "600520", "600521"], ["600522"]])
    monkeypatch.setattr(main, "auction_targets", targets)
    try:
        Clock.at = Clock.at.replace(minute=25)
        for _ in range(3):
            await main._scheduled_auction_tick()
            Clock.at += timedelta(seconds=20)
        with monkeypatch.context() as m:
            m.setattr(main.etf_board, "plan_day", lambda: None)
            await main._scheduled_auction_tick()
        Clock.at = Clock.at.replace(minute=29, second=20)
        market.live_orderbooks["600519"] = book(Clock.at, 103)

        async def late_result(codes, *, issues):
            Clock.at = Clock.at.replace(minute=30)
            return {"600520": quote(10), "600521": quote(0)}

        market.fetch_final_auction_quotes.side_effect = late_result
        await main._scheduled_auction_tick()
        await asyncio.gather(*set(market.auctions._tasks.values()))
        # A second batch that did not start until 09:30 must only count as skipped.
        Clock.at = Clock.at.replace(minute=29, second=40)
        await main._scheduled_auction_tick()
        Clock.at = Clock.at.replace(minute=30)
        await asyncio.gather(*set(market.auctions._tasks.values()))
        await main._scheduled_auction_tick()
        await market.stop()
        assert (await auction_audit.summary(operator=False))["days"] == [
            {"date": Clock.at.date().isoformat(), "observed_slots": 6}]
        stats = (await auction_audit.summary(operator=True))["days"][0]
        assert stats["no_scope"] == stats["no_pending"] == stats["calendar_skip"] == stats["scan_error"] == 1
        assert stats["batches"] == 2 and stats["finished"] == stats["skipped"] == 1
        assert stats["attempted"] == stats["new_quotes"] == 3
        assert stats["fresh_quotes"] == stats["ready"] == 2
        assert stats["fresh_ready"] == stats["needs_book"] == stats["reused_book"] == 1
        market.fetch_final_auction_quotes.assert_awaited_once()
    finally:
        await db.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["error", "cancelled"])
async def test_incomplete_batch_never_credits_partial_evidence(market, monkeypatch, outcome):
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with db.begin() as conn:
        await conn.run_sync(auction_audit.table.create)
    monkeypatch.setattr(auction_audit, "engine", db)
    monkeypatch.setattr(auction_audit, "datetime", Clock)
    market.auctions.audit.enabled = True
    monkeypatch.setattr(main, "auction_targets", AsyncMock(side_effect=[None, ["600519"]]))

    async def incomplete(codes, now, reused):
        market.auctions._cache[now.date(), codes[0]] = auction.Evidence("ready", quote(1))
        if outcome == "cancelled":
            raise asyncio.CancelledError()
        raise RuntimeError("synthetic")

    monkeypatch.setattr(market.auctions, "_collect", incomplete)
    try:
        await main._scheduled_auction_tick(retry=True)
        assert (await auction_audit.summary(operator=True))["days"] == []
        await main._scheduled_auction_tick()
        await asyncio.gather(*set(market.auctions._tasks.values()), return_exceptions=True)
        await market.stop()
        stats = (await auction_audit.summary(operator=True))["days"][0]
        assert stats["no_scope"] == stats["finished"] == stats["fresh_quotes"] == stats["ready"] == 0
        assert stats["observed_slots"] == stats["batches"] == stats[outcome] == 1
    finally:
        await db.dispose()
