"""Rolling paper observation. A public HTTP request can never trigger a decision or a trade."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, time

from app.config import get_settings
from app.db.datasets import compare_and_save, read_dataset, read_datasets
from app.engine import ai_shadow
from app.engine.forward import opportunity
from app.engine.lab import PRICE_KEY
from app.services.data_sources import PinnedEdition
from app.services.fuyao import SHANGHAI
from app.services.research import DATA_KEY, research

CALENDAR = "market.calendar.v1"


def _evidence(report: dict, observation: dict | None) -> dict | None:
    if not observation:
        return None
    day = observation["records"][-1]["session"]
    pair = report["paired"]
    domestic = next((r for r in report.get("openings", []) if r["session"] == day), None)
    overseas = next((r for r in pair["openings"] if r["session"] == day), None)
    return {"session": day, "domestic": domestic and domestic["observed_at"],
            "cross": overseas and overseas["observed_at"], "missed": day in pair["misses"]}


class Paper:
    def __init__(self):
        self.state: dict | None = None
        self.evidence: dict | None = None
        self.error: str | None = None
        self._version = None

    @property
    def checking(self) -> bool:
        # A loaded study and its independently checked observation can arrive
        # in different publications while a worker is restoring its archive.
        return self._version is None and self.error is None

    async def refresh(self, report: dict) -> None:
        pair = report.get("paired")
        plans = report.get("plans")
        if (not pair or not plans or not report.get("forward") or report.get("forward_warning")
                or report.get("paired_warning") or research.error):
            self.error = "上游研究尚未完成核验，登记后对照暂停更新"
            return
        latest = plans[-1]
        # Re-read the calendar until it confirms a still-future opening. No guessed business days.
        live = get_settings().enable_live_upstream
        now = datetime.now(SHANGHAI)
        pending = (live and latest["signal"] == pair["through"] == report["as_of"]
                   and now < datetime.combine(date.fromisoformat(latest["session"]), time(9, 15), SHANGHAI)
                   and (not self.state or self.state["records"][-1]["session"] < latest["session"]))
        version = (report["hash"], pair["hash"], latest["hash"], len(report.get("openings", [])))
        if version == self._version and not pending and not self.error:
            return
        keys = (DATA_KEY, PRICE_KEY, ai_shadow.KEY)
        snapshot = await read_datasets(keys + (CALENDAR,) if pending else keys)
        raw, prices, old = (snapshot.get(key) for key in keys)
        if report is not research.report:
            return
        edition = PinnedEdition(report["as_of"], report["hash"])
        if not raw or not edition.matches(through=raw["end"], data_hash=raw["hash"]) or not prices:
            raise ValueError("等待发布一致的预测输入")
        if self.state and (not old or self.state["records"] != old["records"][:len(self.state["records"])]
                           or self.state["through"] > old["through"]):
            raise ValueError("既有 AI 登记不连续")
        opening = None
        if pending and (not old or old["records"][-1]["session"] < latest["session"]):
            now = datetime.now(SHANGHAI)
            if opportunity(report["forward"], snapshot.get(CALENDAR), now) == latest["session"]:
                opening = latest["session"]
        if live:
            current = await asyncio.to_thread(ai_shadow.advance, raw, prices, report, old, now, append=opening)
        else:
            current = old
            if old:
                await asyncio.to_thread(ai_shadow.verify, raw, prices, report, old)
        if report is not research.report:
            return
        if current and current != old:
            await asyncio.to_thread(ai_shadow.verify, raw, prices, report, current)
            if report is not research.report:
                return
            if opening:
                calendar = await read_dataset(CALENDAR)
                if (report is not research.report or research.error or
                        opportunity(report["forward"], calendar, datetime.now(SHANGHAI)) != opening):
                    return
            if not await compare_and_save(ai_shadow.KEY, old, current):
                return  # A concurrent release won. Re-read and verify its record.
        self.state, self.error = current, None
        self.evidence = _evidence(report, current)
        self._version = version
