"""Offline regression tests for public ETF coverage, not research selection."""
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from app.api import investing
from app.collect_profiles import save
from app.engine.lab import SYMBOLS
from app.services import etf_board as board, fund_disclosures as notices
from app.services.fund_data import Bar
from app.services.fuyao import SHANGHAI
from app.services.research_data import UNIVERSE

NASDAQ = {"513100.SH", "159941.SZ", "513300.SH"}
SP500 = {"159612.SZ", "159655.SZ", "513500.SH", "513650.SH"}
DAY, PRIOR = date(2026, 12, 14), date(2026, 12, 11)


def test_nasdaq_group_and_peer_profiles_are_observation_only(tmp_path):
    assert set(notices.NASDAQ100) == NASDAQ
    assert set(notices.SP500) == SP500
    assert {s for s, row in board.FUNDS.items() if row["group"] == "纳斯达克100"} == NASDAQ
    assert {s for s, row in board.FUNDS.items() if row["group"] == "标普500"} == SP500
    assert {s for s, row in board.FUNDS.items() if row.get("supplement")} == SP500
    assert {s for s, row in board.FUNDS.items() if row.get("research")} == set(UNIVERSE)
    assert NASDAQ.isdisjoint(UNIVERSE) and NASDAQ.isdisjoint(SYMBOLS)
    assert all(board.FUNDS[s]["cross_border"] and board.FUNDS[s]["sampled"] for s in NASDAQ | SP500)
    profiles = board.PROFILES["items"]
    assert {s for s, profile in profiles.items() if profile["target"] == "纳斯达克100指数"} == NASDAQ
    assert {s for s, profile in profiles.items() if profile["target"] == "标准普尔500指数"} == SP500
    # The collector rejects partial directories and groups mixing different indices.
    observed = max(p.get("as_of", board.PROFILES["as_of"]) for p in profiles.values())
    save(profiles, tmp_path / "review", date.fromisoformat(observed))


def test_restore_legacy_sp500_quotes_under_their_own_index():
    day = DAY.isoformat()
    quote = {"date": day, "slot": "15:00", "price": 1.2, "amount": 150, "base": 100, "source": "test"}
    saved = board.build_board({"513500.SH": quote}, day, PRIOR.isoformat(), "15:00", "test")
    for row in saved["items"]:
        if row["thscode"] in SP500:
            row["group"] = "跨境宽基"
    for group in saved["groups"]:
        if group["name"] == "标普500":
            group["name"] = "跨境宽基"
    restored = board._restore_board(saved, {"513500.SH": {"points": [[day, 1.2]]}})
    rows = {r["thscode"]: r for r in restored["items"] if r["group"] == "标普500"}
    groups = {g["name"]: g for g in restored["groups"]}
    assert set(rows) == SP500 and "跨境宽基" not in groups
    assert groups["标普500"]["ratio"] == 1.5 and groups["标普500"]["covered"] == 1
    assert rows["513500.SH"]["price"] == 1.2 and rows["513500.SH"]["last_date"] == day
    assert restored["updated_at"] == saved["updated_at"]


def test_restore_old_snapshot_keeps_new_funds_visible_without_fake_quotes():
    saved = board.build_board({}, DAY.isoformat(), PRIOR.isoformat(), "15:00", "test")
    saved["items"] = [row for row in saved["items"] if row["thscode"] not in NASDAQ]
    restored = board._restore_board(saved, {})
    group = next(g for g in restored["groups"] if g["name"] == "纳斯达克100")
    assert group["count"] == 3 and group["covered"] == 0 and group["pct"] is None
    assert all(row["price"] is None for row in restored["items"] if row["thscode"] in NASDAQ)
    assert restored["updated_at"] == saved["updated_at"]


@pytest.mark.asyncio
async def test_nasdaq_close_flows_to_public_directory_detail_and_chart_pack(monkeypatch):
    service = board.EtfBoard()
    monkeypatch.setattr(investing, "etf_board", service)
    monkeypatch.setattr(board, "save_dataset", AsyncMock())
    monkeypatch.setattr(board, "prune_datasets", AsyncMock())

    async def bars(client, api, code, start, end):
        if code in NASDAQ:
            return "test", [Bar(PRIOR.isoformat(), 1, 1, 100), Bar(DAY.isoformat(), 1, 1.1, 200)]
        if code in SP500:
            return "test", [Bar(PRIOR.isoformat(), 1, 1, 100), Bar(DAY.isoformat(), 1, 0.9, 300)]
        return "test", []

    monkeypatch.setattr(board, "fund_bars", bars)
    app = FastAPI()
    app.include_router(investing.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test", trust_env=False) as client:
        await service._close(client, DAY, PRIOR)
        data = (await client.get("/api/etfs")).json()
        groups = {g["name"]: g for g in data["groups"]}
        assert groups["纳斯达克100"]["covered"] == 3
        assert groups["纳斯达克100"]["pct"] == 10
        assert groups["纳斯达克100"]["ratio"] == 2
        assert groups["标普500"]["covered"] == 4
        assert groups["标普500"]["pct"] == -10
        pack = (await client.get("/api/etfs/charts/batch")).json()
        assert pack["version"] == data["chart_version"]
        for code in NASDAQ:
            detail = (await client.get("/api/etfs/" + code.lower())).json()
            assert detail["thscode"] == code
            assert detail["points"] == [[PRIOR.isoformat(), 1], [DAY.isoformat(), 1.1]]
            assert pack["data"]["series"][code]["milli"] == [1000, 100]
        assert (await client.get("/api/etfs/000000.SH")).status_code == 404


@pytest.mark.asyncio
async def test_nasdaq_disclosures_do_not_extend_existing_research_alerts(monkeypatch):
    now = datetime.now(SHANGHAI)
    days = [now.date() + timedelta(days=n) for n in (-1, 0, 1)]
    service = notices.Disclosures()
    service._api = SimpleNamespace(enabled=True)
    item = {"date": now.date().isoformat(), "title": "溢价风险提示", "tags": ["折溢价"]}
    monkeypatch.setattr(notices, "notices", AsyncMock(return_value=[item]))
    monkeypatch.setattr(notices, "comparison", AsyncMock(return_value={"day": days[0].isoformat()}))
    monkeypatch.setattr(notices, "save_dataset", AsyncMock())
    monkeypatch.setattr(notices, "httpx", SimpleNamespace(AsyncClient=lambda **kwargs: AsyncMock()))
    assert await service.refresh(days)
    for code in NASDAQ:
        assert service.data[code]["notices"] == [item]
        assert service.data[code]["basis"]["day"] == days[0].isoformat()
    alerts = {signal.stock_code for signal, _ in service.updates(days)}
    assert alerts == set(UNIVERSE) | SP500
