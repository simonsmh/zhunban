"""Read-only market inputs, a sealed pre-open decision chain and three independent paper books."""
from __future__ import annotations

import ast
from collections import deque
from dataclasses import asdict
from datetime import date, datetime, time
from decimal import Decimal
from hashlib import sha256
import inspect
from itertools import groupby, pairwise
from math import fsum
import sys

from app.engine import lab, paired, risk_model
from app.engine.annual import CAPITAL, LOT, Costs, _metrics
from app.engine.fixed import ALTERNATIVE, ETF, SPLIT_DAY
from app.engine.forward import check_plans
from app.services.fuyao import SHANGHAI
from app.services.research_data import data_digest

KEY = "research.ai_shadow.v1"
PROTOCOL = "3ec63fa7b0e65bb8080ae4059a5e9d9af5e5fd598570a7cc10d3e0f449d1e3f2"
HISTORY_HASH = "192daf14a26c0cf8c2bb38f923d4757a55789caa2cd4a0ada4a47bfd98f7da51"
ARMS = ("fixed", "ai", "naive")
COSTS = Costs()


def _require(ok: bool, problem: str) -> None:
    if not ok:
        raise ValueError(problem)


def _seal(data: dict) -> dict:
    return {**data, "hash": lab.digest(data)}


def _definition() -> str:
    # Pin the model, sizing, settlement, scoring and output conventions. Ignore comments/formatting.
    sources = (sys.modules[__name__], risk_model.price_returns, risk_model._volatility_pct,
               risk_model._ridge, risk_model._round, risk_model._summary, lab._extend, _metrics)
    return sha256("".join(ast.dump(ast.parse(inspect.getsource(f))) for f in sources).encode()).hexdigest()


