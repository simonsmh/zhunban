"""The SGE spot list is a search collection, not a single performance series."""
from datetime import date
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from app.api import investing
from app.engine.lab import SYMBOLS
from app.services import etf_board as board, fund_disclosures
from app.services.fund_data import Bar
from app.services.research_data import UNIVERSE

AU = {"518880.SH", "518800.SH", "159934.SZ", "159937.SZ", "518850.SH", "518660.SH", "159812.SZ"}
SHAU = {"518680.SH", "518600.SH", "518860.SH", "518890.SH", "159830.SZ", "159834.SZ", "159831.SZ"}
GOLD = AU | SHAU
ORIGINAL = "518880.SH"
DAY, PRIOR = date(2026, 12, 14), date(2026, 12, 11)


def test_gold_directory_matches_sge_and_profiles_without_extending_research():
    for group, expected in (("黄金9999", AU), ("上海金", SHAU)):
        assert {s for s, f in board.FUNDS.items() if f["group"] == group} == expected
        assert {s for s, p in board.PROFILES["items"].items() if p["target"] == group} == expected
        for code in expected:
            fund, profile = board.FUNDS[code], board.PROFILES["items"][code]
            assert fund["name"] == profile["name"] and fund["group"] == profile["group"]
            assert profile["assets_yi"] > 0 and profile["management"] > 0 and profile["custody"] > 0
            assert not fund.get("cross_border") and not fund.get("supplement")
    assert GOLD.intersection(UNIVERSE) == GOLD.intersection(SYMBOLS) == {ORIGINAL}
    assert GOLD.intersection(fund_disclosures.TRACKED) == {ORIGINAL}
    assert {s for s in GOLD if board.FUNDS[s].get("research")} == {ORIGINAL}
    assert {s for s in GOLD if board.FUNDS[s]["sampled"]} == {ORIGINAL}


def test_legacy_gold_snapshot_retains_huaan_without_inventing_new_prices():
    day = DAY.isoformat()
    quote = {"date": day, "slot": "15:00", "price": 7.5, "amount": 200, "base": 100, "source": "test"}
    saved = board.build_board({ORIGINAL: quote}, day, PRIOR.isoformat(), "15:00", "test")
    saved["items"] = [r for r in saved["items"] if r["thscode"] not in GOLD - {ORIGINAL}]
    next(r for r in saved["items"] if r["thscode"] == ORIGINAL)["group"] = "黄金"
    restored = board._restore_board(saved, {ORIGINAL: {"points": [[day, 7.5]]}})
    groups = {g["name"]: g for g in restored["groups"]}
    rows = {r["thscode"]: r for r in restored["items"]}
    assert "黄金" not in groups
    assert groups["黄金9999"]["covered"] == 1 and groups["黄金9999"]["ratio"] == 2
    assert groups["上海金"]["covered"] == 0 and groups["上海金"]["pct"] is None
    assert rows[ORIGINAL]["price"] == 7.5 and rows[ORIGINAL]["last_date"] == day
    assert all(rows[code]["price"] is None for code in GOLD - {ORIGINAL})
    assert restored["updated_at"] == saved["updated_at"]


@pytest.mark.asyncio
async def test_gold_aggregates_and_date_aligned_charts_use_distinct_quotes(monkeypatch):
    service = board.EtfBoard()
    monkeypatch.setattr(investing, "etf_board", service)
    monkeypatch.setattr(board, "save_dataset", AsyncMock())
    monkeypatch.setattr(board, "prune_datasets", AsyncMock())

    async def bars(client, api, code, start, end):
        if code not in GOLD:
            return "test", []
        price, turnover = (7.07, 120) if code in AU else (6.93, 80)
        return "test", [Bar(PRIOR.isoformat(), 7, 7, 100), Bar(DAY.isoformat(), 7, price, turnover)]

    monkeypatch.setattr(board, "fund_bars", bars)
    app = FastAPI()
    app.include_router(investing.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test", trust_env=False) as client:
        await service._close(client, DAY, PRIOR)
        data = (await client.get("/api/etfs")).json()
        groups = {g["name"]: g for g in data["groups"]}
        for name, change, ratio in (("黄金9999", 1, 1.2), ("上海金", -1, 0.8)):
            g = groups[name]
            assert g["count"] == g["covered"] == g["paired"] == 7
            assert g["pct"] == change and g["ratio"] == ratio
        series = (await client.get("/api/etfs/charts/batch")).json()["data"]["series"]
        for code in GOLD:
            detail = (await client.get("/api/etfs/" + code)).json()
            assert detail["thscode"] == code
            assert detail["points"][-1] == [DAY.isoformat(), 7.07 if code in AU else 6.93]
            assert series[code]["milli"] == [7000, 70 if code in AU else -70]
