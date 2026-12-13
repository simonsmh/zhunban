"""Explain archived portfolio P&L using the original fills, cash entitlements and closes.

This is read-only accounting. It neither chooses targets nor mutates a registered rule.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import groupby

from app.engine.annual import CAPITAL, SYMBOLS, Costs, Panel
from app.services.fund_events import split_units


@dataclass
class Balance:
    units: int = 0
    principal: float = 0
    dividends: float = 0
    costs: float = 0
    market: float = 0

    @property
    def pnl(self) -> float:
        return self.market - self.principal + self.dividends - self.costs


def _intervals(run: dict) -> dict[str, tuple[str, str, float]]:
    days = [d for d, _ in run["curve"]]
    blocks = {"total": (days[0], days[-1], run["return_pct"])}
    if run["drawdown_bottom"] > run["drawdown_peak"]:
        blocks["drawdown"] = (run["drawdown_peak"], run["drawdown_bottom"], run["drawdown_pct"])
    if run["high_day"] < run["end"]:
        blocks["underwater"] = (run["high_day"], run["end"], run["current_drawdown_pct"])
    start = days[0]
    for year, group in groupby(days[1:], key=lambda day: day[:4]):
        end = list(group)[-1]
        blocks[year] = (start, end, run["yearly"][year])
        start = end
    return blocks


def attribution(panel: Panel, run: dict, costs: Costs = Costs()) -> dict:
    """Difference of cumulative instrument ledgers at two closes, net of implementation costs."""
    dates = _intervals(run)
    cutoffs = {d for first, last, _ in dates.values() for d in (first, last)}
    fills = {order["date"]: order["trades"] for order in run["executions"]}
    balances = {s: Balance() for s in SYMBOLS}
    snapshots: dict[str, dict[str, Balance]] = {}
    previous = None
    for day, nav in run["curve"]:
        if previous:
            for s, book in balances.items():
                asset = panel.assets[s]
                if previous in asset["splits"]:
                    book.units = split_units(book.units, s, previous, asset["splits"][previous])
                # Ex-date is the point at which the receivable first enters the account.
                if day in asset["dividends"]:
                    book.dividends += round(book.units * asset["dividends"][day][0], 2)
            for trade in fills.get(day, ()):
                book = balances[trade["symbol"]]
                units = trade["units"]
                gross = trade["open"] * units
                slip = abs(gross) * costs.slippage_bp / 10_000
                # Use the unrounded execution amount. CSV values are rounded for display.
                fee = max(costs.minimum, abs(gross + slip) * costs.commission_bp / 10_000)
                book.principal += gross
                book.units += units
                book.costs += fee + slip
        for s, book in balances.items():
            bar = panel.assets[s]["bars"].get(day)
            if bar:
                book.market = book.units * bar[1]
        if day in cutoffs:
            marked = CAPITAL + sum(b.pnl for b in balances.values())
            if abs(marked - nav * CAPITAL) > .01001:
                raise ValueError(f"{day} 基金损益合计与登记净值不符")
            snapshots[day] = {s: replace(b) for s, b in balances.items()}
        previous = day
    result = {}
    for key, (start, end, expected) in dates.items():
        opening, closing = snapshots[start], snapshots[end]
        initial = CAPITAL + sum(b.pnl for b in opening.values())
        final = CAPITAL + sum(b.pnl for b in closing.values())
        if abs(100 * (final / initial - 1) - expected) > .000051:
            raise ValueError(f"{start} 至 {end} 基金贡献未通过核对")
        rows = []
        for s in SYMBOLS:
            a, b = opening[s], closing[s]
            fees = b.costs - a.costs
            if not (a.units or b.units or fees):
                continue
            net = b.pnl - a.pnl
            dividends = b.dividends - a.dividends
            rows.append({
                "symbol": s, "price_pnl": round(net - dividends + fees, 2), "dividends": round(dividends, 2),
                "cost": round(fees, 2), "net": round(net, 2), "points": round(100 * net / initial, 4),
                "weight_pct": round(100 * b.market / final, 4),
            })
        result[key] = {
            "start_close": start, "end": end, "initial": round(initial, 2),
            "net": round(final - initial, 2), "return_pct": expected,
            "cash_pct": round(100 * (1 - sum(b.market for b in closing.values()) / final), 4),
            "rows": sorted(rows, key=lambda r: -abs(r["points"])),
        }
    return result
