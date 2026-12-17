"""Data-product contracts. No HTTP, stores, provider routing, account access or pushes."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
import re

from app.services.data_sources import Basis, Clock, PinnedEdition, Provider, SHANGHAI, session_timestamp


class Product(StrEnum):
    CALENDAR = "calendar"
    INDEX = "market.indices"
    BREADTH = "market.breadth.live"
    CENSUS = "market.breadth.census"
    POOLS = "market.limit_pools"
    WINNERS = "market.prior_winners"
    BOOK = "stock.orderbook"
    AUCTION = "stock.auction_final"
    ETF_SLOT = "etf.slot"
    ETF_CHART = "etf.adjusted_chart"
    ETF_RAW = "etf.raw_prices"
    ETF_MINUTES = "etf.turnover_minutes"
    ETF_ACTIONS = "etf.cash_and_split_events"
    ETF_NAV = "etf.same_day_nav_check"
    EQUITY_TAPE = "stock.replay_minutes"
    ANNUAL = "research.annual"
    LAB = "research.portfolio"
    BALANCE = "research.stock_bond_gold"
    OVERNIGHT = "research.overnight"
    NEWS = "events.news"
    DISCLOSURE = "events.issuer_disclosure"


class Purpose(StrEnum):
    VIEW = "view"
    LIVE_INPUT = "live_input"  # Input qualification, not an authorization to buy.
    REPLAY_INPUT = "replay_input"
    PINNED = "pinned"
    EVENT = "event"
    SCHEDULE = "schedule"


class Result(StrEnum):
    READY = "ready"
    VIEW_ONLY = "view_only"
    PURPOSE = "purpose_not_supported"
    MISSING = "missing"
    PARTIAL = "partial"
    SESSION = "session_mismatch"
    CLOCK = "unverified_clock"
    STALE = "stale"
    FUTURE = "future"
    BASIS = "basis_mismatch"
    REVISION = "revision_mismatch"
    SCOPE = "scope_unverified"


class Scope(StrEnum):
    SH_SZ = "sh_sz"
    ALL_A = "all_a"
    PROVIDER_A = "provider_a"
    SYMBOL = "symbol"
    COHORT = "cohort"
    EDITION = "frozen_edition"
    EVENT = "event"
    CALENDAR = "calendar"


class LocalSource(StrEnum):
    VERIFIED_ARCHIVE = "verified_archive"
    REGISTERED_EDITION = "registered_edition"


@dataclass(frozen=True, slots=True)
class Policy:
    purposes: frozenset[Purpose]
    basis: Basis | None = None
    dated_aggregate: bool = False
    live_scopes: frozenset[Scope] = frozenset()


def _policy(*purposes: Purpose, basis: Basis | None = None, dated_aggregate: bool = False,
            live_scopes: tuple[Scope, ...] = ()) -> Policy:
    return Policy(frozenset((Purpose.VIEW, *purposes)), basis, dated_aggregate, frozenset(live_scopes))


# A catalogue of logical products, not a new call graph. Providers can supply
# multiple products; they cannot inherit eligibility from another product.
POLICIES = MappingProxyType({
    Product.CALENDAR: _policy(Purpose.SCHEDULE),
    Product.INDEX: _policy(),
    Product.BREADTH: _policy(Purpose.LIVE_INPUT, live_scopes=(Scope.SH_SZ, Scope.ALL_A)),
    Product.CENSUS: _policy(),
    Product.POOLS: _policy(Purpose.LIVE_INPUT, dated_aggregate=True),
    Product.WINNERS: _policy(Purpose.LIVE_INPUT),
    Product.BOOK: _policy(Purpose.LIVE_INPUT),
    Product.AUCTION: _policy(Purpose.LIVE_INPUT),
    Product.ETF_SLOT: _policy(),
    Product.ETF_CHART: _policy(basis=Basis.ADJUSTED),
    Product.ETF_RAW: _policy(Purpose.REPLAY_INPUT, Purpose.PINNED, basis=Basis.RAW),
    Product.ETF_MINUTES: _policy(Purpose.REPLAY_INPUT, basis=Basis.RAW),
    Product.ETF_ACTIONS: _policy(Purpose.REPLAY_INPUT, Purpose.PINNED),
    Product.ETF_NAV: _policy(basis=Basis.RAW),
    Product.EQUITY_TAPE: _policy(Purpose.REPLAY_INPUT, basis=Basis.RAW),
    Product.ANNUAL: _policy(Purpose.PINNED, basis=Basis.RAW),
    Product.LAB: _policy(Purpose.PINNED, basis=Basis.RAW),
    Product.BALANCE: _policy(Purpose.PINNED, basis=Basis.RAW),
    Product.OVERNIGHT: _policy(Purpose.PINNED),
    Product.NEWS: _policy(Purpose.EVENT),
    Product.DISCLOSURE: _policy(Purpose.EVENT),
})


@dataclass(frozen=True, slots=True)
class Proof:
    day: date
    clock: Clock
    received_at: datetime
    source: Provider | LocalSource
    scope: Scope
    observed_at: datetime | None = None
    complete: bool = True
    basis: Basis | None = None
    version: str | None = None
    closed: bool = False
    dated_aggregate: bool = False  # Independently attributable aggregate, not an exchange tick.


@dataclass(frozen=True, slots=True)
class Requirement:
    use: Purpose
    day: date
    as_of: datetime
    max_age: timedelta | None = None
    expected_version: str | None = None
    market_window: Callable[[datetime], bool] | None = None


def resolve(product: Product, proof: Proof | None, requirement: Requirement) -> Result:
    """Decide whether an already collected artefact supports one requested purpose."""
    spec = POLICIES[product]
    if requirement.use not in spec.purposes:
        return Result.PURPOSE
    if proof is None:
        return Result.MISSING
    now = session_timestamp(requirement.as_of)
    received = session_timestamp(proof.received_at)
    stamp = session_timestamp(proof.observed_at)
    if now is None or received is None:
        return Result.CLOCK
    if received > now or stamp and (stamp > received or stamp > now):
        return Result.FUTURE
    if spec.basis is not None and proof.basis != spec.basis:
        return Result.BASIS
    if proof.day > requirement.day or requirement.use != Purpose.VIEW and proof.day != requirement.day:
        return Result.SESSION
    if requirement.use == Purpose.VIEW:
        if not proof.complete or proof.day != requirement.day:
            return Result.VIEW_ONLY
        if (stamp is None or proof.clock not in (Clock.EXCHANGE, Clock.CORROBORATED)
                or stamp.astimezone(SHANGHAI).date() != proof.day):
            return Result.VIEW_ONLY
        if requirement.max_age and now - stamp > requirement.max_age:
            return Result.VIEW_ONLY
        return Result.READY
    if not proof.complete:
        return Result.PARTIAL
    if requirement.use == Purpose.SCHEDULE:
        # Only an actual exchange-calendar publication can announce a future
        # open; weekday guesses and proxy trading history aren't a calendar.
        if (proof.scope != Scope.CALENDAR or proof.source != Provider.FUYAO
                or proof.clock != Clock.PUBLICATION or requirement.max_age is None):
            return Result.SCOPE
        return Result.STALE if now - received > requirement.max_age else Result.READY
    if requirement.use in (Purpose.PINNED, Purpose.REPLAY_INPUT):
        if not proof.closed:
            return Result.CLOCK
        if requirement.use == Purpose.PINNED and (
                not isinstance(proof.source, LocalSource)
                or not isinstance(proof.version, str) or not re.fullmatch(r"[a-f0-9]{64}", proof.version)
                or proof.version != requirement.expected_version):
            return Result.REVISION
        return Result.READY
    if stamp is None or stamp.date() != proof.day:
        return Result.CLOCK
    if requirement.use == Purpose.LIVE_INPUT and (
        proof.day != now.date() or not isinstance(proof.source, Provider)
        or (proof.clock not in (Clock.EXCHANGE, Clock.CORROBORATED)
         and not (spec.dated_aggregate and proof.clock == Clock.CAPTURE and proof.dated_aggregate))
        or requirement.max_age is None
    ):
        return Result.CLOCK
    if requirement.use == Purpose.LIVE_INPUT and spec.live_scopes and proof.scope not in spec.live_scopes:
        return Result.SCOPE
    if requirement.use == Purpose.EVENT and proof.clock != Clock.PUBLICATION:
        return Result.CLOCK
    if requirement.market_window and (not requirement.market_window(now) or not requirement.market_window(stamp)):
        return Result.SESSION
    if requirement.max_age and now - stamp > requirement.max_age:
        return Result.STALE
    return Result.READY

@dataclass(frozen=True, slots=True)
class DatedValuation:
    day: str
    close: float
    nav: float


def select_etf_valuation(navs: Mapping[str, float], closes: Mapping[str, float],
                         latest_closed: date, *, basis: Basis) -> DatedValuation | None:
    """Pick one same-session raw close and dated unit NAV, not two latest values."""
    if basis != POLICIES[Product.ETF_NAV].basis:
        return None
    cutoff = latest_closed.isoformat()
    day = max((session for session in navs.keys() & closes.keys() if session <= cutoff), default=None)
    return DatedValuation(day, closes[day], navs[day]) if day is not None else None


def matched_raw_edition(product: Product, archive_through: str, archive_hash: str, *,
                        through: str, data_hash: str) -> bool:
    """Match the full verified archive, not the valid shorter prefix of a different publication."""
    policy = POLICIES[product]
    return (Purpose.PINNED in policy.purposes and policy.basis == Basis.RAW
            and PinnedEdition(archive_through, archive_hash).matches(through=through, data_hash=data_hash))