def _clock(day: str, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(date.fromisoformat(day), time(hour, minute), SHANGHAI)


def _forecasts(returns: dict[str, float], until_month: str) -> tuple[dict, dict]:
    """Advance on confirmed month boundaries, without inventing an opening bar or a return."""
    history, forecasts, realized = [], {}, {}
    train = deque(maxlen=risk_model.WINDOW)
    features = None
    for month, rows in groupby(returns.items(), key=lambda row: row[0][:7]):
        if month >= until_month:
            break
        days, changes = zip(*rows, strict=True)
        _require(len(days) >= 2, "完整月份缺少日收益")
        previous = risk_model._volatility_pct(changes)
        realized[month] = risk_model._round(previous)
        if features is not None:
            train.append(risk_model._Month(days[0], days[-1], features, previous))
        history.extend(changes)
        if len(history) < 126:
            continue
        features = (risk_model._volatility_pct(history[-5:]), previous,
                    risk_model._volatility_pct(history[-63:]), risk_model._volatility_pct(history[-126:]))
        if len(train) < risk_model.MIN_TRAIN:
            continue
        fit = risk_model._ridge(train, features)
        year, number = map(int, month.split("-"))
        following = f"{year + (number == 12)}-{number % 12 + 1:02}"
        forecasts[following] = {
            "train_count": len(train), "train_start": train[0].start, "train_end": train[-1].end,
            "forecast_pct": risk_model._round(max(0.0, fit.intercept + fsum(fit.contributions))),
            "naive_pct": risk_model._round(previous), "intercept_pct": risk_model._round(fit.intercept),
            "contributions_pp": [risk_model._round(x) for x in fit.contributions],
        }
    return forecasts, realized


def _scales(forecast: dict) -> dict[str, Decimal]:
    def size(value: float) -> Decimal:
        budget = Decimal(str(risk_model.TARGET_PCT))
        return budget / Decimal(str(value)) if value > budget else Decimal(1)

    return {"fixed": Decimal(1), "ai": size(forecast["forecast_pct"]), "naive": size(forecast["naive_pct"])}


class _Book:
    """One account. Only the prior close can change an order target or its cash budget."""

    def __init__(self, signal: str):
        self.units = dict.fromkeys(lab.SYMBOLS, 0)
        self.cash = self.equity = Decimal(str(CAPITAL))
        self.pending: dict[str, Decimal] = {}
        self.charges = self.slippage = self.income = Decimal(0)
        self.daily = [[signal, 1.0, CAPITAL, 0.0, *self.units.values()]]
        self.values = [(signal, CAPITAL)]
        self.executions, self.blocked = [], []

    def targets(self, closes: dict, scale: Decimal) -> dict:
        return {s: int(self.equity * Decimal(str(w)) * scale / (Decimal(str(closes[s])) * LOT)) * LOT
                for s, w in ALTERNATIVE.items()}

    def _trade(self, day: str, targets: dict, budget: Decimal, bars: dict, cross_open: bool) -> None:
        rate = Decimal(str(COSTS.commission_bp)) / 10000
        slip = Decimal(str(COSTS.slippage_bp)) / 10000
        minimum = Decimal(str(COSTS.minimum))
        trades, shortfalls = [], []
        left = budget
        for side in (-1, 1):
            for symbol in lab.SYMBOLS:
                n = (targets[symbol] - self.units[symbol]) * side
                if n <= 0:
                    continue
                if symbol == ETF and not cross_open:
                    self.blocked.append({"date": day, "symbol": symbol, "units": side * n})
                    continue
                opening = Decimal(str(bars[symbol][day][0]))
                fill = opening * (1 + side * slip)
                if side > 0:
                    wanted = n
                    n = min(n, int(left / (fill * LOT)) * LOT)
                    while n and n * fill + max(minimum, n * fill * rate) > left:
                        n -= LOT
                    if n < wanted:
                        shortfalls.append({"symbol": symbol, "units": wanted - n})
                    if not n:
                        continue
                gross = n * fill
                fee = max(minimum, gross * rate)
                self.cash -= side * gross + fee
                if side > 0:
                    left -= gross + fee
                self.units[symbol] += side * n
                self.charges += fee
                self.slippage += n * abs(fill - opening)
                trades.append({"symbol": symbol, "units": side * n, "open": float(opening),
                               "fill": float(fill), "commission": float(fee)})
                _require(left >= 0 and self.cash >= 0 and self.units[symbol] >= 0 and n % LOT == 0,
                         "AI 对照出现当日融资、卖空或非整手成交")
        # Keep the decision even when a halt, the cash cap or existing holdings prevent every fill.
        self.executions.append({"date": day, "signal": self.daily[-1][0], "targets": targets,
                                "pre_cash": float(budget), "spent": float(budget - left),
                                "cash": float(self.cash), "shortfalls": shortfalls, "trades": trades})

    def settle(self, day: str, assets: dict, bars: dict, targets: dict | None, cross_open: bool) -> None:
        budget = self.cash
        if day == SPLIT_DAY:  # Only in the historical, pre-registration audit.
            self.units[ETF] *= 2
        for symbol, n in self.units.items():
            if symbol == ETF or not n:
                continue
            event = assets[symbol]["dividends"].get(day)
            if event:
                value, pay = event
                amount = (Decimal(str(value)) * n).quantize(Decimal("0.01"))
                self.pending[pay] = self.pending.get(pay, Decimal(0)) + amount
                self.income += amount
        for pay in list(self.pending):
            if pay <= day:
                self.cash += self.pending.pop(pay)
        if targets is not None:
            self._trade(day, targets, budget, bars, cross_open)
        receivable = sum(self.pending.values(), Decimal(0))
        self.equity = self.cash + receivable
        for symbol, n in self.units.items():
            if day == SPLIT_DAY and symbol == ETF:
                close = Decimal(str(bars[symbol][self.daily[-1][0]][1])) / 2
            else:
                close = Decimal(str(bars[symbol][day][1]))
            self.equity += close * n
        self.values.append((day, float(self.equity)))
        self.daily.append([day, float(self.equity / Decimal(str(CAPITAL))), float(self.cash),
                           float(receivable), *self.units.values()])

    def report(self) -> dict:
        stats = _metrics(self.values)
        return {
            "start": self.daily[1][0], "end": self.daily[-1][0], "sessions": len(self.daily) - 1,
            "cumulative_pct": stats["return_pct"], "annualized_pct": stats["annual_pct"],
            "max_drawdown_pct": stats["drawdown_pct"], "ending_value": stats["ending_value"],
            "volatility_pct": stats["volatility_pct"] if len(self.daily) >= 3 else None,
            "commission": round(float(self.charges), 2), "slippage": round(float(self.slippage), 2),
            "dividends": round(float(self.income), 2), "cash": round(float(self.cash), 2),
            "receivable": round(self.daily[-1][3], 2), "positions": dict(self.units),
            "trades": sum(len(row["trades"]) for row in self.executions),
            "executions": self.executions, "blocked": self.blocked, "daily": self.daily,
            "curve": [row[:2] for row in self.daily],
        }


class _Market:
    """Verify the existing sources; never create or amend a parent registration."""

    def __init__(self, raw: dict, prices: dict, report: dict, now: datetime):
        self.now, self.assets = now, raw["assets"]
        self.pair = report["paired"]
        self.through = self.pair["through"]
        _require(not report.get("forward_warning") and not report.get("paired_warning")
                 and report["forward"]["through"] == raw["end"]
                 and report.get("hash", raw["hash"]) == raw["hash"]
                 and data_digest(self.assets, risk_model.CUT) == lab.RAW_HASH
                 and self.pair["plan"]["signal"] == risk_model.CUT
                 and _clock(raw["end"], 15) <= datetime.fromisoformat(raw["fetched_at"]) <= now,
                 "AI 对照的前收、登记来源或收盘时间无法核验")
        plans = check_plans(raw, report["forward"], report["plans"])
        paired.verify(raw, plans, self.pair)
        self.targets = {item["session"]: item for item in plans}
        self.observed = {r["session"] for r in self.pair["openings"]}
        lab.validate_prices(prices)
        self.bars, through = lab._extend(raw, prices, self.pair)
        _require(through == self.through and self.pair["bars"][risk_model.CUT][:2]
                 == prices[ETF][risk_model.CUT][:2], "跨市场收盘与历史归档的接续点不一致")
        self.returns = risk_model.price_returns(self.assets, self.bars, through)["cross"]

    def evidence(self, through: str) -> str:
        # Pending intraday observations belong to a future settlement, not to a closed prefix.
        pair = self.pair
        return lab.digest({
            "plan": pair["plan"]["hash"], "through": through,
            "bars": {d: r for d, r in pair["bars"].items() if d <= through},
            "tencent_days": [d for d in pair.get("tencent_days", []) if d <= through],
            "openings": [r for r in pair["openings"] if r["session"] <= through],
            "misses": {d: at for d, at in pair["misses"].items() if d <= through},
        })


def _plan(market: _Market, first: dict) -> dict:
    target = market.targets[first["session"]]
    return _seal({
        "protocol": PROTOCOL, "definition": _definition(), "registered_at": first["recorded_at"],
        "first": target["session"], "signal": target["signal"], "base_hash": target["data_hash"],
        "pair_plan_hash": market.pair["plan"]["hash"], "prices_hash": lab.BAR_HASH,
        "capital": CAPITAL, "weights": dict(ALTERNATIVE), "order": list(lab.SYMBOLS), "lot": LOT,
        "funding": "prefunded", "costs": asdict(COSTS), "target_pct": risk_model.TARGET_PCT,
        "window": list(market.pair["plan"]["window"]),
        "model": {"protocol": risk_model.PROTOCOL, "history_hash": HISTORY_HASH, "features": list(risk_model.FEATURES),
                  "min_train": risk_model.MIN_TRAIN, "window": risk_model.WINDOW, "penalty": risk_model.PENALTY},
    })


def _decision(market: _Market, books: dict, stamp: dict, signal: str, forecast: dict, previous: str) -> dict:
    session = stamp["session"]
    target = market.targets[session]
    at = datetime.fromisoformat(stamp["recorded_at"])
    fetched = datetime.fromisoformat(stamp["fetched_at"])
    partial = signal[:7] == session[:7]
    _require(target["signal"] == signal < session and signal in market.pair["bars"]
             and _clock(signal, 15) <= fetched <= at < _clock(session, 9, 15)
             and datetime.fromisoformat(target["recorded_at"]) <= at <= market.now
             and datetime.fromisoformat(market.pair["plan"]["registered_at"]) <= at
             and (not partial or session == market.pair["plan"]["first"])
             and (forecast["train_end"] < signal if partial else forecast["train_end"] == signal),
             "AI 盘前登记超时、训练标签或原目标不符")
    scales = _scales(forecast)
    closes = {s: market.bars[s][signal][1] for s in lab.SYMBOLS}
    return _seal({
        "session": session, "signal": signal, "partial": partial, "recorded_at": stamp["recorded_at"],
        "fetched_at": stamp["fetched_at"], "target_hash": target["hash"], "data_hash": target["data_hash"],
        "evidence_hash": market.evidence(signal), "previous": previous, **forecast, "close": closes,
        "equity": {k: float(b.equity) for k, b in books.items()},
        "pre_cash": {k: float(b.cash) for k, b in books.items()},
        "scale": {k: float(v) for k, v in scales.items()},
        "targets": {k: b.targets(closes, scales[k]) for k, b in books.items()},
    })


def _evaluate(records: list[dict], realized: dict, through: str) -> dict:
    rows = []
    for record in records:
        month = record["session"][:7]
        if record["partial"] or month >= through[:7]:
            continue
        rows.append({"date": record["session"], "forecast_pct": record["forecast_pct"],
                     "naive_pct": record["naive_pct"], "realized_pct": realized[month],
                     "record_hash": record["hash"]})
    return {**risk_model._summary(rows), "records": rows}


def _build(market: _Market, stamps: list[dict], through: str) -> dict:
    """Recreate every field except the original registration and data collection timestamps."""
    plan = _plan(market, stamps[0])
    signal, first = plan["signal"], plan["first"]
    dates = sorted(d for d in market.pair["bars"] if signal <= d <= through)
    _require(dates and dates[0] == signal and dates[-1] == through and through <= market.through
             and (len(dates) == 1 or dates[1] == first), "AI 登记的日期或共同收盘序列有变化")
    by_day = {s["session"]: s for s in stamps}
    _require(list(by_day) == sorted(by_day) and len(by_day) == len(stamps), "AI 盘前记录重复或逆序")
    pending = [d for d in by_day if d > through]
    _require(len(pending) <= 1, "AI 对照有多笔未结算的登记")
    last_month = max(through[:7], stamps[-1]["session"][:7])
    forecasts, realized = _forecasts({d: r for d, r in market.returns.items() if d <= through}, last_month)
    # Check all pre-registration outputs, including the prediction for the incomplete first month.
    history = {"forecasts": {m: r for m, r in forecasts.items() if m <= risk_model.CUT[:7]},
               "realized": {m: r for m, r in realized.items() if m < risk_model.CUT[:7]}}
    _require(lab.digest(history) == HISTORY_HASH, "AI 对照与冻结的历史月度预测不一致")
    books = {name: _Book(signal) for name in ARMS}
    records, missed, skipped = [], [], []
    for prior, day in pairwise(dates + pending):
        record = None
        if day in by_day:
            record = _decision(market, books, by_day[day], prior, forecasts[day[:7]],
                               records[-1]["hash"] if records else plan["hash"])
            records.append(record)
        elif day == first or prior[:7] != day[:7]:
            missed.append(day)
        if day > through:
            break
        cross_open = day in market.observed
        if record and not cross_open:
            _require(day in market.pair["misses"], "缺少跨市场开盘核验结论")
            skipped.append(day)
        for name, book in books.items():
            book.settle(day, market.assets, market.bars, record["targets"][name] if record else None, cross_open)
    _require(len(records) == len(stamps), "AI 盘前目标与实际交易日期不一致")
    return _seal({
        "schema": "zhunban.ai_shadow.v1", "plan": plan, "through": through, "sessions": len(dates) - 1,
        "data_hash": data_digest(market.assets, through), "evidence_hash": market.evidence(through),
        "records": records, "missed": missed, "skipped": skipped, "evaluation": _evaluate(records, realized, through),
        "runs": {name: b.report() for name, b in books.items()} if len(dates) > 1 else {},
    })


def _advance(raw: dict, prices: dict, report: dict, previous: dict | None,
             now: datetime, append: str | None, *, verify_only: bool = False) -> dict | None:
    if previous is None and append is None:
        return None
    _require(now.tzinfo is not None and now <= datetime.now(SHANGHAI), "AI 登记时钟无效")
    market = _Market(raw, prices, report, now)
    stamps = []
    if previous is not None:
        stamps = previous["records"].copy()
        old = _build(market, stamps, previous["through"])
        _require(lab.digest(old) == lab.digest(previous), "AI 旧登记、资料、模拟成交或净值无法复现")
        if verify_only or (previous["through"] == market.through and not append):
            return previous
    if append is not None:
        target = report["plans"][-1]
        _require(append == target["session"] and target["signal"] == market.through == raw["end"]
                 and datetime.now(SHANGHAI) < _clock(append, 9, 15), "AI 尚未具备盘前资料或已过登记时间")
        if not stamps or stamps[-1]["session"] != append:
            stamps.append({"session": append, "recorded_at": now.astimezone(SHANGHAI).isoformat(),
                           "fetched_at": raw["fetched_at"]})
    result = _build(market, stamps, market.through)
    if previous is not None:
        _require(result["plan"] == previous["plan"]
                 and all(result[key][:len(previous[key])] == previous[key] for key in ("records", "missed", "skipped"))
                 and result["evaluation"]["records"][:len(previous["evaluation"]["records"])]
                 == previous["evaluation"]["records"], "AI 旧登记、目标或已完成月份的评价发生变动")
        for name, book in previous["runs"].items():
            latest = result["runs"][name]
            _require(all(latest[key][:len(book[key])] == book[key] for key in ("daily", "executions", "blocked")),
                     "AI 旧日账、模拟成交或跳过记录发生变动")
    if append is not None:
        _require(datetime.now(SHANGHAI) < _clock(append, 9, 15), "错过 AI 盘前登记时间")
    return result


def advance(raw: dict, prices: dict, report: dict, previous: dict | None,
            now: datetime, *, append: str | None = None) -> dict | None:
    """Only append on an upstream-verified calendar opportunity. Never infer one from later bars."""
    try:
        return _advance(raw, prices, report, previous, now, append)
    except (KeyError, TypeError, AttributeError, IndexError, ArithmeticError) as exc:
        raise ValueError("AI 对照输入、旧记录或收盘资料不完整") from exc


def verify(raw: dict, prices: dict, report: dict, state: dict) -> None:
    """Check the archived prefix in isolation even if newer, verified closes are available."""
    try:
        _require(isinstance(state, dict), "缺少 AI 对照归档")
        _advance(raw, prices, report, state, datetime.now(SHANGHAI), None, verify_only=True)
    except (KeyError, TypeError, AttributeError, IndexError, ArithmeticError) as exc:
        raise ValueError("AI 对照归档无法核验") from exc
