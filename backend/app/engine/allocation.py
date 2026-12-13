"""A separate, exploratory walk-forward study. No changes to registered model decisions."""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass

from app.engine.annual import BENCHMARK, BONDS, GOLD, Costs, Panel, replay

FIRST_YEAR = 2018
TRAIN_YEARS = 3
MAX_LOSS = 20


@dataclass(frozen=True)
class Mix:
    stocks: int
    gold: int

    @property
    def name(self) -> str:
        return f"{self.stocks}/{self.gold}/{100 - self.stocks - self.gold}"

    def targets(self) -> dict[str, float]:
        return {BENCHMARK: self.stocks / 100, GOLD: self.gold / 100, BONDS: (100 - self.stocks - self.gold) / 100}


GRID = tuple(Mix(s, g) for s in (30, 40, 50) for g in (20, 30, 40))
BASE = Mix(40, 30)
ROLL = "逐年重选"


class AllocationPanel(Panel):
    """Use exactly the registered cash and execution logic with different target weights."""

    def __init__(self, panel: Panel, mix: Mix | dict[int, Mix], until: str | None = None):
        self.days = panel.days[:bisect_left(panel.days, until)] if until else panel.days
        self.assets, self.total_return, self.missing = panel.assets, panel.total_return, panel.missing
        self.mix = mix

    def weights(self, rule: str, i: int, lookback: int) -> dict[str, float]:
        # All paths begin in January. The final December close supplies the next January trade.
        prior = self.days[i]
        year = int(prior[:4]) + int(prior[5:7] == "12")
        return (self.mix[year] if isinstance(self.mix, dict) else self.mix).targets()


def _evaluate(panel: Panel, mix: Mix | dict[int, Mix], first: int, stop: int | None = None,
              costs: Costs = Costs()) -> dict:
    bounded = AllocationPanel(panel, mix, f"{stop}-01-01" if stop else None)
    run = replay(bounded, "allocation", "full", first_session=f"{first}-01-01", costs=costs)
    run["label"] = ROLL if isinstance(mix, dict) else mix.name
    return run


def train(panel: Panel, year: int) -> tuple[Mix, dict]:
    candidates = {mix: _evaluate(panel, mix, year - TRAIN_YEARS, year) for mix in GRID}
    eligible = [mix for mix, run in candidates.items() if run["drawdown_pct"] >= -MAX_LOSS]

    def order(mix: Mix) -> tuple:
        run = candidates[mix]
        appeal = run["annual_pct"] if eligible else run["drawdown_pct"]
        distance = abs(mix.stocks - BASE.stocks) + abs(mix.gold - BASE.gold)
        return -appeal, distance, run["traded_amount"], mix.name

    chosen = min(eligible or GRID, key=order)
    winner = candidates[chosen]
    evidence = {
        "year": year, "start": winner["start"], "end": winner["end"], "chosen": chosen.name,
        "qualified": len(eligible), "candidates": {
            m.name: {"annual_pct": run["annual_pct"], "drawdown_pct": run["drawdown_pct"]}
            for m, run in candidates.items()
        },
    }
    return chosen, evidence


def study(panel: Panel, completed: list[dict] | None = None) -> dict | None:
    """Rolling calibration uses only the prior three complete years, never the year being evaluated."""
    last = int(panel.days[-1][:4])
    if last < FIRST_YEAR:
        return None
    # Completed training years use only closes before 1 January. Rebuild the invested
    # paths below in full to retain the cash balance and rounding at every transaction.
    candidates = {mix.name: mix for mix in GRID}
    decisions = list(completed or ())
    schedule = {row["year"]: candidates[row["chosen"]] for row in decisions}
    for year in range(FIRST_YEAR + len(decisions), last + 1):
        schedule[year], evidence = train(panel, year)
        decisions.append(evidence)
    periods = {}
    for first in (FIRST_YEAR, 2023):
        if first > last:
            continue
        summaries = {}
        for mix in (*GRID, schedule):
            run = _evaluate(panel, mix, first)
            stress = _evaluate(panel, mix, first, costs=Costs(5, 10))
            summaries[run["label"]] = {
                key: run[key] for key in ("annual_pct", "drawdown_pct", "return_pct", "yearly", "trades",
                                          "ending_value", "volatility_pct", "traded_amount")
            } | {"stress_annual_pct": stress["annual_pct"]}
        periods[str(first)] = {"start": run["start"], "end": run["end"], "runs": summaries}
    return {"max_loss": MAX_LOSS, "train_years": TRAIN_YEARS, "base": BASE.name, "rolling": ROLL,
            "choices": decisions, "periods": periods}
