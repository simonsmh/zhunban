from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app import main
from app.api import routes
from app.api.schemas import ScenarioSwitchRequest
from app.db.models import AlertHistory
from app.engine.rules import RuleEngine, RuleSignal
from app.services import push_service as push_module
from app.services.market_data import MARKET_TIMEZONE, MarketOverviewSnapshot


def frozen_clock(beijing_time: str) -> type[datetime]:
    utc_time = datetime.fromisoformat(beijing_time).replace(tzinfo=MARKET_TIMEZONE).astimezone(timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return utc_time.replace(tzinfo=None) if tz is None else utc_time.astimezone(tz)

    return Clock


def market_snapshot(scenario: str, trade_date: str) -> MarketOverviewSnapshot:
    return MarketOverviewSnapshot(
        trade_date=trade_date,
        updated_at="09:15:00",
        freshness_tag="盘中实时",
        data_source="eastmoney_live",
        data_source_label="东方财富",
        is_snapshot_delayed=False,
        scenario=scenario,
        broken_rate=55.0,
        limit_down_count=18,
    )


def alert_signal(signal_type: str = "P0_TRIGGERED") -> RuleSignal:
    return RuleSignal(
        level="P0",
        stock_code=None,
        stock_name=None,
        title="风控告警",
        body="测试告警正文",
        source_footer="行情源：东方财富",
        target_url="/",
        signal_type=signal_type,
    )


def scalar_rows(rows):
    return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("beijing_time", "scenario", "trade_date", "expected_notifications"),
    [
        ("2026-12-02T09:15:00", "live_feed", "2026-12-02", 1),
        ("2026-12-02T15:05:00", "live_feed", "2026-12-02", 0),
        ("2026-12-02T10:00:00", "live_feed", "2026-12-01", 0),
        ("2026-12-02T10:00:00", "climax_p0_veto", "2026-12-02", 0),
    ],
)
async def test_market_tick_broadcasts_snapshot_without_out_of_window_alerts(
    monkeypatch, beijing_time, scenario, trade_date, expected_notifications
):
    refresh = AsyncMock(return_value=market_snapshot(scenario, trade_date))
    enqueue = AsyncMock()
    broadcast = AsyncMock()
    rules = RuleEngine()
    transition = Mock(wraps=rules.check_p0_transition_signal)
    monkeypatch.setattr(main, "datetime", frozen_clock(beijing_time))
    monkeypatch.setattr(main, "market_service", SimpleNamespace(
        scenario=scenario, last_snapshot_at=None, refresh_market_snapshot=refresh,
    ))
    monkeypatch.setattr(main, "rule_engine", rules)
    monkeypatch.setattr(rules, "check_p0_transition_signal", transition)
    monkeypatch.setattr(main, "push_service", SimpleNamespace(enqueue=enqueue))
    monkeypatch.setattr(main, "ws_manager", SimpleNamespace(active_count=1, broadcast=broadcast))

    await main._scheduled_market_tick()

    refresh.assert_awaited_once()
    assert broadcast.await_args.args[0] == "market_overview"
    assert enqueue.await_count == expected_notifications
    assert transition.call_count == expected_notifications


@pytest.mark.asyncio
async def test_switching_demo_keeps_snapshot_and_does_not_notify(monkeypatch):
    scenario = "climax_p0_veto"
    snap = market_snapshot(scenario, "2026-12-02")
    enqueue = AsyncMock()
    broadcast = AsyncMock()
    monkeypatch.setattr(routes, "market_service", SimpleNamespace(
        scenario=scenario, latest_snapshot=snap, set_scenario=Mock(return_value=snap),
    ))
    monkeypatch.setattr(routes, "rule_engine", RuleEngine())
    monkeypatch.setattr(routes, "push_service", SimpleNamespace(enqueue=enqueue))
    monkeypatch.setattr(routes, "ws_manager", SimpleNamespace(broadcast=broadcast))

    result = await routes.switch_scenario(ScenarioSwitchRequest(scenario=scenario), db=None)

    assert result["risk"]["risk_p0_veto"] is True
    assert broadcast.await_args.args[0] == "market_overview"
    enqueue.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("beijing_time", ["2026-12-02T15:05:00", "2026-12-05T10:00:00"])
async def test_push_service_drops_automatic_alert_before_delivery_or_persistence(monkeypatch, beijing_time):
    broadcast = AsyncMock()
    database = Mock()
    monkeypatch.setattr(push_module, "datetime", frozen_clock(beijing_time))
    monkeypatch.setattr(push_module, "ws_manager", SimpleNamespace(broadcast=broadcast))
    monkeypatch.setattr(push_module, "AsyncSessionLocal", database)

    result = await push_module.PushService().dispatch_signal(alert_signal())

    assert result["status"] == "OFF_HOURS"
    broadcast.assert_not_awaited()
    database.assert_not_called()


@pytest.mark.asyncio
async def test_webhook_retry_does_not_send_after_cutoff(monkeypatch):
    clocks = iter((frozen_clock("2026-12-02T15:04:59"), frozen_clock("2026-12-02T15:05:00")))
    service = push_module.PushService()
    deliver = AsyncMock(return_value=(False, "temporary failure", False))
    monkeypatch.setattr(push_module, "datetime", SimpleNamespace(now=lambda tz: next(clocks).now(tz)))
    monkeypatch.setattr(push_module, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(service, "_deliver_once", deliver)

    result = await service._deliver_with_retry(SimpleNamespace(), alert_signal())

    assert result == (False, "temporary failure", False)
    deliver.assert_awaited_once()


@pytest.mark.asyncio
async def test_manual_test_push_bypasses_time_window_and_stores_utc(monkeypatch):
    clock = frozen_clock("2026-12-02T00:10:17")
    broadcast = AsyncMock()
    session = SimpleNamespace(
        execute=AsyncMock(return_value=scalar_rows([])),
        add=Mock(),
        commit=AsyncMock(),
        refresh=AsyncMock(),
    )

    class SessionContext:
        async def __aenter__(self):
            return session

        async def __aexit__(self, *_args):
            return None

    monkeypatch.setattr(push_module, "datetime", clock)
    monkeypatch.setattr(push_module, "ws_manager", SimpleNamespace(broadcast=broadcast))
    monkeypatch.setattr(push_module, "AsyncSessionLocal", SessionContext)

    result = await push_module.PushService().dispatch_signal(alert_signal("TEST_PUSH"))

    assert result["status"] == "DELIVERED"
    assert broadcast.await_args.args[0] == "alert"
    payload = broadcast.await_args.args[1]
    assert datetime.fromisoformat(payload["timestamp"]) == clock.now(timezone.utc)
    record = session.add.call_args.args[0]
    assert record.created_at == datetime(2026, 12, 1, 16, 10, 17)
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_alert_history_exposes_legacy_naive_utc_with_offset():
    row = AlertHistory(id=1, created_at=datetime(2026, 12, 1, 16, 10, 17))
    db = SimpleNamespace(execute=AsyncMock(return_value=scalar_rows([row])))

    result = await routes.list_alert_history(db)

    timestamp = datetime.fromisoformat(result["items"][0]["created_at"])
    assert timestamp == datetime(2026, 12, 1, 16, 10, 17, tzinfo=timezone.utc)
    assert timestamp.astimezone(MARKET_TIMEZONE).isoformat() == "2026-12-02T00:10:17+08:00"
