"""Entry-month sensitivity using the registered engine, with independent cash for each start."""

from __future__ import annotations

from bisect import bisect_left
from copy import copy

from app.engine.annual import Panel, START, STRATEGIES, replay

HORIZONS = (12, 24, 36)


def entry_windows(panel: Panel, completed: dict | None = None) -> dict:
    """Compare equal holding periods. Require a subsequent trading month to confirm each endpoint.

    A 12-month holding period is an interval of calendar months, not a fixed number of trading
    days. Report cumulative returns and mark to market. Do not annualize short or partial years.
    """
    days = panel.days
    first = bisect_left(days, START)
    starts = [i for i in range(first, len(days)) if days[i - 1][:7] != days[i][:7]]
    # A validated prefix may contain only completed windows. New sessions can only append
    # rows to each horizon. A start skipped for a missing prior quote is identified again.
    old = completed["windows"] if completed else {}
    results = {str(h): list(old.get(str(h), ())) for h in HORIZONS}
    omitted = []
    for k, begin in enumerate(starts):
        stops = {h: starts[k + h] for h in HORIZONS if k + h < len(starts)}
        if not stops:
            break
        if any(days[begin - 1] not in a["bars"] for a in panel.assets.values()):
            omitted.append(days[begin])
            continue
        stops = {h: end for h, end in stops.items()
                 if not old.get(str(h)) or days[begin] > old[str(h)][-1]["start"]}
        if not stops:
            continue
        # Stop the shared path after the last required month. Month-end sampling never reads
        # past the relevant session. Each rule still starts flat and pays its own entry costs.
        run_panel = copy(panel)
        run_panel.days = days[:max(stops.values())]
        rows = {h: {"start": days[begin], "end": days[stop - 1], "days": stop - begin, "runs": {}}
                for h, stop in stops.items()}
        for rule in STRATEGIES:
            curve = replay(run_panel, rule, "full", first_session=days[begin])["curve"]
            peak, drawdown, next_index = 1.0, 0.0, 1
            for h, stop in stops.items():
                while next_index <= stop - begin:
                    value = curve[next_index][1]
                    peak = max(peak, value)
                    drawdown = min(drawdown, value / peak - 1)
                    next_index += 1
                rows[h]["runs"][rule] = {"return_pct": round((curve[stop - begin][1] - 1) * 100, 4),
                                         "drawdown_pct": round(drawdown * 100, 4)}
        for h, row in rows.items():
            results[str(h)].append(row)
    return {"windows": results, "omitted": omitted}
