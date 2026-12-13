"""Separately pin the paired experiment. Missing early quotes can never become later fills."""
from __future__ import annotations

import ast
from dataclasses import asdict
from datetime import date, datetime, time
from hashlib import sha256
import inspect
import json
import math

from app.engine.annual import CAPITAL, Costs, Panel, replay
from app.engine.fixed import ALTERNATIVE, BASE, ETF, simulate
from app.engine.forward import definition_hash
from app.services import opening_check
from app.services.fuyao import SHANGHAI
from app.services.research_data import data_digest

KEY = "research.paired.v1"
PROTOCOL = "04978c433fc0613aa819ae3c0359092f3903b4671b21a0ec862e1024bd031acc"
BEGIN, END = time(9, 31), time(9, 45)


def _check(ok: bool, problem: str) -> None:
    if not ok:
        raise ValueError(problem)


def _seal(obj: dict) -> dict:
    encoded = json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    return {**obj, "hash": sha256(encoded).hexdigest()}


def contract(target: dict, recorded_at: str, previous_close: float) -> dict:
    recorded = datetime.fromisoformat(recorded_at)
    session = date.fromisoformat(target["session"])
    _check(recorded.tzinfo is not None and datetime.fromisoformat(target["recorded_at"]) <= recorded
           < datetime.combine(session, time(9, 15), SHANGHAI) and recorded <= datetime.now(SHANGHAI),
           "跨市场登记必须早于集合竞价")
    _check(target["definition"] == definition_hash() and target["weights"]["balanced"] == BASE,
           "原均衡规则或目标版本不同")
    rules = [ast.dump(ast.parse(inspect.getsource(f))) for f in (simulate, _runs)]
    return _seal({
        "protocol": PROTOCOL, "definition": sha256(json.dumps(rules).encode()).hexdigest(),
        "registered_at": recorded_at, "signal": target["signal"], "first": session.isoformat(),
        "target_hash": target["hash"], "base_hash": target["data_hash"], "fund": ETF, "close": previous_close,
        "capital": CAPITAL, "costs": asdict(Costs()), "base": BASE, "cross": ALTERNATIVE,
        "order": list(ALTERNATIVE), "window": [BEGIN.strftime("%H:%M"), END.strftime("%H:%M")],
    })


def _runs(panel: Panel, first: str, dates: list[str], quotes: dict, missing: list[str]) -> dict:
    if len(dates) == 1:
        return {}
    panel.days = [d for d in panel.days if d <= dates[-1]]
    original = replay(panel, "balanced", "full", first_session=first)
    assets = {s: panel.assets[s] for s in BASE}
    for sym, data in assets.items():
        _check(set(dates) <= data["bars"].keys() and not set(dates).intersection(data["splits"]),
               f"{sym} 对照日线不全或存在未处理折算")
    base = simulate(dates, assets, "full", Costs(), BASE, first=first)
    _check(all(original[k] == value for k, value in base.items() if k != "blocked"), "同起点原均衡账本有差异")
    assets[ETF] = {"bars": {day: row[:2] for day, row in quotes.items()}, "splits": {}, "dividends": {}}
    cross = simulate(dates, assets, "full", Costs(), ALTERNATIVE, first=first,
                     auction_halts=frozenset((ETF, day) for day in missing))
    _check(not any(trade["symbol"] == ETF for event in cross["executions"] if event["date"] in missing
                   for trade in event["trades"]), "未经核验的开盘出现模拟交易")
    return {"base": base, "cross": cross}


def build(raw: dict, plans: list[dict], plan: dict, bars: dict, observations: list[dict],
          misses: dict[str, str], through: str, tencent_days: list[str] | None = None) -> dict:
    """All fields can be derived solely from the immutable decision and the dated source evidence."""
    targets = {p["session"]: p for p in plans}
    signal, first = plan["signal"], plan["first"]
    _check(first in targets and first > signal and plan == contract(targets[first], plan["registered_at"], bars[signal][1])
           and data_digest(raw["assets"], signal) == plan["base_hash"], "跨市场登记、前收或规则摘要不一致")
    panel = Panel(raw)
    dates = [d for d in panel.days if signal <= d <= through]
    _check(dates and dates[0] == signal and dates[-1] == through and set(dates) == set(bars)
           and (len(dates) == 1 or dates[1] == first), "观察日期有缺口或交易日顺序有变")
    if tencent_days is not None:
        _check(tencent_days == sorted(set(tencent_days)) and set(tencent_days) <= set(dates), "收盘核对来源日期不符")
    last = None
    for d in dates:
        record = bars[d]
        _check(len(record) == 6 and all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in record)
               and record[:2] == record[3:5] and abs(record[2] - record[5]) <= max(250, record[5] * 0.001),
               f"{ETF} {d} 来源价格或成交额未通过核对")
        _check(last is None or all(0.75 < v / last < 1.25 for v in record[:2]), "跨境 ETF 价格跳变待核查")
        last = record[1]
    rebalance = {d for prev, d in zip(dates, dates[1:]) if d == first or d[:7] != prev[:7]}
    observed = {r["session"] for r in observations}
    decisions = observed | set(misses)
    pending = {d for d in targets if through < d <= datetime.now(SHANGHAI).date().isoformat() and d >= first}
    _check(not observed.intersection(misses) and rebalance <= decisions <= rebalance | pending,
           "开盘证据与实际调仓日期不符")
    for prior, at in misses.items():
        checked = datetime.fromisoformat(at)
        _check(checked.tzinfo is not None and datetime.combine(date.fromisoformat(prior), END, SHANGHAI)
               <= checked <= datetime.now(SHANGHAI), "开盘核验截止时间不符")
    records = [{"session": d, "hash": plan["hash"]} for d in observed if d in targets]
    prices = {ETF: {"bars": bars}}
    opening_check.validate({"assets": prices, "end": through}, records, observations, symbols=(ETF,))
    for row in observations:
        stamp = datetime.fromisoformat(row["observed_at"]).astimezone(SHANGHAI)
        _check(BEGIN <= stamp.time() < END, "跨境 ETF 开盘观察超出时段")
    runs = _runs(panel, first, dates, bars, sorted(rebalance - observed))
    return _seal({
        "plan": plan, "through": through, "data_hash": data_digest(raw["assets"], through),
        **({"tencent_days": tencent_days} if tencent_days else {}),
        "bars": bars, "openings": observations, "misses": misses, "sessions": len(dates) - 1, "runs": runs,
    })


def verify(raw: dict, plans: list[dict], state: dict) -> None:
    reproduced = build(raw, plans, state["plan"], state["bars"], state["openings"], state["misses"],
                       state["through"], state.get("tencent_days"))
    _check(state == reproduced, "跨市场登记、价格、执行流水或净值无法复现")


def preserve(old: dict, new: dict) -> None:
    _check(old["plan"] == new["plan"] and old["through"] <= new["through"]
           and all(new["bars"].get(d) == r for d, r in old["bars"].items())
           and [d for d in new.get("tencent_days", []) if d <= old["through"]] == old.get("tencent_days", [])
           and new["openings"][:len(old["openings"])] == old["openings"]
           and all(new["misses"].get(d) == r for d, r in old["misses"].items()), "已有跨市场记录发生变动")
    for name, run in old["runs"].items():
        current = new["runs"][name]
        _check(current["curve"][:len(run["curve"])] == run["curve"] and all(
            [e for e in current[k] if e["date"] <= old["through"]] == run[k] for k in ("executions", "blocked")),
            "既有跨市场模拟成交或净值不匹配")
