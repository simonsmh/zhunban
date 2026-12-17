"""Market-data policy shared by live, historical and pinned consumers.

Do not treat request/cache time as exchange time. No credentials, clients, user
scope, persistence, or financial computations belong in this module.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from time import monotonic
from typing import TypeVar
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")


class Provider(StrEnum):
    FUYAO = "fuyao"
    EASTMONEY = "eastmoney"
    TENCENT = "tencent"
    SINA = "sina"
    XUANGUBAO = "xuangubao"
    JIN10 = "jin10"


class Clock(StrEnum):
    EXCHANGE = "exchange"
    CORROBORATED = "corroborated"
    CAPTURE = "capture"
    UNVERIFIED = "unverified"
    PUBLICATION = "publication"


class Status(StrEnum):
    FRESH = "fresh"
    CLOSED = "closed"
    STALE = "stale"
    MISSING = "missing"
    UNVERIFIED = "unverified"
    WRONG_SESSION = "wrong_session"
    OUTSIDE_WINDOW = "outside_window"
    INVALID = "invalid"
    THROTTLED = "throttled"
    TIMEOUT = "timeout"
    UPSTREAM_HTTP = "upstream_http"
    UNAVAILABLE = "unavailable"
    BACKOFF = "backoff"


class Basis(StrEnum):
    RAW = "raw"
    ADJUSTED = "adjusted"


def book_provider(source: str | None) -> Provider:
    return {"eastmoney_l5": Provider.EASTMONEY, "sina_l5": Provider.SINA}.get(source, Provider.TENCENT)


def session_timestamp(value: object) -> datetime | None:
    """Require a real, timezone-qualified timestamp at a normalized boundary."""
    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
        if isinstance(stamp, datetime) and stamp.utcoffset() is not None:
            return stamp.astimezone(SHANGHAI)
    except (ValueError, OverflowError):
        pass
    return None


def epoch_timestamp(value: object) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        # Providers document seconds or milliseconds. A small number (HHMMSS,
        # zero, a placeholder) will fail the requested-session check.
        return datetime.fromtimestamp(value / 1000 if value >= 10**12 else value, SHANGHAI)
    except (ValueError, OverflowError, OSError):
        return None


def continuous(at: datetime) -> bool:
    stamp = at.astimezone(SHANGHAI)
    return stamp.weekday() < 5 and (time(9, 30) <= stamp.time() <= time(11, 30)
                                  or time(13) <= stamp.time() <= time(15))


def same_session(at: datetime, day: date) -> bool:
    return at.astimezone(SHANGHAI).date() == day


def closed_session(day: date, now: datetime, *, final_at: time = time(15, 10)) -> bool:
    """Evaluate a date from a separately verified exchange calendar/tape."""
    local = now.astimezone(SHANGHAI)
    return day < local.date() or (day == local.date() and local.time() >= final_at)


def recent_event(at: datetime, now: datetime, *, future: timedelta, max_age: timedelta | None = None) -> bool:
    """News/disclosure times are event clocks, not exchange/session heartbeats."""
    stamp = session_timestamp(at)
    if stamp is None:
        return False
    age = now - stamp
    return age >= -future and (max_age is None or age <= max_age)


@dataclass(frozen=True, slots=True)
class PinnedEdition:
    """Exact data identity, not a cache freshness test or 'latest available' fallback."""

    through: str
    data_hash: str

    def matches(self, *, through: str, data_hash: str) -> bool:
        return self.through == through and self.data_hash == data_hash


@dataclass(frozen=True, slots=True)
class Observation:
    provider: Provider
    day: date
    observed_at: datetime | None
    received_at: datetime
    clock: Clock

    def status(
        self, now: datetime, day: date, *, max_age: timedelta, future: timedelta = timedelta(0),
        window: Callable[[datetime], bool] | None = None, allow_capture: bool = False,
    ) -> Status:
        if self.day != day:
            return Status.WRONG_SESSION
        stamp = session_timestamp(self.observed_at)
        if stamp is None or not (self.clock in (Clock.EXCHANGE, Clock.CORROBORATED) or
                                 (allow_capture and self.clock == Clock.CAPTURE)):
            return Status.UNVERIFIED
        if not same_session(stamp, day):
            return Status.WRONG_SESSION
        if window and not window(stamp):
            return Status.OUTSIDE_WINDOW
        age = now - stamp
        if age < -future or stamp > self.received_at + future:
            return Status.INVALID
        return Status.FRESH if age <= max_age else Status.STALE


T = TypeVar("T")


async def first_accepted(
    *sources: tuple[Provider, Callable[[], Awaitable[T]]], accept: Callable[[T], bool],
) -> tuple[Provider, T] | None:
    """Choose one whole source, in caller order; a value of zero/[] is not failure."""
    for provider, fetch in sources:
        value = await fetch()
        if accept(value):
            return provider, value
    return None


class ProviderQuota:
    """One provider/key quota per process, not a cross-feed failure breaker.

    Only explicit quota responses affect other feeds. Return promptly rather
    than queueing a burst behind a successful but slow archival fetch.
    """

    def __init__(self, capacity: int, cooldown: float = 30) -> None:
        self.capacity = capacity
        self.cooldown = cooldown
        self.available_at = 0.0
        self.in_flight = 0

    def acquire(self, *, background: bool = False) -> bool:
        # Background requests leave two slots reserved for live uses.
        slots = self.capacity - 2 if background else self.capacity
        if monotonic() < self.available_at or self.in_flight >= slots:
            return False
        self.in_flight += 1
        return True

    def release(self) -> None:
        self.in_flight -= 1

    def throttle(self, retry_after: float = 0) -> None:
        self.available_at = max(self.available_at, monotonic() + max(self.cooldown, retry_after))
