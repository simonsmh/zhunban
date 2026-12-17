"""Opt-in differential check of existing publications. No raw payloads in shadow state."""
from __future__ import annotations

import asyncio
from collections import Counter, OrderedDict
from collections.abc import Callable
from datetime import date, datetime, timedelta
import json
import logging
from time import monotonic

from app.config import get_settings
from app.services.data_products import LocalSource, Product, Proof, Purpose, Requirement, Result, Scope, resolve
from app.services.data_sources import Basis, Clock, Provider, SHANGHAI, Status, continuous, session_timestamp
from app.services.market_breadth import BreadthSample, MAX_AGE
from app.services.research_data import data_digest

logger = logging.getLogger(__name__)
SUMMARY_SECONDS = 15 * 60
PREFIX_CACHE_SIZE = 8


class Shadow:
    """Public-producer only; counters have a fixed bounded key space."""

    def __init__(self) -> None:
        self._counts: Counter[tuple[Product, Purpose, Result, bool]] = Counter()
        self._attempts: Counter[tuple[Provider, Status]] = Counter()
        self._last_attempt: dict[Provider, datetime] = {}
        self._observer_errors = 0
        self._portfolio_busy = 0
        self._portfolio_task: asyncio.Task[None] | None = None
        self._next_summary = monotonic() + SUMMARY_SECONDS
        self._prefixes: OrderedDict[tuple[str, date], str] = OrderedDict()

    @property
    def enabled(self) -> bool:
        return get_settings().data_products_shadow

    def observe(self, fn: Callable, *args, **kwargs) -> None:
        # An observer must not become a requirement for publishing a proven
        # existing product, even if an unfamiliar input breaks this prototype.
        try:
            fn(*args, **kwargs)
        except Exception as exc:
            self._error(exc)
        finally:
            self._safe_summary()

    def _error(self, exc: Exception) -> None:
        self._observer_errors += 1
        if self._observer_errors == 1:
            try:
                logger.warning("data_product_shadow observer_error=%s", type(exc).__name__)
            except Exception:
                pass  # The diagnostic sink itself is optional.

    def _safe_summary(self) -> None:
        try:
            self._emit_summary()
        except Exception as exc:
            self._error(exc)

    def _emit_summary(self) -> None:
        at = monotonic()
        if at < self._next_summary:
            return
        self._next_summary = at + SUMMARY_SECONDS
        # Cumulative process counts, not per-article, per-account, or per-price logs.
        logger.info("data_product_shadow_summary %s", json.dumps(self.summary(), separators=(",", ":"), sort_keys=True))

    def _record(self, product: Product, use: Purpose, result: Result, current: bool) -> Result:
        acceptable = result == Result.READY or (use == Purpose.VIEW and result == Result.VIEW_ONLY)
        match = acceptable == current
        key = product, use, result, match
        self._counts[key] += 1
        if not match and self._counts[key] == 1:
            logger.info("data_product_shadow product=%s use=%s proposed=%s current_accepted=%s",
                        product.value, use.value, result.value, current)
        return result

    def market_breadth(self, point: BreadthSample | None, active: date, now: datetime,
                       *, current: bool, attempts: dict | None = None) -> Result:
        for source, attempt in (attempts or {}).items():
            try:
                provider, status = Provider(source), Status(attempt["status"])
                stamp = session_timestamp(attempt["checked_at"])
            except (KeyError, ValueError, TypeError):
                continue
            if stamp is not None and (provider not in self._last_attempt or stamp > self._last_attempt[provider]):
                self._last_attempt[provider] = stamp
                self._attempts[provider, status] += 1
        if point:
            ev = point.evidence
            proof = Proof(ev.day, ev.clock, ev.received_at, ev.provider, Scope(point.scope),
                          ev.observed_at, complete=point.up + point.down > 0)
        else:
            proof = None
        verdict = resolve(Product.BREADTH, proof, Requirement(Purpose.LIVE_INPUT, active, now, max_age=MAX_AGE,
                                                             market_window=continuous))
        return self._record(Product.BREADTH, Purpose.LIVE_INPUT, verdict, current)

    def selected_etf(self, row: dict, day: date, now: datetime) -> Result:
        """A selected same-slot point is observable, not an execution input."""
        clock = Clock.EXCHANGE if row.get("source") == "腾讯行情" else Clock.CAPTURE
        stamp = session_timestamp(row.get("timestamp"))
        evidence = Proof(day, clock, now, Provider.TENCENT if clock == Clock.EXCHANGE else Provider.FUYAO,
                         Scope.SYMBOL, stamp if clock == Clock.EXCHANGE else None)
        req = Requirement(Purpose.VIEW, day, now)
        return self._record(Product.ETF_SLOT, req.use, resolve(Product.ETF_SLOT, evidence, req), current=True)

    def public_news(self, provider: Provider, published_at: datetime, received: datetime) -> Result:
        """One already accepted public event; publishing time is not a feed heartbeat."""
        if isinstance(published_at, datetime) and published_at.tzinfo is None:
            published_at = published_at.replace(tzinfo=SHANGHAI)  # Existing storage convention.
        stamp = session_timestamp(published_at)
        if stamp is None:
            return self._record(Product.NEWS, Purpose.EVENT, Result.CLOCK, current=True)
        proof = Proof(stamp.date(), Clock.PUBLICATION, received, provider, Scope.EVENT, stamp)
        req = Requirement(Purpose.EVENT, stamp.date(), received)
        return self._record(Product.NEWS, req.use, resolve(Product.NEWS, proof, req), current=True)

    def _edition(self, product: Product, raw: dict, actual_date: date, actual_version: str | None,
                 declared_date: date, declared_version: str | None, now: datetime) -> Result:
        stamp = session_timestamp(raw.get("fetched_at"))
        if stamp is None:
            return self._record(product, Purpose.PINNED, Result.CLOCK, current=True)
        evidence = Proof(actual_date, Clock.UNVERIFIED, stamp, LocalSource.REGISTERED_EDITION, Scope.EDITION,
                         closed=True, basis=Basis.RAW, version=actual_version)
        req = Requirement(Purpose.PINNED, declared_date, now, expected_version=declared_version)
        result = resolve(product, evidence, req)
        return self._record(product, Purpose.PINNED, result, current=True)

    def annual(self, raw: dict, published: dict, now: datetime) -> Result:
        """The annual report's edition is the checked full raw archive."""
        return self._edition(Product.ANNUAL, raw, date.fromisoformat(raw["end"]), raw.get("hash"),
                             date.fromisoformat(published["as_of"]), published.get("hash"), now)

    async def portfolio(self, raw: dict, published: dict, now: datetime) -> Result:
        """A valid paired edition can end before the newest raw input archive."""
        newest = date.fromisoformat(raw["end"])
        through = date.fromisoformat(published["through"])
        if through > newest:
            return self._record(Product.LAB, Purpose.PINNED, Result.SESSION, current=True)
        verified = archive_hash = raw["hash"]
        if through < newest:
            key = archive_hash, through
            if key not in self._prefixes:
                checked = await asyncio.to_thread(data_digest, raw["assets"], through.isoformat())
                self._prefixes[key] = checked
                if len(self._prefixes) > PREFIX_CACHE_SIZE:
                    self._prefixes.popitem(last=False)
            self._prefixes.move_to_end(key)
            verified = self._prefixes[key]
        return self._edition(Product.LAB, raw, through, verified, through, published.get("data_hash"), now)

    def queue_portfolio(self, raw: dict, published: dict, now: datetime) -> None:
        """At most one in-flight comparison; never hold up publication or WS."""
        if self._portfolio_task is not None and not self._portfolio_task.done():
            self._portfolio_busy += 1
            return
        claim = {field: published[field] for field in ("through", "data_hash")}
        self._portfolio_task = asyncio.get_running_loop().create_task(self._compare_portfolio(raw, claim, now))

    async def _compare_portfolio(self, raw: dict, claim: dict, now: datetime) -> None:
        try:
            await self.portfolio(raw, claim, now)
        except Exception as exc:
            self._error(exc)
        finally:
            self._safe_summary()

    async def stop_portfolio(self) -> None:
        if task := self._portfolio_task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self._portfolio_task = None

    def summary(self) -> dict[str, int]:
        counts = {".".join((product.value, purpose.value, result.value, "agree" if agree else "difference")): n
                  for (product, purpose, result, agree), n in sorted(self._counts.items())}
        counts.update({"attempt." + provider.value + "." + status.value: n
                       for (provider, status), n in sorted(self._attempts.items())})
        if self._portfolio_busy:
            counts["observer.lab_busy"] = self._portfolio_busy
        if self._observer_errors:
            counts["observer.error"] = self._observer_errors
        return counts


shadow = Shadow()
