"""Cash-constrained monthly ETF books shared by historical and prospective comparisons."""
from __future__ import annotations

from bisect import bisect_left
import math

from app.engine.annual import BENCHMARK, BONDS, CAPITAL, GOLD, LOT, PERIODS, Costs, _metrics

ETF = "513500.SH"
SPLIT_DAY = "2022-03-29"
HALT = "2026-12-01"  # Resumed at 10:30. First actual trade was not a 09:30 fill.
BASE = {BENCHMARK: 0.4, GOLD: 0.3, BONDS: 0.3}
ALTERNATIVE = {BENCHMARK: 0.2, ETF: 0.2, GOLD: 0.3, BONDS: 0.3}


def simulate(days: list[str], assets: dict, period: str, costs: Costs, weights: dict,
             *, first: str | None = None,
             auction_halts: frozenset[tuple[str, str]] = frozenset({(ETF, HALT), (ETF, SPLIT_DAY)})) -> dict:
    """Fixed-weight book. A trade occurring only after an auction halt is not a fill at the open."""
    start, stop = PERIODS[period]
    begin, end = bisect_left(days, first or start), bisect_left(days, stop) if stop else len(days)
    closes = {s: assets[s]["bars"][days[begin - 1]][1] for s in weights}
    holdings = dict.fromkeys(weights, 0)
    cash, charges, slip, income, turnover = CAPITAL, 0.0, 0.0, 0.0, 0.0
    pending, executions, blocked = [], [], []
    curve = [(days[begin - 1], CAPITAL)]
    for i in range(begin, end):
        prior, day = days[i - 1], days[i]
        if ETF in holdings and day == SPLIT_DAY:
            # 2022-03-28 record date, registration on the suspended day, resumes 03-30.
            holdings[ETF] *= 2
            closes[ETF] /= 2
        for symbol, n in holdings.items():
            if day in assets[symbol]["dividends"] and n:
                value, pay = assets[symbol]["dividends"][day]
                dividend = round(n * value, 2)
                income += dividend
                pending.append((pay, dividend))
        cash += sum(v for pay, v in pending if pay <= day)
        pending = [(pay, v) for pay, v in pending if pay > day]
        if i == begin or prior[:7] != day[:7]:
            trades = []
            for sign in (-1, 1):
                for s, weight in weights.items():
                    target = math.floor(curve[-1][1] * weight / closes[s] / LOT) * LOT
                    n = (target - holdings[s]) * sign
                    if n <= 0:
                        continue
                    if (s, day) in auction_halts:
                        blocked.append({"date": day, "units": n * sign})
                        continue
                    opening = assets[s]["bars"][day][0]
                    fill = opening * (1 + sign * costs.slippage_bp / 10000)
                    if sign > 0:
                        n = min(n, math.floor(cash / fill / LOT) * LOT)
                        while n and n * fill + max(costs.minimum, n * fill * costs.commission_bp / 10000) > cash:
                            n -= LOT
                    if not n:
                        continue
                    amount = n * fill
                    fee = max(costs.minimum, amount * costs.commission_bp / 10000)
                    cash += -sign * amount - fee
                    holdings[s] += sign * n
                    charges += fee
                    slip += n * abs(fill - opening)
                    turnover += amount
                    trades.append({"symbol": s, "units": sign * n, "open": opening, "fill": round(fill, 6),
                                   "commission": round(fee, 2)})
            if trades:
                executions.append({"signal": prior, "date": day, "targets": weights, "trades": trades,
                                   "cash": round(cash, 2)})
        for s in weights:
            if day in assets[s]["bars"]:
                closes[s] = assets[s]["bars"][day][1]
        receivable = sum(v for _, v in pending)
        equity = cash + receivable + sum(n * closes[s] for s, n in holdings.items())
        curve.append((day, equity))
    return {
        **_metrics(curve), "start": days[begin], "end": days[end - 1], "sessions": end - begin,
        "commission": round(charges, 2), "slippage": round(slip, 2), "dividends": round(income, 2),
        "traded_amount": round(turnover, 2), "trades": sum(len(e["trades"]) for e in executions),
        "curve": [[d, round(v / CAPITAL, 7)] for d, v in curve], "executions": executions,
        "positions": {s: n for s, n in holdings.items() if n}, "cash": round(cash, 2),
        "receivable": round(receivable, 2), "blocked": blocked,
    }
