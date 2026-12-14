"""Treasury search spans maturities; each benchmark keeps its own statistics."""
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

TARGETS = {
    "511160.SH": "中证1-3年国债指数",
    "511010.SH": "上证5年期国债指数",
    "511020.SH": "中证5-10年期国债活跃券指数",
    "511260.SH": "上证10年期国债指数",
    "511090.SH": "中债-30年期国债财富(总值)指数",
    "511130.SH": "上证30年期国债指数",
    "511100.SH": "上证基准做市国债指数",
}
ORIGINAL = "511010.SH"
DAY, PRIOR = date(2026, 12, 14), date(2026, 12, 11)


def test_treasury_benchmarks_and_research_boundary():
    members = {s for s, f in board.FUNDS.items() if f.get("family") == "国债"}
    assert members == set(TARGETS)
    assert "511580.SH" not in members  # Its index also includes policy bank bonds.
    assert members.intersection(UNIVERSE) == members.intersection(SYMBOLS) == {ORIGINAL}
    assert members.intersection(fund_disclosures.TRACKED) == {ORIGINAL}
    assert board.FUNDS[ORIGINAL]["name"] == UNIVERSE[ORIGINAL]
    assert {s for s in members if board.FUNDS[s].get("research")} == {ORIGINAL}
    assert {s for s in members if board.FUNDS[s]["sampled"]} == {ORIGINAL}
    assert len({board.FUNDS[s]["group"] for s in members}) == len(TARGETS)
    for code, target in TARGETS.items():
        row, profile = board.FUNDS[code], board.PROFILES["items"][code]
        assert row["name"] == profile["name"] and row["group"] == profile["group"]
        assert profile["target"] == target
        assert profile["assets_yi"] > 0 and profile["management"] > 0 and profile["custody"] > 0
        assert not row.get("cross_border") and not row.get("supplement")


def test_restore_legacy_treasury_only_remaps_the_original_quote():
    day = DAY.isoformat()
    saved = {
        "date": day, "previous_date": PRIOR.isoformat(), "slot": "15:00", "calendar": "test",
        "updated_at": f"{day}T15:01:00+08:00",
        "items": [{"thscode": ORIGINAL, "group": "国债", "price": 104, "amount": 150, "base": 100}],
    }
    restored = board._restore_board(saved, {ORIGINAL: {"points": [[day, 104]]}})
    groups = {g["name"]: g for g in restored["groups"]}
    rows = {r["thscode"]: r for r in restored["items"]}
    assert "国债" not in groups and groups["5年国债"]["ratio"] == 1.5
    assert rows[ORIGINAL]["price"] == 104 and rows[ORIGINAL]["last_date"] == day
    assert rows[ORIGINAL]["family"] == "国债" and rows[ORIGINAL]["group"] == "5年国债"
    assert all(rows[s]["price"] is None and rows[s]["last_date"] is None for s in TARGETS.keys() - {ORIGINAL})
    assert restored["updated_at"] == saved["updated_at"]


@pytest.mark.asyncio
async def test_public_treasury_quotes_and_charts_keep_the_two_30y_indices_separate(monkeypatch):
    service = board.EtfBoard()
    monkeypatch.setattr(investing, "etf_board", service)
    monkeypatch.setattr(board, "save_dataset", AsyncMock())
    monkeypatch.setattr(board, "prune_datasets", AsyncMock())

    async def bars(client, api, code, start, end):
        if code not in TARGETS:
            return "test", []
        price = 99 if code == "511130.SH" else 101
        return "test", [Bar(PRIOR.isoformat(), 100, 100, 100), Bar(DAY.isoformat(), 100, price, 200)]

    monkeypatch.setattr(board, "fund_bars", bars)
    app = FastAPI()
    app.include_router(investing.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test", trust_env=False) as client:
        await service._close(client, DAY, PRIOR)
        data = (await client.get("/api/etfs")).json()
        assert {r["thscode"] for r in data["items"] if r.get("family") == "国债"} == set(TARGETS)
        groups = {g["name"]: g for g in data["groups"]}
        assert groups["中债30年国债"]["pct"] == 1 and groups["上证30年国债"]["pct"] == -1
        series = (await client.get("/api/etfs/charts/batch")).json()["data"]["series"]
        for code in TARGETS:
            detail = (await client.get("/api/etfs/" + code)).json()
            assert detail["thscode"] == code
            diff = -1 if code == "511130.SH" else 1
            assert detail["points"][-1] == [DAY.isoformat(), 100 + diff]
            assert series[code]["milli"] == [100000, 1000 * diff]
