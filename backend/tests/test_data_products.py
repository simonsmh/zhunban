import asyncio
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app.config import Settings
from app.engine.rules import RuleEngine
from app.services import etf_board, lab, market_data, news_service, product_shadow, research
from app.services.data_products import LocalSource, POLICIES, Product, Proof, Purpose, Requirement, Result, Scope, resolve
from app.services.data_sources import Basis, Clock, Provider, SHANGHAI, Status, continuous
from app.services.market_breadth import LiveBreadth, choose
from app.services.research_data import data_digest

NOW = datetime(2026, 12, 17, 10, 24, 48, tzinfo=SHANGHAI)
EDITION = "ab11f54334a8a17940a4c23947aac1cc3a338007eaa6eafc00403c61dc73aedb"


def product_proof(**more):
    return replace(Proof(NOW.date(), Clock.EXCHANGE, NOW, Provider.EASTMONEY, Scope.SH_SZ,
                         NOW - timedelta(seconds=54)), **more)


def test_manifest_covers_the_platform_but_does_not_promote_display_or_unclassified_scope():
    assert set(POLICIES) == set(Product) and not Settings().data_products_shadow
    req = Requirement(Purpose.LIVE_INPUT, NOW.date(), NOW, max_age=timedelta(seconds=90), market_window=continuous)
    assert resolve(Product.BREADTH, product_proof(), req) == Result.READY
    assert resolve(Product.BREADTH, product_proof(scope=Scope.PROVIDER_A), req) == Result.SCOPE
    assert resolve(Product.BREADTH, product_proof(clock=Clock.CAPTURE), req) == Result.CLOCK
    assert resolve(Product.CENSUS, product_proof(scope=Scope.ALL_A, clock=Clock.CAPTURE), req) == Result.PURPOSE
    assert resolve(Product.ETF_SLOT, product_proof(scope=Scope.SYMBOL), req) == Result.PURPOSE
    assert resolve(Product.INDEX, product_proof(scope=Scope.SYMBOL, clock=Clock.CAPTURE), req) == Result.PURPOSE
    gated = product_proof(clock=Clock.CAPTURE, dated_aggregate=True)
    assert resolve(Product.POOLS, gated, req) == Result.READY
    assert resolve(Product.POOLS, replace(gated, dated_aggregate=False), req) == Result.CLOCK


def test_product_retains_old_observation_to_view_but_never_uses_it_over_its_ttl():
    active = Requirement(Purpose.LIVE_INPUT, NOW.date(), NOW, max_age=timedelta(seconds=20))
    assert resolve(Product.BREADTH, product_proof(), active) == Result.STALE
    assert resolve(Product.BREADTH, product_proof(), replace(active, use=Purpose.VIEW)) == Result.VIEW_ONLY
    assert resolve(Product.BREADTH, product_proof(received_at=NOW + timedelta(seconds=1)), active) == Result.FUTURE
    assert resolve(Product.BREADTH, product_proof(day=NOW.date() - timedelta(days=1)), active) == Result.SESSION
    assert resolve(Product.BREADTH, product_proof(complete=False), active) == Result.PARTIAL
    early = NOW.replace(hour=9, minute=25, second=5)
    req = Requirement(Purpose.LIVE_INPUT, early.date(), early, max_age=timedelta(days=1), market_window=continuous)
    assert resolve(Product.BREADTH, product_proof(received_at=early, observed_at=early), req) == Result.SESSION


def test_frozen_execution_edition_and_corporate_basis_are_distinct_from_todays_quotes():
    through = NOW.date() - timedelta(days=1)
    pin = Proof(through, Clock.UNVERIFIED, NOW, LocalSource.VERIFIED_ARCHIVE, Scope.EDITION,
                basis=Basis.RAW, version=EDITION, closed=True)
    req = Requirement(Purpose.PINNED, through, NOW, expected_version=EDITION)
    assert resolve(Product.ANNUAL, pin, req) == Result.READY
    assert resolve(Product.LAB, replace(pin, basis=Basis.ADJUSTED), req) == Result.BASIS
    assert resolve(Product.ANNUAL, replace(pin, closed=False), req) == Result.CLOCK
    assert resolve(Product.ANNUAL, pin, replace(req, expected_version="1" * 64)) == Result.REVISION
    assert resolve(Product.ETF_CHART, pin, req) == Result.PURPOSE
    assert resolve(Product.NEWS, pin, replace(req, use=Purpose.LIVE_INPUT)) == Result.PURPOSE


