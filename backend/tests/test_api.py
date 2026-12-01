from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app


def test_api_end_to_end_flow():
    with TestClient(app) as client:
        # 1. Health & Market Overview
        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "ok"

        assert client.post("/api/sim/scenario", json={"scenario": "launch_window"}).status_code == 200
        r_overview = client.get("/api/market/overview")
        assert r_overview.status_code == 200
        ov = r_overview.json()
        assert ov["emotion_temp"] is not None
        assert len(ov["indices"]) == 3
        assert ov["trade_summary"]["sample_warning"] is True

        # 2. Switch to climax P0 veto scenario -> verify P0 lock
        r_p0 = client.post("/api/sim/scenario", json={"scenario": "climax_p0_veto"})
        assert r_p0.status_code == 200
        assert r_p0.json()["risk"]["risk_p0_veto"] is True

        # Attempting to open position during P0 without force_override -> 403
        r_block = client.post(
            "/api/positions",
            json={
                "stock_code": "000603",
                "stock_name": "盛达资源",
                "buy_price": 15.75,
                "shares": 1000,
                "prev_close": 14.32,
                "force_override": False,
            },
        )
        assert r_block.status_code == 403

        # 3. Switch to data_missing -> verify strict null (no zero-fill)
        r_miss = client.post("/api/sim/scenario", json={"scenario": "data_missing"})
        assert r_miss.status_code == 200
        ov_miss = client.get("/api/market/overview").json()
        assert ov_miss["seal_rate"] is None
        assert ov_miss["limit_down_count"] is None
        assert ov_miss["risk"]["risk_data_anomaly"] is True

        # 4. Restore launch_window
        client.post("/api/sim/scenario", json={"scenario": "launch_window"})

        # 5. News provenance check (100% source_name + published_at + origin_url)
        news = client.get("/api/news").json()["items"]
        assert len(news) >= 4
        for item in news:
            assert item["source_name"]
            assert item["published_at"]
            assert item["origin_url"].startswith("http")

        # 6. Watchlist & Analytics
        wl = client.get("/api/watchlist").json()
        assert len(wl["items"]) > 0
        analytics = client.get("/api/trades/analytics").json()
        assert analytics["sample_warning"] is True
        assert len(analytics["rolling_ev_curve"]) > 0
