"""Build reports outside HTTP handlers. A failed provider never replaces the last verified run."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import logging
from time import monotonic

from app.db.datasets import read_dataset, save_datasets
from app.engine import paired
from app.services.research_cache import historical_report
from app.engine.forward import advance_tracker, check_plans, opportunity
from app.services import opening_check, paired_tracking
from app.services.fuyao import FuyaoMarketData, SHANGHAI
from app.services.research_data import DATA_FORMAT, fetch_research_data
from app.services.product_shadow import shadow
from app.services.ws_manager import ws_manager

logger = logging.getLogger(__name__)
DATA_KEY = "research.raw.v2"
TRACK_KEY = "research.forward.v2"
PLAN_KEY = "research.targets.v2"
LEGACY_TRACK_KEY = "research.forward.v1"


def encode(data: object) -> bytes:
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _screen(report: dict) -> dict:
    """Share each period's date axis. Deltas retain the original seven-decimal NAV exactly."""
    periods = {}
    for key, period in report["periods"].items():
        days = [day for day, _ in period["runs"]["benchmark"]["curve"]]
        runs = {}
        for rule, run in period["runs"].items():
            if [day for day, _ in run["curve"]] != days:
                raise ValueError("净值交易日与基准不一致")
            values, prior = [], 0
            for _, nav in run["curve"]:
                value = round(nav * 10_000_000)
                if value / 10_000_000 != nav:
                    raise ValueError("净值精度发生变化")
                values.append(value - prior)
                prior = value
            runs[rule] = {k: v for k, v in run.items() if k not in {"curve", "executions"}}
            runs[rule].update(nav_delta_e7=values, recent_executions=run["executions"][-3:])
        periods[key] = {**period, "days": days, "runs": runs}
    result = {**report, "periods": periods}
    if forward := report.get("forward"):
        result["forward"] = {**forward, "runs": {
            key: {k: v for k, v in run.items() if k not in {"curve", "executions"}}
            for key, run in forward["runs"].items()
        }}
    return result


def _payloads(report: dict | None) -> dict[str, tuple[bytes, bytes]]:
    data = {"full": encode(report), "screen": encode(_screen(report) if report else None)}
    return {k: (content, sha256(content).digest()) for k, content in data.items()}


