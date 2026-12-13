"""Track registered rules from the next eligible open. Never rewrite previously observed history."""
from __future__ import annotations

import ast
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import inspect
import json

from app.engine.annual import BENCHMARK, BONDS, CAPITAL, GOLD, LOT, STRATEGIES, SYMBOLS, Costs, Panel, _metrics, replay
from app.services.fuyao import SHANGHAI
from app.services.fund_events import SPLITS, SUSPENSIONS, split_units, verified_splits
from app.services.research_data import data_digest


def definition_hash() -> str:
    # Pin the actual decisions, book-keeping, universe and cost conventions. Ignore comments/formatting.
    definitions = [ast.dump(ast.parse(inspect.getsource(f))) for f in
                   (Panel, Costs, replay, _metrics, verified_splits, split_units)]
    facts = sorted((symbol, day, v["ratio"], v["rounding"]) for (symbol, day), v in SPLITS.items())
    config = [list(STRATEGIES), SYMBOLS, BENCHMARK, BONDS, GOLD, CAPITAL, LOT, definitions, facts, sorted(SUSPENSIONS)]
    return sha256(json.dumps(config, separators=(",", ":")).encode()).hexdigest()


def advance_tracker(raw: dict, previous: dict | None, observed: datetime) -> dict:
    """A registration begins flat. Only sessions that open after registration count."""
    day = raw["end"]
    if data_digest(raw["assets"]) != raw["hash"]:
        raise ValueError("原始数据摘要不一致")
    if previous is None:
        local = observed.astimezone(SHANGHAI)
        # Reserve a decision before the opening auction. No backdating after a delayed initial sync.
        allowed = max(date.fromisoformat(day) + timedelta(days=1),
                      local.date() + timedelta(days=int(local.time() >= time(9, 15))))
        return {
            "registered_at": local.isoformat(timespec="seconds"), "base_date": day,
            "not_before": allowed.isoformat(), "definition": definition_hash(), "base_hash": raw["hash"],
            "through": day, "data_hash": raw["hash"], "sessions": 0, "runs": {},
        }
    if previous["definition"] != definition_hash():
        raise ValueError("规则或费用配置有变，保留登记版本，暂停追加")
    if day < previous["through"] or data_digest(raw["assets"], previous["through"]) != previous["data_hash"]:
        raise ValueError("既有行情或分红折算记录有修订，保留上次结果，等待核对")
    if day == previous["through"]:
        return previous
    state = {**previous, "through": day, "data_hash": raw["hash"]}
    if day < previous["not_before"]:
        return state
    panel = Panel(raw)
    runs = {}
    for rule in STRATEGIES:
        run = replay(panel, rule, "full", first_session=previous["not_before"])
        old = previous["runs"].get(rule)
        if old and (run["curve"][:len(old["curve"])] != old["curve"] or
                    [event for event in run["executions"] if event["date"] <= previous["through"]] != old["executions"]):
            raise ValueError("新计算与已登记净值或成交不一致，保留原始记录")
        runs[rule] = run
    return {**state, "runs": runs, "sessions": runs["benchmark"]["sessions"]}


def opportunity(state: dict, calendar: dict | None, now: datetime) -> str | None:
    """The calendar must already show a future open. Never stamp a decision during its auction."""
    local = now.astimezone(SHANGHAI)
    if (not calendar or calendar.get("source") != "同花顺交易日历"
            or not calendar["checked_at"].startswith(local.date().isoformat())):
        return None
    signal = state["through"]
    sessions = calendar["days"]
    if signal not in sessions:
        return None
    next_open = next((d for d in sessions if d > signal), None)
    if not next_open or next_open < state["not_before"]:
        return None
    if state["sessions"] and next_open[:7] == signal[:7]:
        return None
    deadline = datetime.combine(date.fromisoformat(next_open), time(9, 15), SHANGHAI)
    return next_open if local < deadline else None


def _plan_hash(record: dict) -> str:
    return sha256(json.dumps(record, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def check_plans(raw: dict, track: dict, plans: list[dict], *, append: str | None = None,
                now: datetime | None = None) -> list[dict]:
    """Recheck dated allocations against the known prefix and any subsequent simulation trades."""
    if not plans and not append:
        return []
    panel = Panel(raw)
    if track["definition"] != definition_hash() or track["data_hash"] != raw["hash"]:
        raise ValueError("无法核对登记后的目标比例")
    offset = {day: i for i, day in enumerate(panel.days)}
    output: list[dict] = []
    work = list(plans)
    if append:
        if now is None:
            raise ValueError("缺少登记时间")
        work.append({"signal": track["through"], "session": append,
                     "recorded_at": now.astimezone(SHANGHAI).isoformat(timespec="seconds")})
    for position, decision in enumerate(work):
        signal, session = decision["signal"], decision["session"]
        at = datetime.fromisoformat(decision["recorded_at"])
        deadline = datetime.combine(date.fromisoformat(session), time(9, 15), SHANGHAI)
        if (signal not in offset or signal < track["base_date"] or session < track["not_before"]
                or session <= signal or (output and session <= output[-1]["session"]) or at.tzinfo is None
                or not datetime.fromisoformat(track["registered_at"]) <= at < deadline
                or at < datetime.combine(date.fromisoformat(signal), time(15), SHANGHAI)
                or at > datetime.now(SHANGHAI)
                or (signal >= track["not_before"] and signal[:7] == session[:7])):
            raise ValueError("盘前目标日期和登记范围不同")
        i = offset[signal]
        if signal < panel.days[-1] and panel.days[i + 1] != session:
            raise ValueError("后续实际交易日与登记时日历不同")
        weights = {s: panel.weights(s, i, 126) for s in STRATEGIES}
        record = {
            "signal": signal, "session": session, "recorded_at": at.isoformat(timespec="seconds"),
            "definition": track["definition"], "data_hash": data_digest(raw["assets"], signal),
            "previous": output[-1]["hash"] if output else track["base_hash"], "weights": weights,
        }
        record["hash"] = _plan_hash(record)
        if position < len(plans) and decision != record:
            raise ValueError("盘前目标摘要或分配比例不符")
        for name, run in track["runs"].items():
            trade = next((r for r in run["executions"] if r["date"] == session), None)
            if trade and (trade["targets"] != weights[name] or trade["signal"] != signal):
                raise ValueError("模拟调仓与盘前目标不符")
        output.append(record)
    return output
