"""Prepare public backtest inputs once per checked close, never in a request handler."""
from __future__ import annotations

import asyncio
from datetime import date, datetime
from hashlib import sha256
import logging

import httpx

from app.config import get_settings
from app.db.datasets import read_dataset, save_datasets
from app.engine.fixed import ETF
from app.engine.lab import PRICE_KEY as KEY, SYMBOLS, project, validate_prices
from app.engine.risk_model import CUT, PRIOR
from app.services.transport import provider_tls
from app.services.ai_shadow import Paper
from app.services.data_sources import PinnedEdition, SHANGHAI
from app.services.product_shadow import shadow
from app.services.fund_data import east_bars
from app.services.fund_disclosures import disclosures
from app.services.lab_turnover import Turnover
from app.services.ws_manager import ws_manager
from app.services.research import DATA_KEY, encode, research

logger = logging.getLogger(__name__)


async def restore_prices() -> dict | None:
    prices = await read_dataset(KEY)
    if prices is not None or not get_settings().enable_live_upstream:
        return prices
    start, end = date.fromisoformat(PRIOR), date.fromisoformat(CUT)
    prices = {}
    async with httpx.AsyncClient(verify=provider_tls(), timeout=12) as client:
        for sym in SYMBOLS:
            bars = await east_bars(client, sym, start, end, adjusted=False)
            if not bars:
                return None
            prices[sym] = {bar.day: [bar.open, bar.close, bar.amount] for bar in bars}
    # Only accept the independently checked historical sample. New dates use the paired tracker.
    await asyncio.to_thread(validate_prices, prices)
    await save_datasets({KEY: prices}, insert_only=True)
    return prices


class Lab:
    def __init__(self):
        self.paper = Paper()
        self.turnover = Turnover()
        self._version = None
        self._published = None
        self._study = b"null"
        self._publish(None)

    def _publish(self, error: str | None) -> None:
        self._error = error
        # A same-date close and NAV are a display-only valuation check. Keep
        # them outside study inputs, registered forecasts and trading rules.
        basis = disclosures.data.get(ETF, {}).get("basis")
        identity = (self._version, error, self.paper.error, self.paper.evidence, self.paper.checking, basis,
                    self.paper.state and self.paper.state["hash"])
        if identity == self._published:
            return
        self._published = identity
        meta = encode({"error": error, "observation": self.paper.state, "evidence": self.paper.evidence,
                       "valuation": {ETF: basis} if basis else {}, "observation_checking": self.paper.checking,
                       "observation_error": self.paper.error})
        self.body = b'{"study":' + self._study + b',' + meta[1:]
        self.etag = f'W/"{sha256(self.body).hexdigest()}"'

    async def refresh(self) -> None:
        report = research.report or {}
        pair = report.get("paired")
        through = (pair or {}).get("through", CUT)
        latest = report.get("as_of", CUT)
        version = through, latest, report.get("hash"), self.turnover.revision
        # A first publication can precede the annual report. Its stored hash
        # comes from raw, so the missing report hash cannot match until research is ready.
        if version == self._version or not report and self._version is not None:
            return
        raw = await read_dataset(DATA_KEY)
        if not raw or report and not PinnedEdition(latest, report["hash"]).matches(
            through=raw["end"], data_hash=raw["hash"],
        ):
            return  # A close is being verified. Never mix old and new publications.
        prices = await restore_prices()
        if not prices:
            self._publish("四只 ETF 的历史归档暂不可用，稍后自动重试")
            return
        data = await asyncio.to_thread(project, raw, prices, pair, report.get("openings", []))
        if data["through"] > CUT and report is research.report:
            try:
                await self.turnover.enrich(data, raw, pair)
            except Exception as exc:
                logger.warning("Optional lab turnover held: %s", type(exc).__name__)
        if report and report is not research.report:
            return
        if not report:
            latest = raw["end"]
            version = through, latest, raw["hash"], self.turnover.revision
        self._study = await asyncio.to_thread(encode, data)
        self._version = version
        self._publish("新收盘尚未完成跨市场核验，暂用上次结果" if latest > data["through"] else None)
        if shadow.enabled:
            shadow.observe(shadow.queue_portfolio, raw, data, datetime.now(SHANGHAI))

    async def run(self) -> None:
        try:
            await self._run()
        finally:
            await shadow.stop_portfolio()
            if task := self.turnover.task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        while True:
            research.changed.clear()
            etag = self.etag
            try:
                await self.refresh()
            except Exception as exc:
                logger.warning("Interactive research held: %s", type(exc).__name__)
                self._publish("回测数据暂未通过核验，等待重试")
            if self._version and research.report:
                try:
                    await self.paper.refresh(research.report)
                except Exception as exc:
                    logger.warning("AI observation held: %s", type(exc).__name__)
                    self.paper.error = "AI 对照登记或行情未通过核对，原始记录保留"
                self._publish(self._error)
            if etag != self.etag:
                await ws_manager.broadcast("lab_changed", {"version": self.etag})
            try:
                await asyncio.wait_for(research.changed.wait(), 300 if self._version is None and self._error else 20)
            except asyncio.TimeoutError:
                pass


lab = Lab()
