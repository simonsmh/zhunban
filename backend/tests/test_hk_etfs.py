"""Hong Kong equity ETFs listed in Shanghai/Shenzhen: discovery, peers and quote bounds."""
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from app.api import investing
from app.collect_profiles import parse
from app.engine.lab import SYMBOLS
from app.services import etf_board as board, fund_disclosures
from app.services.fund_data import Bar
from app.services.fuyao import SHANGHAI
from app.services.research_data import UNIVERSE

DAY, PRIOR = date(2026, 12, 14), date(2026, 12, 11)
HK = {code for code, f in board.FUNDS.items() if f.get("family") == "港股"}
HSI = {"159271.SZ", "159920.SZ", "513210.SH", "513600.SH", "513660.SH"}
HSCEI = {"159850.SZ", "159954.SZ", "159960.SZ", "510900.SH"}
HSTECH = {"158042.SZ", "159740.SZ", "159741.SZ", "159742.SZ", "513010.SH", "513130.SH", "513180.SH",
          "513260.SH", "513380.SH", "513580.SH", "513890.SH", "520570.SH", "520590.SH", "520920.SH"}


def test_hong_kong_members_and_benchmarks_are_observation_only():
    groups = board.HK["groups"]
    indexes = board.HK["benchmarks"]
    assert len(groups) == len({i["code"] for i in indexes.values()}) == len({i["target"] for i in indexes.values()}) == 57
    assert sum(map(len, groups.values())) == len(HK) == 206
    assert sum(s.endswith(".SH") for s in HK) == 105 and sum(s.endswith(".SZ") for s in HK) == 101
    assert not HK.intersection({"159605.SZ", "159607.SZ", "513050.SH", "513220.SH"})  # US/HK mix
    assert all(HK.isdisjoint(universe) for universe in (UNIVERSE, SYMBOLS, fund_disclosures.OBSERVED))
    for group, codes in groups.items():
        assert board.GROUPS[group] == len(codes)
        for code, name in codes.items():
            fund, profile = board.FUNDS[code], board.PROFILES["items"][code]
            assert not any(fund.get(flag) for flag in ("sampled", "research", "supplement"))
            assert fund["cross_border"] and fund["benchmark_code"] == indexes[group]["code"]
            assert name == profile["name"] == fund["name"] and group == profile["group"] == fund["group"]
            assert profile["target"] == indexes[group]["target"] and profile["size_date"] <= profile["as_of"]
            assert all(profile[k] > 0 for k in ("assets_yi", "management", "custody"))
    for name, members in (("恒生指数", HSI), ("恒生科技", HSTECH), ("恒生中国企业", HSCEI)):
        assert set(groups[name]) == members
    for a, b in (("159127.SZ", "159302.SZ"), ("513200.SH", "513700.SH"), ("159735.SZ", "513070.SH"),
                 ("159117.SZ", "159220.SZ"), ("159269.SZ", "159751.SZ"), ("159920.SZ", "159312.SZ")):
        assert board.PROFILES["items"][a]["target"] != board.PROFILES["items"][b]["target"]


def test_profile_aliases_are_scoped_and_fail_closed():
    page = ("基金全称 示例 基金简称 天弘恒生科技ETF 基金代码 520920（主代码） 基金类型 ETF "
            "净资产规模 1.23亿元 （截止至：2026年09月30日） 份额规模 1亿 "
            "管理费率 0.50% （每年） 托管费率 0.10% （每年） 销售服务费率 无 跟踪标的 恒生科技指数 ◆")
    assert parse("520920.SH", page)["name"] == "恒生科技ETF天弘"
    for before, after in (("天弘", "华夏"), ("520920", "513180"), ("恒生科技指数", "恒生指数")):
        with pytest.raises(ValueError):
            parse("520920.SH", page.replace(before, after))


def test_legacy_board_adds_missing_rows_without_backdating_quotes():
    old = board.build_board({}, DAY.isoformat(), PRIOR.isoformat(), "15:00", "test")
    old["items"] = [row for row in old["items"] if row["thscode"] not in HK]
    restored = board._restore_board(old, {})
    assert restored["updated_at"] == old["updated_at"]
    assert {row["thscode"] for row in restored["items"] if row.get("family") == "港股"
            and row["price"] is None and row["last_date"] is None} == HK
    assert next(g for g in restored["groups"] if g["name"] == "恒生科技")["covered"] == 0


@pytest.mark.asyncio
async def test_hk_close_and_charts_reuse_the_archive_and_keep_benchmarks_separate(monkeypatch):
    service = board.EtfBoard()
    monkeypatch.setattr(investing, "etf_board", service)
    monkeypatch.setattr(board, "save_dataset", AsyncMock())
    monkeypatch.setattr(board, "prune_datasets", AsyncMock())
    calls = []

    async def bars(client, api, code, start, end):
        calls.append(code)
        price = 1.1 if code in HSI else 0.9 if code in HSTECH else 1
        return "test", [Bar(PRIOR.isoformat(), 1, 1, 100), Bar(DAY.isoformat(), 1, price, 120)]

    monkeypatch.setattr(board, "fund_bars", bars)
    app = FastAPI()
    app.include_router(investing.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test", trust_env=False) as client:
        await service._close(client, DAY, PRIOR)
        await service._close(client, DAY, PRIOR)
        assert [c for c in calls if c in HK][:3] == ["159920.SZ", "513180.SH", "510900.SH"]
        assert len([c for c in calls if c in HK]) == len(HK)
        response = await client.get("/api/etfs")
        assert len(response.content) < 1024 * 1024  # chart series are not embedded in the directory
        data = response.json()
        groups = {g["name"]: g for g in data["groups"]}
        assert "港股" not in groups
        for name, change in (("恒生指数", 10), ("恒生科技", -10), ("恒生中国企业", 0)):
            g = groups[name]
            assert g["pct"] == change and g["covered"] == g["count"]
        series = (await client.get("/api/etfs/charts/batch")).json()["data"]["series"]
        for code in ("159920.SZ", "513180.SH", "510900.SH"):
            detail = (await client.get("/api/etfs/" + code)).json()
            assert detail["family"] == "港股" and detail["points"][-1][0] == DAY.isoformat()
            assert sum(series[code]["milli"]) == round(detail["points"][-1][1] * 1000)


@pytest.mark.asyncio
async def test_hk_uses_dated_batches_not_extra_priority_snapshot_requests(monkeypatch):
    service = board.EtfBoard()
    now = datetime(2026, 12, 14, 10, 0, tzinfo=SHANGHAI)
    batches, snapshots = [], []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    async def batch(client, codes):
        batches.append(codes)
        return {s: {"timestamp": now, "amount": 100, "price": 1, "previous": 1} for s in codes}

    async def snapshot(client, path, params):
        snapshots.append(params["thscode"])
        return {}

    service.api = SimpleNamespace(enabled=True, _get=snapshot)
    monkeypatch.setattr(board, "datetime", Clock)
    monkeypatch.setattr(board.fund_minutes, "dated_quotes", batch)
    monkeypatch.setattr(board, "read_dataset", AsyncMock(return_value={}))
    monkeypatch.setattr(board, "save_datasets", AsyncMock())
    await service._intraday(None, now, PRIOR)
    assert 0 < max(map(len, batches)) <= 60
    assert HK.issubset(set().union(*batches)) and HK.isdisjoint(snapshots) and snapshots
    assert all(r["price"] == 1 for r in service.board["items"] if r["thscode"] in HK)
