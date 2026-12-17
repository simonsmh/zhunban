"""One selection policy for market breadth, with separate trade and review use."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import logging

from app.services.data_sources import Clock, Observation, Provider, Status, continuous, session_timestamp

logger = logging.getLogger(__name__)
CACHE_KEY = "zhunban:breadth:v2"
MAX_AGE = timedelta(seconds=90)
FUTURE_TOLERANCE = timedelta(0)
POLL_INTERVAL = timedelta(seconds=20)
PROVIDER_BACKOFF = timedelta(seconds=60)
DISPLAY_TTL = 12 * 3600
PROVIDERS = (Provider.EASTMONEY, Provider.XUANGUBAO)
LABELS = {Provider.EASTMONEY: "东方财富", Provider.XUANGUBAO: "选股宝", Provider.FUYAO: "同花顺扶摇"}


def count(value: object) -> int | None:
    if type(value) is int and 0 <= value <= 10_000:
        return value
    if isinstance(value, str) and 0 < len(value) <= 5 and value.isascii() and value.isdigit():
        return count(int(value))
    return None


@dataclass(frozen=True, slots=True)
class BreadthSample:
    evidence: Observation
    up: int
    down: int
    flat: int | None
    scope: str
    close: bool = False
    newest_at: datetime | None = None

    @classmethod
    def aggregate(cls, raw: object, source: Provider, received: datetime) -> tuple[BreadthSample | None, Status]:
        if not isinstance(raw, dict):
            return None, Status.MISSING
        stamp = session_timestamp(raw.get("observed_at"))
        if stamp is None:
            return None, Status.UNVERIFIED
        up, down, flat = (count(raw.get(k)) for k in ("up_count", "down_count", "flat_count"))
        scope = {Provider.EASTMONEY: "sh_sz", Provider.XUANGUBAO: "provider_a"}.get(source)
        if (up is None or down is None or not up + down or up + down + (flat or 0) > 10_000
                or scope is None or (raw.get("flat_count") is not None and flat is None)):
            return None, Status.INVALID
        newest = session_timestamp(raw.get("newest_at")) if source == Provider.EASTMONEY else stamp
        if (newest is None or newest.date() != stamp.date() or not continuous(newest)
                or not stamp <= newest <= received or newest - stamp > timedelta(seconds=30)):
            return None, Status.INVALID
        sample = cls(Observation(source, stamp.date(), stamp, received, Clock.EXCHANGE),
                     up, down, flat, scope, newest_at=newest)
        status = sample.live_status(received, received.date())
        return (sample if status in (Status.FRESH, Status.STALE) else None), status

    @classmethod
    def cached(cls, raw: object) -> BreadthSample | None:
        if not isinstance(raw, dict):
            return None
        try:
            source = Provider(raw["provider"])
            received = session_timestamp(raw["received_at"])
            if received is None:
                return None
            sample, status = cls.aggregate(raw, source, received)
            if status != Status.FRESH or sample is None or raw["day"] != sample.evidence.day.isoformat():
                return None
            return sample
        except (KeyError, TypeError, ValueError):
            return None

    @classmethod
    def census(cls, raw: object) -> BreadthSample | None:
        """The Fuyao census has a collection time, not an exchange-wide snapshot time."""
        if not isinstance(raw, dict) or raw.get("source") != LABELS[Provider.FUYAO]:
            return None
        try:
            captured = session_timestamp(raw["captured_at"])
            day = date.fromisoformat(raw["date"])
            sizes = raw["markets"]["all"]
            fields = ("up", "down", "flat", "unknown", "total")
            up, down, flat, unknown, total = (count(sizes[k]) for k in fields)
            if (captured is None or captured.date() < day or None in (up, down, flat, unknown, total)
                    or not total or up + down + flat + unknown != total):
                return None
            close = (raw.get("close") is True and len(set(raw["checked"])) >= 6
                     and {k.rsplit(".", 1)[-1] for k in raw["checked"]} == {"SH", "SZ", "BJ"})
            return cls(Observation(Provider.FUYAO, day, None, captured, Clock.CAPTURE),
                       up, down, flat, "all_a", close)
        except (KeyError, TypeError, ValueError, AttributeError):
            return None

    def live_status(self, now: datetime, day: date) -> Status:
        if self.close:
            return Status.CLOSED
        if not continuous(now):
            return Status.OUTSIDE_WINDOW
        return self.evidence.status(now, day, max_age=MAX_AGE, future=FUTURE_TOLERANCE, window=continuous)

    def stored(self) -> dict:
        ev = self.evidence
        return {"provider": ev.provider.value, "day": ev.day.isoformat(),
                "observed_at": ev.observed_at.isoformat(timespec="seconds") if ev.observed_at else None,
                "newest_at": self.newest_at.isoformat(timespec="seconds") if self.newest_at else None,
                "received_at": ev.received_at.isoformat(timespec="seconds"),
                "up_count": self.up, "down_count": self.down, "flat_count": self.flat}

    def public(self, now: datetime, day: date) -> dict:
        status = self.live_status(now, day)
        return {**self.stored(), "label": LABELS[self.evidence.provider], "scope": self.scope,
                "status": status.value, "clock": self.evidence.clock.value}


def choose(
    day: date, now: datetime, live: BreadthSample | None, census: BreadthSample | None,
) -> tuple[BreadthSample | None, BreadthSample | None]:
    """Return (risk sample, display sample). Never mix providers or different sessions."""
    if live and live.live_status(now, day) == Status.FRESH:
        return live, live
    candidates = [p for p in (live, census) if p and p.evidence.day <= day and p.evidence.received_at <= now]
    display = max(candidates, key=lambda p: (p.evidence.day, p.close,
                                            p.evidence.observed_at or p.evidence.received_at), default=None)
    return None, display


Loader = Callable[[], Awaitable[tuple[object, Status]]]


class LiveBreadth:
    """Background-poll only, one attempt per capability; no queries from HTTP/WS."""

    def __init__(self) -> None:
        self.latest: BreadthSample | None = None
        self.attempts: dict[Provider, tuple[Status, datetime]] = {}
        self._retry: dict[Provider, datetime] = {}
        self._cache_retry: datetime | None = None
        self._lock = asyncio.Lock()

    async def refresh(self, now: datetime, shared, loaders: dict[Provider, Loader],
                      *, received_clock: Callable[[], datetime]) -> None:
        if not continuous(now):
            return
        async with self._lock:
            key = f"{CACHE_KEY}:{now.date()}"
            if (shared is not None and not (self._cache_retry and now < self._cache_retry)
                    and (self.latest is None or self.latest.evidence.day != now.date())):
                self._cache_retry = now + POLL_INTERVAL
                self.latest = BreadthSample.cached(await shared.get_json(key)) or self.latest
            for provider in PROVIDERS:
                if provider not in loaders:
                    continue
                if provider in self._retry and now < self._retry[provider]:
                    attempt = self.attempts.get(provider)
                    if (attempt and attempt[0] == Status.FRESH and self.latest
                            and self.latest.evidence.provider == provider
                            and self.latest.live_status(now, now.date()) == Status.FRESH):
                        return
                    continue
                raw, status = await loaders[provider]()
                received = received_clock()
                sample = None
                if status == Status.FRESH:
                    sample, status = BreadthSample.aggregate(raw, provider, received)
                    if received.date() != now.date() or sample and sample.evidence.day != now.date():
                        sample, status = None, Status.WRONG_SESSION
                attempt = self.attempts.get(provider)
                self.attempts[provider] = (status, received)
                self._retry[provider] = received + (PROVIDER_BACKOFF if status in (
                    Status.THROTTLED, Status.TIMEOUT, Status.UPSTREAM_HTTP, Status.UNAVAILABLE,
                    Status.UNVERIFIED, Status.INVALID, Status.MISSING,
                ) else POLL_INTERVAL)
                if attempt is None or attempt[0] != status:
                    logger.info("market_source feed=breadth source=%s status=%s", provider.value, status.value)
                if status == Status.FRESH and sample is not None:
                    previous = self.latest
                    if (previous is None or previous.evidence.day != sample.evidence.day
                            or previous.evidence.observed_at < sample.evidence.observed_at):
                        self.latest = sample
                        if shared is not None:
                            await shared.set_json(key, sample.stored(), DISPLAY_TTL)
                    return

    def health(self, day: date) -> dict:
        return {p.value: {"status": s.value, "checked_at": at.isoformat(timespec="seconds")}
                for p, (s, at) in self.attempts.items() if at.date() == day}