class Research:
    def __init__(self):
        self.report: dict | None = None
        self.error: str | None = None
        self.projection: dict[str, str | int] | None = None
        self._encoded = _payloads(None)
        self._next_attempt: datetime | None = None
        self._next_open_check: datetime | None = None
        self._next_pair: datetime | None = None
        self._lock = asyncio.Lock()
        self.changed = asyncio.Event()
        self._format = None

    def etag(self, expected: str | None, view: str = "full") -> str:
        # Separate validators for the two representations, including freshness metadata.
        value = sha256(self._encoded[view][1] + encode([view, self.error, expected])).hexdigest()
        return f'W/"{value}"'

    def response(self, expected: str | None, view: str = "full") -> bytes:
        # No serialization of the full daily histories in the HTTP handler.
        return (b'{"report":' + self._encoded[view][0] + b',"error":' + encode(self.error)
                + b',"expected_date":' + encode(expected) + b'}')

    async def _publish(self, raw: dict, *, save: bool) -> None:
        started = monotonic()
        report, source = await historical_report(raw)
        if raw.get("sina_days"):
            report["sina_days"] = raw["sina_days"]
        previous = await read_dataset(TRACK_KEY)
        legacy = await read_dataset(LEGACY_TRACK_KEY)
        state, warning = previous, None
        # A data precision revision before the first open allows a fresh registration. Never
        # discard or silently restart a previously observed series when a deployment changes.
        if legacy:
            report["prior_registration"] = {k: legacy[k] for k in
                ("registered_at", "definition", "base_hash", "through", "sessions")}
        if legacy and legacy["sessions"] and previous is None:
            warning = "原登记已有观察记录，暂停新版登记，需核对历史版本"
        elif raw.get("format") == DATA_FORMAT:
            try:
                state = await asyncio.to_thread(advance_tracker, raw, previous, datetime.now(SHANGHAI))
            except ValueError as exc:
                warning = str(exc)
        plans = (await read_dataset(PLAN_KEY) or {}).get("items", [])
        if state and plans and not warning:
            try:
                report["plans"] = await asyncio.to_thread(check_plans, raw, state, plans)
                records = (await read_dataset(opening_check.OPEN_KEY) or {}).get("items", [])
                if records:
                    opening_check.validate(raw, plans, records)
                    report["openings"] = records
            except (KeyError, TypeError, ValueError) as exc:
                state = previous
                warning = str(exc) if isinstance(exc, ValueError) else "开盘前登记格式异常"
        if save and warning:
            # Never replace the original prices behind a frozen series on a provider revision.
            raise ValueError(warning)
        report.update(forward=state, forward_warning=warning)
        pair = await read_dataset(paired.KEY)
        if pair:
            try:
                await asyncio.to_thread(paired.verify, raw, plans, pair)
                report["paired"] = pair
            except (KeyError, TypeError, ValueError, IndexError):
                report["paired_warning"] = "跨市场登记或账本未通过核验，保留原始记录，暂停追加"
        encoded = await asyncio.to_thread(_payloads, report)
        if shadow.enabled:
            shadow.observe(shadow.annual, raw, report, datetime.now(SHANGHAI))
        updates = {DATA_KEY: raw} if save else {}
        if state is not previous:
            updates[TRACK_KEY] = state
        if updates:
            await save_datasets(updates)
        self.report, self._encoded, self.error, self._format = report, encoded, None, raw.get("format")
        self.projection = {"source": source, "elapsed_ms": round(1000 * (monotonic() - started))}
        self.changed.set()

    async def freeze_targets(self) -> None:
        report = self.report
        if (not report or self.error or report.get("forward_warning") or not report.get("forward")
                or self._lock.locked()):
            return
        state = report["forward"]
        existing = report.get("plans", [])
        if existing and existing[-1]["signal"] >= state["through"]:
            return
        calendar = await read_dataset("market.calendar.v1")
        now = datetime.now(SHANGHAI)
        opening = opportunity(state, calendar, now)
        if not opening:
            return
        async with self._lock:
            if report is not self.report:
                return
            raw = await read_dataset(DATA_KEY)
            if not raw or raw["hash"] != state["data_hash"]:
                return
            try:
                decisions = await asyncio.to_thread(check_plans, raw, state, existing, append=opening, now=now)
                enlarged = {**report, "plans": decisions}
                encoded = await asyncio.to_thread(_payloads, enlarged)
                if opportunity(state, calendar, datetime.now(SHANGHAI)) != opening:
                    return
                await save_datasets({PLAN_KEY: {"items": decisions}})
                self.report, self._encoded = enlarged, encoded
                self.changed.set()
                await ws_manager.broadcast("research_changed", {"version": decisions[-1]["hash"]})
            except (KeyError, TypeError, ValueError):
                self.error = "盘前模拟目标未通过校验，暂停登记"

    async def observe_open(self, api: FuyaoMarketData) -> None:
        report, now = self.report, datetime.now(SHANGHAI)
        if (not report or self.error or report.get("forward_warning") or self._lock.locked()
                or not report.get("plans") or not opening_check.in_session(now)
                or now.hour == 9 and now.minute < 31
                or (self._next_open_check and now < self._next_open_check)):
            return
        plan, records = report["plans"][-1], report.get("openings", [])
        if (plan["session"] != now.date().isoformat()
                or (records and records[-1]["session"] >= plan["session"])):
            return
        async with self._lock:
            self._next_open_check = now + timedelta(minutes=2)
            result = await opening_check.collect(plan, api)
            if not result or report is not self.report:
                return
            updated = records + [result]
            # Today's price may be recorded before the close, never substituted for it.
            raw = await read_dataset(DATA_KEY)
            if not raw or raw["hash"] != report["hash"]:
                return
            opening_check.validate(raw, report["plans"], updated)
            enlarged = {**report, "openings": updated}
            encoded = await asyncio.to_thread(_payloads, enlarged)
            await save_datasets({opening_check.OPEN_KEY: {"items": updated}})
            self.report, self._encoded = enlarged, encoded
            self.changed.set()
            await ws_manager.broadcast("research_changed", {"version": result["hash"]})

    async def refresh_pair(self, api: FuyaoMarketData) -> None:
        report, now = self.report, datetime.now(SHANGHAI)
        if (not report or self.error or self._lock.locked() or not api.enabled
                or (self._next_pair and now < self._next_pair) or not paired_tracking.due(report, now)):
            return
        # Fetch outside the publication lock so a slow quote cannot hold up the six-fund open check.
        self._next_pair = now + timedelta(seconds=45)
        if not report.get("paired") and await read_dataset(paired.KEY) is not None:
            return  # Never replace an unreadable or earlier registration.
        raw = await read_dataset(DATA_KEY)
        if not raw or raw["hash"] != report["hash"]:
            return
        try:
            calendar = await read_dataset("market.calendar.v1")
            current = await paired_tracking.update(raw, report, calendar, api)
            if not current:
                return
            warning = None
        except Exception as exc:
            logger.warning("Paired observation held: %s", type(exc).__name__)
            warning = "跨市场双源行情或账本暂未通过核对，保留上次记录"
            current = report.get("paired")
            if report.get("paired_warning") == warning:
                return
        async with self._lock:
            latest = self.report
            # The six-fund record may have arrived while these independent quotes were in flight.
            # Merge only if the raw series, plan and paired registration still match this attempt.
            if (not latest or latest["hash"] != report["hash"] or latest.get("plans") is not report.get("plans")
                    or latest.get("paired") is not report.get("paired") or latest.get("forward_warning") or self.error):
                return
            updated = {**latest, "paired": current, "paired_warning": warning}
            encoded = await asyncio.to_thread(_payloads, updated)
            if current and not warning:
                await save_datasets({paired.KEY: current}, insert_only=not report.get("paired"))
            self.report, self._encoded = updated, encoded
            self.changed.set()
            await ws_manager.broadcast("research_changed", {"version": current["hash"] if current else "pending"})

    async def restore(self) -> None:
        # Serialise restoration with upstream refreshes. A slow startup must never
        # publish an older report over a newer open observation or registration.
        async with self._lock:
            if self.report is not None:
                return
            try:
                data = await read_dataset(DATA_KEY)
                if not data:
                    return
                await self._publish(data, save=False)
            except Exception as exc:
                self.error = "历史归档暂未通过核验，等待重新获取"
                logger.warning("Research restore failed: %s", type(exc).__name__)
        await ws_manager.broadcast("research_changed", {"version": self.report["hash"] if self.report else "pending"})

    async def update(self, archive: dict) -> None:
        day = archive.get("board", {}).get("date")
        now = datetime.now(SHANGHAI)
        if not day or self._lock.locked() or (self._next_attempt and now < self._next_attempt):
            return
        if self.report and (self.report["as_of"] > day or
                            (self.report["as_of"] == day and self._format == DATA_FORMAT)):
            return
        async with self._lock:
            self._next_attempt = now + timedelta(minutes=30)
            try:
                prior = await read_dataset(DATA_KEY) if self.report else None
                if prior and prior.get("hash") != self.report["hash"]:
                    raise ValueError("原始行情与在用研究的版本不一致，暂停更新")
                raw = await fetch_research_data(date.fromisoformat(day), archive["quotes"], prior)
                await self._publish(raw, save=True)
                await ws_manager.broadcast("research_changed", {"version": raw["hash"]})
            except Exception as exc:
                logger.warning("Research refresh failed: %s", type(exc).__name__)
                self.error = str(exc) if isinstance(exc, ValueError) else "原始日线或公司行动暂不可用"


research = Research()
