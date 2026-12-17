from dataclasses import replace
from datetime import date, datetime, timedelta
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import Settings
from app.services import fund_disclosures, lab, research_cache
from app.services.data_products import (
    LocalSource, POLICIES, Product, Proof, Purpose, Requirement, Result,
    Scope, matched_raw_edition, resolve, select_etf_valuation,
)
from app.services.data_sources import Basis, Clock, Provider, SHANGHAI, Status, continuous
from app.services.fund_data import Bar
from app.services.market_breadth import LiveBreadth, choose
from app.services.research_data import data_digest

NOW = datetime(2026, 12, 17, 10, 24, 48, tzinfo=SHANGHAI)
EDITION = "ab11f54334a8a17940a4c23947aac1cc3a338007eaa6eafc00403c61dc73aedb"


def product_proof(**more):
    return replace(Proof(NOW.date(), Clock.EXCHANGE, NOW, Provider.EASTMONEY, Scope.SH_SZ,
                         NOW - timedelta(seconds=54)), **more)


def test_manifest_covers_the_platform_but_does_not_promote_display_or_unclassified_scope():
    assert set(POLICIES) == set(Product) and "data_products_shadow" not in Settings.model_fields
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



def test_active_same_session_valuation_uses_only_raw_and_respects_cutoff():
    latest = date(2026, 12, 16)
    navs = {"2026-12-15": 1, "2026-12-17": 0.9}
    closes = {"2026-12-15": 1.02, "2026-12-16": 1.3, "2026-12-17": 2}
    matched = select_etf_valuation(navs, closes, latest, basis=Basis.RAW)
    assert (matched.day, matched.nav, matched.close) == ("2026-12-15", 1, 1.02)
    assert select_etf_valuation(navs, closes, latest, basis=Basis.ADJUSTED) is None
    assert select_etf_valuation(navs, {"2026-12-16": 1.3}, latest, basis=Basis.RAW) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("primary", [True, False])
async def test_active_etf_disclosure_same_day_reader_preserves_priority_and_public_body(monkeypatch, primary):
    through = date(2026, 12, 16)
    past = through - timedelta(days=1)
    nav_ms = int(datetime.combine(past, datetime.min.time(), SHANGHAI).timestamp() * 1000)
    api = SimpleNamespace(_get=AsyncMock(return_value={"item": [{"nav_date": nav_ms, "unit_nav": 1.0}]}))
    closes = [Bar(past.isoformat(), 1.0, 1.02, 10000), Bar(through.isoformat(), 1.2, 1.25, 10000)]
    primary_raw = AsyncMock(return_value=closes if primary else [])
    fallback = AsyncMock(return_value={past.isoformat(): [1, 1.02]})
    monkeypatch.setattr(fund_disclosures, "east_bars", primary_raw)
    monkeypatch.setattr(fund_disclosures, "tencent_unadjusted", fallback)
    result = await fund_disclosures.comparison(None, api, "513500.SH", through)
    assert result == {"day": past.isoformat(), "close": 1.02, "nav": 1.0,
                      "source": "东方财富" if primary else "腾讯", "gap_pct": 2.0}
    assert primary_raw.await_args.kwargs == {"adjusted": False}
    assert fallback.await_count == int(not primary)
    api._get.assert_awaited_once()
    if primary:
        primary_raw.return_value = [closes[-1]]  # Newer unpaired close isn't a reason to hit fallback.
        assert await fund_disclosures.comparison(None, api, "513500.SH", through) is None
        fallback.assert_not_awaited()


def test_active_annual_cache_uses_shared_exact_raw_pin_without_changing_digest():
    end = "2026-12-16"
    raw = {"end": end, "hash": EDITION, "fetched_at": end + "T16:30:00+08:00"}
    report = dict.fromkeys(sorted(research_cache.FIELDS))
    report.update(as_of=end, hash=EDITION, fetched_at=raw["fetched_at"])
    cache = {"report": report, "identity": "fixture", "digest": research_cache._digest(report)}
    assert research_cache._read(cache, "fixture", raw) is report
    assert research_cache._read(cache, "fixture", {**raw, "hash": "0" * 64}) is None
    assert research_cache._read(cache, "fixture", {**raw, "end": "2026-12-15"}) is None
    assert not matched_raw_edition(Product.ETF_CHART, end, EDITION, through=end, data_hash=EDITION)


@pytest.mark.asyncio
async def test_active_lab_requires_current_full_pin_but_can_publish_verified_shorter_pair(monkeypatch):
    end, through = "2026-12-16", "2026-12-15"
    assets = {"510300.SH": {"bars": {through: [10, 11], end: [12, 13]}, "splits": {}, "dividends": {}}}
    raw = {"assets": assets, "hash": data_digest(assets), "end": end, "fetched_at": end + "T16:30:00+08:00"}
    data = {"through": through, "data_hash": data_digest(assets, through)}
    assert data["data_hash"] != raw["hash"]
    annual = {"as_of": end, "hash": raw["hash"], "paired": {"through": through}}
    monkeypatch.setattr(lab.research, "report", annual)
    archive = AsyncMock(return_value={**raw, "hash": data["data_hash"]})
    prices = AsyncMock(return_value={"history": "fixture"})
    monkeypatch.setattr(lab, "read_dataset", archive)
    monkeypatch.setattr(lab, "restore_prices", prices)
    monkeypatch.setattr(lab, "project", lambda *_: data.copy())
    monkeypatch.setattr(lab, "CUT", through)
    candidate = lab.Lab()
    initial_etag = candidate.etag
    await candidate.refresh()
    assert candidate.etag == initial_etag and json.loads(candidate.body)["study"] is None
    prices.assert_not_awaited()
    archive.return_value = raw
    await candidate.refresh()
    body = json.loads(candidate.body)
    assert candidate.etag != initial_etag and body["study"] == data and body["error"] is not None
    prices.assert_awaited_once()


@pytest.mark.asyncio
async def test_breadth_retry_never_redates_a_verified_public_observation():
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
    live = []
    for at in (outage, received, retry):
        await feed.refresh(at, None, readers, received_clock=lambda: at)
        value, _ = choose(at.date(), at, feed.latest, None)
        live.append(value)
    assert live[0] is None and live[1] is live[2]
    assert feed.latest.stored()["observed_at"] == stamp.isoformat()
    assert feed.latest.stored()["received_at"] == received.isoformat()
    expired = stamp + timedelta(seconds=91)
    value, _ = choose(expired.date(), expired, feed.latest, None)
    assert value is None
    assert east.await_count == 3