def test_official_next_session_and_news_publication_cannot_be_inferred_from_receipts():
    tomorrow = NOW.date() + timedelta(days=1)
    calendar = Proof(tomorrow, Clock.PUBLICATION, NOW, Provider.FUYAO, Scope.CALENDAR)
    preopen = Requirement(Purpose.SCHEDULE, tomorrow, NOW, max_age=timedelta(hours=24))
    assert resolve(Product.CALENDAR, calendar, preopen) == Result.READY
    assert resolve(Product.CALENDAR, replace(calendar, source=Provider.TENCENT), preopen) == Result.SCOPE
    assert resolve(Product.CALENDAR, replace(calendar, clock=Clock.CAPTURE), preopen) == Result.SCOPE
    yesterday = NOW - timedelta(hours=24)
    event = Proof(yesterday.date(), Clock.PUBLICATION, NOW, Provider.JIN10, Scope.EVENT, observed_at=yesterday)
    assert resolve(Product.NEWS, event, Requirement(Purpose.EVENT, yesterday.date(), NOW)) == Result.READY
    assert resolve(Product.NEWS, replace(event, clock=Clock.CAPTURE),
                   Requirement(Purpose.EVENT, yesterday.date(), NOW)) == Result.CLOCK


@pytest.mark.asyncio
async def test_real_release_observation_sequence_shadow_does_not_make_an_extra_call():
    monitor = product_shadow.Shadow()
    feed = LiveBreadth()
    outage = NOW.replace(minute=22, second=29)
    received = NOW.replace(minute=23, second=57)
    stamp = received - timedelta(seconds=3)
    retry = NOW.replace(minute=24, second=25)
    payload = {"up_count": 3194, "down_count": 1750, "flat_count": 351,
               "observed_at": stamp.isoformat(), "newest_at": stamp.isoformat()}
    east = AsyncMock(side_effect=[(None, Status.TIMEOUT), (payload, Status.FRESH), (None, Status.UPSTREAM_HTTP)])
    xgb = AsyncMock(return_value=(None, Status.TIMEOUT))
    readers = {Provider.EASTMONEY: east, Provider.XUANGUBAO: xgb}
    for time in (outage, received, retry):
        await feed.refresh(time, None, readers, received_clock=lambda: time)
        live, _ = choose(time.date(), time, feed.latest, None)
        before = east.await_count, xgb.await_count
        monitor.market_breadth(feed.latest, time.date(), time, current=live is not None, attempts=feed.health(time.date()))
        assert before == (east.await_count, xgb.await_count)
    assert feed.latest.stored()["observed_at"] == stamp.isoformat()
    assert feed.latest.stored()["received_at"] == received.isoformat()
    expired = stamp + timedelta(seconds=91)
    assert monitor.market_breadth(feed.latest, expired.date(), expired, current=False) == Result.STALE
    assert monitor.summary() == {
        "market.breadth.live.live_input.missing.agree": 1,
        "market.breadth.live.live_input.ready.agree": 2,
        "market.breadth.live.live_input.stale.agree": 1,
        "attempt.eastmoney.fresh": 1, "attempt.eastmoney.timeout": 1,
        "attempt.eastmoney.upstream_http": 1, "attempt.xuangubao.timeout": 2,
    }


