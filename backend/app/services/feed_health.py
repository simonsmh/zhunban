"""Availability of the three public feeds. Publication frequency is not a heartbeat."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.config import get_settings
from app.db.datasets import read_dataset, save_dataset
from app.engine.rules import RuleSignal
from app.services.data_sources import SHANGHAI, recent_event
from app.services.ws_manager import ws_manager

KEY = "news.health.v1"
JIN10 = "金十数据"
SINA = "新浪财经 7×24"
EAST = "东方财富 7×24 快讯"
NAMES = {JIN10: "jin10", SINA: "sina", EAST: "east"}
_state: dict[str, dict] = {}
_last_signals: dict[str, tuple[bool, bool]] = {}


def threshold() -> timedelta:
    # A deliberately slow polling configuration must not report an incident between healthy polls.
    return timedelta(seconds=max(300, 3 * get_settings().news_poll_seconds))


def _since(row: dict) -> datetime:
    return datetime.fromisoformat(row["last_success"] or row["first_check"])


async def restore() -> None:
    saved = await read_dataset(KEY) or {}
    _state.clear()
    _last_signals.clear()
    for name in NAMES:
        if name in saved:
            _state[name] = saved[name]


async def persist() -> None:
    if _state:
        await save_dataset(KEY, _state.copy())
        await publish_changes()


def observe(name: str, rows: list[dict], received: datetime) -> None:
    if name not in NAMES:
        return
    previous = _state.get(name, {})
    stamps = [r["published_at"] for r in rows if recent_event(
        r["published_at"].replace(tzinfo=SHANGHAI), received, future=timedelta(seconds=30))]
    stamp = received.isoformat(timespec="seconds")
    record = {**previous, "first_check": previous.get("first_check", stamp), "checked_at": stamp,
              "ok": bool(stamps), "last_success": previous.get("last_success")}
    if stamps:
        if previous and received - _since(previous) >= threshold():
            record.update(gap_since=_since(previous).isoformat(), recovered_at=stamp)
        record.update(last_success=stamp, latest=max(stamps).replace(tzinfo=SHANGHAI).isoformat())
    _state[name] = record


def view() -> dict[str, dict]:
    now = datetime.now(SHANGHAI)
    limit = threshold()
    return {name: {**row, "stale": now - _since(row) >= limit, "threshold_s": int(limit.total_seconds())}
            for name, row in _state.items()}


async def publish_changes() -> None:
    # A provider can fail or recover without a new story. Share only its public status.
    current = view()
    signature = {name: (row["ok"], row["stale"]) for name, row in current.items()}
    if signature != _last_signals:
        _last_signals.clear()
        _last_signals.update(signature)
        await ws_manager.broadcast("news_sources", current)


def updates() -> list[tuple[RuleSignal, datetime]]:
    now = datetime.now(SHANGHAI)
    events = []
    for name, row in view().items():
        if row["stale"]:
            since = _since(row)
            status = "gap"
            origin = "上次成功" if row["last_success"] else "首次尝试"
            title = f"{name} · 快讯采集间隔过长"
            body = (f"{origin}在 {since:%m-%d %H:%M:%S}，已连续 {int((now - since).total_seconds() // 60)} 分钟"
                    "未成功采集。可能是网络、来源或采集服务异常，期间消息可能不全。")
            until = now + timedelta(seconds=90)
        elif row["ok"] and row.get("recovered_at"):
            until = datetime.fromisoformat(row["recovered_at"]) + timedelta(minutes=5)
            if now >= until:
                continue
            since = datetime.fromisoformat(row["gap_since"])
            recovered = datetime.fromisoformat(row["recovered_at"])
            status = "restored"
            title = f"{name} · 快讯采集已恢复"
            body = (f"采集从 {since:%m-%d %H:%M:%S} 至 {recovered:%m-%d %H:%M:%S} 间隔"
                    f" {int((recovered - since).total_seconds())} 秒。请核对期间的原文和发布时间。")
        else:
            continue
        signal = RuleSignal(
            level="FEED", stock_code=None, stock_name=None, title=title, body=body,
            source_footer="消息中心 · 采集状态", target_url="/news", signal_type="FEED",
            event_key=f"feed:{NAMES[name]}:{int(since.timestamp())}:{status}", important=False,
        )
        events.append((signal, until.astimezone(timezone.utc).replace(tzinfo=None)))
    return events


def current(event_key: str | None) -> bool:
    return any(event.event_key == event_key for event, _ in updates())
