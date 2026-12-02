from __future__ import annotations

from decimal import Decimal
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import market_data
from app.services.adapters import (
    LiveOrderbookSnapshot,
    OrderbookLevel,
    OrderbookStateTracker,
    UpstreamCircuitBreaker,
    to_eastmoney_secid,
    to_tencent_symbol,
)


def test_symbol_normalization():
    assert to_tencent_symbol("600519") == "sh600519"
    assert to_tencent_symbol("000603") == "sz000603"
    assert to_eastmoney_secid("601100") == "1.601100"
    assert to_eastmoney_secid("002472") == "0.002472"


def test_circuit_breaker_3_strike_open():
    cb = UpstreamCircuitBreaker(fail_threshold=3, open_seconds=60.0)
    assert cb.allow_request() is True
    cb.record_failure()
    cb.record_failure()
    assert cb.allow_request() is True
    cb.record_failure()
    assert cb.allow_request() is False
    cb.record_success()
    assert cb.allow_request() is True


def test_orderbook_state_tracker_ask1_decay_and_break_transition():
    tracker = OrderbookStateTracker()

    # Tick 1: Ask1 = 1000万 just below limit-up (11.00)
    ob1 = LiveOrderbookSnapshot(
        stock_code="000603",
        stock_name="盛达资源",
        prev_close=Decimal("10.00"),
        open_price=Decimal("10.20"),
        current_price=Decimal("10.99"),
        high_price=Decimal("10.99"),
        low_price=Decimal("10.15"),
        pct_change=9.90,
        vwap=Decimal("10.60"),
        turnover_pct=12.0,
        float_cap_yi=100.0,
        vol_ratio=2.1,
        amount_wan=50000.0,
        bids=[OrderbookLevel(10.98, 500, 54.9)],
        asks=[OrderbookLevel(11.00, 9091, 1000.0)],
        seal_amount_wan=0.0,
        ask1_amount_wan=1000.0,
        ask1_to_5_total_wan=1000.0,
    )
    m1 = tracker.update(ob1)
    assert m1["ask1_decay_3s_pct"] == 0.0
    assert m1["broken_count"] == 0

    # Tick 2: Ask1 rapidly consumed from 1000万 -> 350万 (65% decay -> triggers Mode A)
    ob2 = LiveOrderbookSnapshot(
        **{**ob1.__dict__, "ask1_amount_wan": 350.0, "asks": [OrderbookLevel(11.00, 3182, 350.0)]}
    )
    m2 = tracker.update(ob2)
    assert m2["ask1_decay_3s_pct"] == 65.0

    # Tick 3: Sealed at limit-up 11.00 with 4000万 bid1
    ob3 = LiveOrderbookSnapshot(
        **{
            **ob1.__dict__,
            "current_price": Decimal("11.00"),
            "high_price": Decimal("11.00"),
            "pct_change": 10.0,
            "ask1_amount_wan": 0.0,
            "seal_amount_wan": 4000.0,
            "bids": [OrderbookLevel(11.00, 36364, 4000.0)],
            "asks": [OrderbookLevel(0.0, 0, 0.0)],
        }
    )
    m3 = tracker.update(ob3)
    assert m3["first_touch_time"] is not None
    assert m3["broken_count"] == 0

    # Tick 4: Broken board pullback to 10.85 (-1.5% from limit-up)
    ob4 = LiveOrderbookSnapshot(
        **{
            **ob1.__dict__,
            "current_price": Decimal("10.85"),
            "high_price": Decimal("11.00"),
            "pct_change": 8.5,
            "ask1_amount_wan": 200.0,
            "seal_amount_wan": 0.0,
        }
    )
    m4 = tracker.update(ob4)
    assert m4["broken_count"] == 1
    assert m4["max_pullback_after_break_pct"] == 1.5


def test_live_quote_lookup_and_live_feed_api():
    with TestClient(app) as client:
        # 1. Live quote lookup for 000603 (Tencent/Sina real L5 orderbook)
        r_q = client.get("/api/quotes/lookup?code=000603")
        assert r_q.status_code == 200
        q = r_q.json()
        assert q["stock_code"] == "000603"
        assert q["prev_close"] > 0
        assert len(q["bids"]) == 5
        assert len(q["asks"]) == 5
        assert q["source"] in ("eastmoney_l5", "tencent_l5", "sina_l5")

        # 2. Switch to live_feed and verify real overview + watchlist L5
        r_live = client.post("/api/sim/scenario", json={"scenario": "live_feed"})
        assert r_live.status_code == 200
        ov = client.get("/api/market/overview").json()
        assert ov["scenario"] == "live_feed"
        assert ov["indices"][0]["price"] is not None
        assert ov["turnover_trillion"] is not None
        assert ov["limit_up_count"] is not None
        assert len(ov["intraday_series"]) > 0

        wl = client.get("/api/watchlist").json()
        assert len(wl["items"]) > 0
        assert len(wl["items"][0]["live"]["bids"]) == 5
        assert len(wl["items"][0]["live"]["asks"]) == 5

        # 3. Restore default demo scenario so dev state stays predictable
        client.post("/api/sim/scenario", json={"scenario": "launch_window"})


def test_kline_endpoint_day_and_intraday(monkeypatch):
    fetch_live_minutes = market_data.fetch_intraday_minute_bars

    async def fetch_minutes(client, code, is_index=False):
        if code != "000603" or is_index:
            return await fetch_live_minutes(client, code, is_index=is_index)
        return {
            "name": "盛达资源", "prev_close": 25.0, "source": "tencent_intraday",
            "intraday": [
                {"time": f"09:{minute}", "price": 25.5, "vwap": 25.4, "volume": 1000}
                for minute in range(30, 42)
            ],
        }

    monkeypatch.setattr(market_data, "fetch_intraday_minute_bars", fetch_minutes)
    with TestClient(app) as client:
        # 1. Server snapshot daily K-line & intraday
        r_day = client.get("/api/market/kline?code=000001&period=day&is_index=true&limit=60")
        assert r_day.status_code == 200
        d = r_day.json()
        assert d["status"] == "OK"
        assert len(d["bars"]) == 60
        assert d["bars"][-1]["ma5"] is not None
        assert d["bars"][-1]["ma20"] is not None

        # 2. Live chart routing for 000603, with a fixed intraday window.
        client.post("/api/sim/scenario", json={"scenario": "live_feed"})
        r_stock_day = client.get("/api/market/kline?code=000603&period=day&is_index=false&limit=40")
        assert r_stock_day.status_code == 200
        sd = r_stock_day.json()
        assert sd["status"] == "OK"
        assert len(sd["bars"]) >= 30
        assert sd["limit_up_price"] is not None

        r_stock_min = client.get("/api/market/kline?code=000603&period=intraday&is_index=false")
        assert r_stock_min.status_code == 200
        sm = r_stock_min.json()
        assert sm["status"] == "OK"
        assert len(sm["intraday"]) > 10
        assert "vwap" in sm["intraday"][0]

        client.post("/api/sim/scenario", json={"scenario": "launch_window"})