@pytest.mark.asyncio
async def test_market_background_publication_identical_with_shadow_enabled(monkeypatch):
    class ClockAt(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(market_data, "datetime", ClockAt)
    monitor = product_shadow.Shadow()
    monkeypatch.setattr(market_data, "shadow", monitor)
    current = False
    monkeypatch.setattr(product_shadow, "get_settings", lambda: SimpleNamespace(data_products_shadow=current))
    payload = {"source": "fuyao_index", "indices": [{"code": "000001", "name": "沪指",
                                                  "price": 3000, "pct_change": .5, "change": 15}]}
    dated = {"up_count": 3194, "down_count": 1750, "flat_count": 351,
             "observed_at": NOW.isoformat(), "newest_at": NOW.isoformat()}
    east = AsyncMock(return_value=(dated, Status.FRESH))
    monkeypatch.setattr(market_data, "fetch_eastmoney_breadth", east)
    monkeypatch.setattr(market_data, "fetch_intraday_minute_bars", AsyncMock(return_value=None))
    pools = {"trade_date": NOW.date().isoformat(), "source": "eastmoney_pools", "broken_rate": 35.4,
             "seal_rate": 64.6, "limit_down_count": 7, "limit_up_count": 33, "yesterday_lu_big_loss_ratio": 0,
             "yesterday_lu_sample": {"total": 2, "required": 2, "received": 2, "oldest": NOW.isoformat(),
                                     "day": "2026-12-16"}}

    async def publish():
        svc = market_data.MarketDataService(RuleEngine())
        monkeypatch.setattr(svc._fuyao, "index_snapshot", AsyncMock(return_value=payload))
        monkeypatch.setattr(svc, "_snapshot_pools", AsyncMock(return_value=(pools, False)))
        return await svc.refresh_market_snapshot()

    before = await publish()
    assert east.await_count == 1 and not monitor.summary()
    current = True
    after = await publish()
    assert east.await_count == 2 and asdict(before) == asdict(after)
    assert after.risk["risk_p0_veto"] and after.risk["total_pos_cap"] == 0
    assert monitor.summary()["market.breadth.live.live_input.ready.agree"] == 1


@pytest.mark.asyncio
async def test_etf_slot_shadow_preserves_existing_fetch_and_persistence(monkeypatch):
    at = NOW.replace(minute=20, second=5)
    class ClockAt(datetime):
        @classmethod
        def now(cls, tz=None):
            return at
    monkeypatch.setattr(etf_board, "datetime", ClockAt)
    monitor = product_shadow.Shadow()
    monkeypatch.setattr(etf_board, "shadow", monitor)
    current = False
    monkeypatch.setattr(product_shadow, "get_settings", lambda: SimpleNamespace(data_products_shadow=current))
    monkeypatch.setattr(etf_board, "FUNDS", {etf_board.ANCHOR: etf_board.FUNDS[etf_board.ANCHOR]})
    quotes = AsyncMock(return_value={etf_board.ANCHOR: {
        "timestamp": at, "amount": 100_000.0, "price": 1.234, "previous": 1.20, "open": 1.221,
    }})
    monkeypatch.setattr(etf_board.fund_minutes, "dated_quotes", quotes)
    monkeypatch.setattr(etf_board, "read_dataset", AsyncMock(return_value=None))
    save = AsyncMock()
    monkeypatch.setattr(etf_board, "save_datasets", save)
    before, after = etf_board.EtfBoard(), etf_board.EtfBoard()
    for board in (before, after):
        monkeypatch.setattr(board, "api", SimpleNamespace(enabled=False))
        await board._intraday(None, at, (at - timedelta(days=1)).date())
        current = True
    assert quotes.await_count == save.await_count == 2
    assert save.await_args_list[0] == save.await_args_list[1] and before.board == after.board
    assert monitor.summary()["etf.slot.view.ready.agree"] == 1


@pytest.mark.asyncio
async def test_existing_historical_http_body_etag_and_no_write_match_shadow(monkeypatch):
    monitor = product_shadow.Shadow()
    monkeypatch.setattr(research, "shadow", monitor)
    current = False
    monkeypatch.setattr(product_shadow, "get_settings", lambda: SimpleNamespace(data_products_shadow=current))
    through = "2026-12-16"
    raw = {"format": 2, "end": through, "hash": EDITION, "fetched_at": "2026-12-16T15:40:00+08:00"}
    report = {"hash": EDITION, "as_of": through, "periods": {}}
    read = AsyncMock(return_value=None)
    write = AsyncMock()
    monkeypatch.setattr(research, "historical_report", AsyncMock(side_effect=lambda _: (report.copy(), "restored")))
    monkeypatch.setattr(research, "read_dataset", read)
    monkeypatch.setattr(research, "save_datasets", write)
    before, after = research.Research(), research.Research()
    await before._publish(raw, save=False)
    current = True
    await after._publish(raw, save=False)
    for channel in ("full", "screen"):
        assert before.etag(through, channel) == after.etag(through, channel)
        assert before.response(through, channel) == after.response(through, channel)
    assert read.await_count == 8 and write.await_count == 0
    assert monitor.summary()["research.annual.pinned.ready.agree"] == 1
    assert await monitor.portfolio(raw, {"through": through, "data_hash": "f" * 64}, NOW) == Result.REVISION


@pytest.mark.asyncio
async def test_legitimate_older_portfolio_uses_its_real_prefix_not_the_full_archive(monkeypatch):
    monitor = product_shadow.Shadow()
    now = "2026-12-16"
    paired = "2026-12-15"
    assets = {"510300.SH": {"bars": {paired: [10, 11], now: [12, 13]},
                            "splits": {}, "dividends": {now: [0.05, now]}}}
    raw = {"assets": assets, "end": now, "hash": data_digest(assets), "fetched_at": now + "T16:30:00+08:00"}
    publish = {"through": paired, "data_hash": data_digest(assets, paired)}
    assert publish["data_hash"] != raw["hash"]
    threads = []
    evloop_thread = get_ident()
    def digest(assets, through):
        threads.append(get_ident())
        return data_digest(assets, through)
    monkeypatch.setattr(product_shadow, "data_digest", digest)
    assert await monitor.portfolio(raw, publish, NOW) == Result.READY
    assert await monitor.portfolio(raw, publish, NOW) == Result.READY
    assert threads[0] != evloop_thread and len(threads) == 1
    assert await monitor.portfolio(raw, {**publish, "data_hash": raw["hash"]}, NOW) == Result.REVISION
    assert await monitor.portfolio(raw, {**publish, "through": "2026-12-17"}, NOW) == Result.SESSION


@pytest.mark.asyncio
async def test_portfolio_publication_body_unaffected_when_paired_checkpoint_is_older(monkeypatch):
    monitor = product_shadow.Shadow()
    current = False
    monkeypatch.setattr(product_shadow, "get_settings", lambda: SimpleNamespace(data_products_shadow=current))
    monkeypatch.setattr(lab, "shadow", monitor)
    end, through = "2026-12-16", "2026-12-15"
    assets = {"510300.SH": {"bars": {through: [10, 11], end: [12, 13]}, "splits": {}, "dividends": {}}}
    raw = {"assets": assets, "hash": data_digest(assets), "end": end, "fetched_at": end + "T16:30:00+08:00"}
    data = {"through": through, "data_hash": data_digest(assets, through)}
    monkeypatch.setattr(lab.research, "report", {"as_of": end, "hash": raw["hash"], "paired": {"through": through}})
    reads = AsyncMock(return_value=raw)
    monkeypatch.setattr(lab, "read_dataset", reads)
    mock_prices = AsyncMock(return_value={"historical": "synthetic"})
    monkeypatch.setattr(lab, "restore_prices", mock_prices)
    monkeypatch.setattr(lab, "project", lambda *a: data.copy())
    monkeypatch.setattr(lab, "CUT", through)  # This test doesn't need the optional turnover refresh.
    before, after = lab.Lab(), lab.Lab()
    await before.refresh()
    current = True
    await after.refresh()
    assert before.etag == after.etag and before.body == after.body
    assert reads.await_count == mock_prices.await_count == 2
    assert "新收盘尚未完成跨市场核验" in after.body.decode()
    assert monitor._portfolio_task is not None
    await monitor._portfolio_task
    assert monitor.summary() == {"research.portfolio.pinned.ready.agree": 1}


def test_summaries_are_low_frequency_bounded_and_do_not_need_a_scheduled_job(monkeypatch, caplog):
    clock = 1000.0
    monkeypatch.setattr(product_shadow, "monotonic", lambda: clock)
    monitor = product_shadow.Shadow()
    caplog.set_level("INFO", logger=product_shadow.__name__)
    observe = lambda: monitor.observe(monitor.market_breadth, None, NOW.date(), NOW, current=False)
    observe()
    clock += product_shadow.SUMMARY_SECONDS - 1
    observe()
    assert "data_product_shadow_summary" not in caplog.text
    clock += 1
    observe()
    observe()
    assert caplog.text.count("data_product_shadow_summary") == 1
    assert '"market.breadth.live.live_input.missing.agree":3' in caplog.text


def test_observer_defect_cannot_stop_the_existing_publisher(caplog):
    fn = Mock(side_effect=ValueError("a source payload must not be logged"))
    monitor = product_shadow.Shadow()
    monitor.observe(fn)
    monitor.observe(fn)
    assert monitor.summary() == {"observer.error": 2}
    assert "ValueError" in caplog.text and "a source payload" not in caplog.text


def test_broken_summary_and_logging_cannot_escape(monkeypatch):
    monitor = product_shadow.Shadow()
    monitor._next_summary = 0
    broken = Mock(side_effect=RuntimeError("don't include this exception's message"))
    monkeypatch.setattr(monitor, "summary", broken)
    monkeypatch.setattr(product_shadow.logger, "warning", broken)
    current = Mock()
    monitor.observe(current)
    current.assert_called_once()
    assert monitor._observer_errors == 1
    assert broken.call_count == 2


@pytest.mark.asyncio
async def test_portfolio_shadow_cannot_block_publication_or_queue_extra_cpu(monkeypatch):
    monitor = product_shadow.Shadow()
    started, release = asyncio.Event(), asyncio.Event()

    async def broken(raw, claim, now):
        started.set()
        await release.wait()
        raise ValueError("raw content must never be logged")

    monkeypatch.setattr(monitor, "portfolio", broken)
    claim = {"through": "2026-12-15", "data_hash": EDITION}
    monitor.observe(monitor.queue_portfolio, {"synthetic": True}, claim, NOW)
    task = monitor._portfolio_task
    await asyncio.wait_for(started.wait(), 1)
    for _ in range(3):
        monitor.observe(monitor.queue_portfolio, {"synthetic": True}, claim, NOW)
        assert monitor._portfolio_task is task and not task.done()
    monitor._next_summary = 0
    monkeypatch.setattr(monitor, "_emit_summary", Mock(side_effect=ValueError("summary sink")))
    release.set()
    await asyncio.wait_for(task, 1)
    assert monitor.summary() == {"observer.lab_busy": 3, "observer.error": 2}
    await monitor.stop_portfolio()
    assert monitor._portfolio_task is None

@pytest.mark.asyncio
async def test_news_shadow_uses_original_public_publication_time_not_dedup_or_private_followup(monkeypatch):
    monitor = product_shadow.Shadow()
    posted = NOW.replace(tzinfo=None) - timedelta(minutes=1)
    observed = Mock(wraps=monitor.public_news)
    monkeypatch.setattr(monitor, "public_news", observed)
    monkeypatch.setattr(news_service, "shadow", monitor)
    monkeypatch.setattr(product_shadow, "get_settings", lambda: SimpleNamespace(data_products_shadow=True))
    monkeypatch.setattr(news_service.feed_health, "observe", Mock())
    merged = SimpleNamespace(id=9, published_at=posted - timedelta(minutes=2))
    monkeypatch.setattr(news_service, "_ingest", AsyncMock(return_value=(merged, True, False)))
    deliver = AsyncMock()
    monkeypatch.setattr(news_service, "_notify_changed", deliver)
    monkeypatch.setattr(news_service, "_drain_news", AsyncMock())
    db = SimpleNamespace(scalars=AsyncMock(return_value=[]), commit=AsyncMock(), merge=AsyncMock())
    await news_service._save_batch(db, news_service.EAST,
        [{"source_name": news_service.EAST, "published_at": posted, "external_id": "synthetic-public"}], NOW)
    observed.assert_called_once_with(Provider.EASTMONEY, posted, NOW)
    await news_service._save_batch(db, news_service.ANNOUNCEMENT,
        [{"source_name": news_service.ANNOUNCEMENT, "published_at": posted, "external_id": "synthetic-workspace-path"}], NOW)
    assert observed.call_count == 1 and db.commit.await_count == 2 and deliver.await_count == 2
    assert monitor.summary() == {"events.news.event.ready.agree": 1}
