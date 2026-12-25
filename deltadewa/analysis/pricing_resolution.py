"""Decide, once, what the book is priced on (9b, feed-only since 9c.3).

Every price in the program rests on four inputs: the index level (spot), the
risk-free rate, the dividend yield and each option's implied volatility. The
dividend yield is typed (no feed can isolate it, 9b.0). The other three come
from the feed and **nowhere else**: there is no typed rung. This module
chooses, for each of them, one value and where it came from, down its own
ladder:

``OVERRIDE``
    Your own value, pinned above the feed (spot, or one option's IV): an
    emergency tool. It sits above every rung below.
``FETCHED``
    From the newest session its source could have released.
``LAST_GOOD``
    From the newest earlier session that has it, aged in sessions. For an
    option, the newest session in which **that contract** quoted usably.
``FILL``
    For an option never quoted: the IV solved from its own opening fill's
    price. A lot opened today has no close quote until tomorrow's refresh.
``EXPIRED``
    A lot at or past expiry is priced at its intrinsic value, which no
    volatility changes.
``UNMEASURED``
    None of the above: the option is **not priced**. It is left out of the
    priced book and every book-level graded figure says so.

With no spot or no rate at all (a new host before its first refresh), the
book is not priced at all.

**Where last good values come from.** The cache keeps only the latest chain,
and it is not backed up. The chain history in ``exports/chain-history/``
is: every held contract's quote, the index level and the rate, per session
(:func:`~deltadewa.marketdata.chain_history.read_recent_sessions`). A
session is read together, so an IV from an earlier session is solved at that
session's index level and rate. The newest session's IVs are solved at the
rate the book is priced on, so a mid reprices exactly (9b.0).

**A feed too old to trust is still used.** Past
``pricing_feed.feed_down_after_sessions`` the book keeps pricing on the last
good close, and the program says PRICING FEED DOWN and marks verdicts stale
(:func:`feed_alarm`).

The resolver is **pure**: the feed is read once, by :func:`read_feed`, and
handed in, so one process can never price two pages on two chains. A fed
value's age is the number of sessions behind the newest one its source could
have released (``deltadewa.marketdata.releases``). The origin is decided at
the instant the process read the feed (``resolved_at``); :func:`feed_alarm`
and :func:`sessions_behind` take the instant they are asked at, so a process
that is not restarted still reports the age growing.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.chain_quotes import read_contract
from deltadewa.analysis.convexity_band import NOT_MEASURED
from deltadewa.analysis.implied_vol import cmt_to_continuous, solve_implied_vol
from deltadewa.analysis.market_environment import (
    DataQuality,
    data_quality_of,
)
from deltadewa.formatters.values import (
    format_count,
    format_date,
    format_sessions,
    plural_phrase,
)
from deltadewa.marketdata import MarketDataError, Source
from deltadewa.marketdata.chain import MatchFlag
from deltadewa.marketdata.chain_history import read_recent_sessions
from deltadewa.marketdata.releases import (
    chain_sessions_behind,
    rate_sessions_behind,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from deltadewa.analysis.chain_quotes import ChainReading
    from deltadewa.constants import OptionType
    from deltadewa.ips_config import IpsConfig, IpsPricingFeed
    from deltadewa.marketdata import MarketDataProvider, Observation
    from deltadewa.marketdata.chain import ChainSnapshot
    from deltadewa.marketdata.chain_history import SessionRecord
    from deltadewa.portfolio.book_record import BookRecord, Override

__all__ = [
    "FEED_DOWN_WORD",
    "FEED_ORIGINS",
    "NOTHING_CACHED_WORD",
    "BookInputs",
    "FeedAlarm",
    "FeedInputs",
    "InputOrigin",
    "LegTerms",
    "OpeningFill",
    "OverrideKind",
    "ResolvedInputs",
    "ResolvedValue",
    "SeriesUse",
    "describe_flags",
    "feed_alarm",
    "leg_terms",
    "newer_cached_session",
    "read_feed",
    "resolve_pricing_inputs",
    "resolve_safely",
    "sessions_behind",
]

#: Why a quote cannot be priced from, in the words a panel shows.
_FLAG_REASONS: Final[dict[MatchFlag, str]] = {
    MatchFlag.ABSENT: "not listed on the chain",
    MatchFlag.ZERO_BID: "no bid",
    MatchFlag.NO_ASK: "no ask",
    MatchFlag.WIDE: "spread too wide to price from",
    MatchFlag.CROSSED: "bid above ask",
    MatchFlag.NO_SOLVE: "no volatility reproduces the mid",
    MatchFlag.STALE_QUOTE: "quote past the limit",
}

#: The one freshness alarm's word. A banner and a headline prefix, not a
#: status of any table row, so the registry
#: (:mod:`deltadewa.analysis.vocabulary`) has no member for it, and it is
#: defined here because the registry imports this module.
FEED_DOWN_WORD: Final = "PRICING FEED DOWN"

#: ``/health``'s word for a feed series the cache holds nothing of. It reads
#: the cache on every request, whereas the alarm above is graded on the
#: prices the app started with, so the two can differ: a cache emptied since
#: start says this word beside a ``status`` the alarm still reads ``ok``. It
#: is not the alarm, so it is not the alarm's word.
NOTHING_CACHED_WORD: Final = "NOTHING CACHED"

#: The volatility an expired option is built with. Its price is intrinsic
#: value, which does not depend on it (``OptionValuation``), so no figure
#: rests on this number.
_EXPIRED_NOMINAL_VOL: Final = 0.2


class InputOrigin(StrEnum):
    """Where one effective pricing input came from."""

    FETCHED = "FETCHED"
    LAST_GOOD = "LAST_GOOD"
    FILL = "FILL"
    OVERRIDE = "OVERRIDE"
    EXPIRED = "EXPIRED"
    UNMEASURED = "UNMEASURED"


class OverrideKind(StrEnum):
    """The inputs an operator can pin above the feed (D7).

    The rate is not one: it has no divergence to warn against.
    """

    SPOT = "spot"
    VOLATILITY = "volatility"


#: Origins that are the feed's own number.
FEED_ORIGINS: Final = frozenset({InputOrigin.FETCHED, InputOrigin.LAST_GOOD})


def aged_origin(origin: InputOrigin, behind: int | None) -> InputOrigin:
    """Return *origin* as it reads once its value is *behind* sessions old.

    A value that was fetched when the process read the feed is last good as
    soon as a later session has been released. Every other origin keeps its
    name: a fill, an override or an expired lot is not a feed reading.
    """
    if origin is InputOrigin.FETCHED and behind:
        return InputOrigin.LAST_GOOD
    return origin


def describe_flags(
    flags: frozenset[MatchFlag],
    *,
    sessions_old: int | None = None,
    limit: int | None = None,
    whole_feed_sessions: int | None = None,
) -> str:
    """Return a reading's flags in words (never raw codes), or ``""``.

    A stale quote says its age against the limit when both are given, so a
    reader sees the number and not only that it is past one (B10). With
    *whole_feed_sessions* (the quote is from the priced close and the feed
    alarm is raised: the alarm's own count, which the rate can set) it says
    the whole feed is that old instead: every lot is on that close, so "past
    the limit" would read as one lot's fault (#648).
    """
    reasons = {
        flag: _FLAG_REASONS[flag]
        for flag in sorted(flags, key=lambda flag: flag.value)
        if flag in _FLAG_REASONS
    }
    if MatchFlag.STALE_QUOTE in reasons:
        if whole_feed_sessions is not None:
            reasons[MatchFlag.STALE_QUOTE] = (
                "the whole feed is "
                f"{format_sessions(whole_feed_sessions, old=True)} "
                f"({FEED_DOWN_WORD})"
            )
        elif sessions_old is not None and limit is not None:
            reasons[MatchFlag.STALE_QUOTE] = (
                f"quote {format_sessions(sessions_old, old=True)}, "
                f"past the limit of {format_count(limit, 'session')}"
            )
    return ", ".join(reasons.values())


@dataclass(frozen=True)
class LegTerms:
    """The contract a held leg is, as the chain matches it."""

    position_id: str
    expiry: date
    option_type: OptionType
    strike: float


def leg_terms(record: BookRecord) -> tuple[LegTerms, ...]:
    """Read every recorded leg's contract, in book order."""
    return tuple(
        LegTerms(
            position_id=leg.position_id,
            expiry=leg.expiry,
            option_type=leg.option_type,
            strike=leg.strike_price,
        )
        for leg in record.legs
    )


@dataclass(frozen=True)
class BookInputs:
    """What the saved book contributes to pricing: nothing from the market.

    Attributes:
        dividend_yield: The typed dividend yield.
        spot_override: Your spot pinned above the feed, or ``None``.
        leg_overrides: Your IVs pinned above the feed, by ``position_id``.

    """

    dividend_yield: float
    spot_override: Override | None = None
    leg_overrides: Mapping[str, Override] = field(default_factory=dict)

    @classmethod
    def from_record(cls, record: BookRecord) -> BookInputs:
        """Read the typed yield and the pins off the saved book."""
        return cls(
            dividend_yield=record.dividend_yield.value,
            spot_override=record.spot_override,
            leg_overrides={
                leg.position_id: leg.volatility_override
                for leg in record.legs
                if leg.volatility_override is not None
            },
        )


@dataclass(frozen=True)
class OpeningFill:
    """A lot's own opening trade: what a never-quoted lot is priced from.

    Attributes:
        position_id: The lot.
        price_per_share: The fill price.
        session: The trade date.

    """

    position_id: str
    price_per_share: float
    session: date


@dataclass(frozen=True)
class FeedInputs:
    """What the feed held when the process read it, read once.

    Attributes:
        chain: The cached chain, or ``None``.
        rate: The cached rate (FRED percent), or ``None``.
        index_spot: The CBOE index close: ``/health``'s cross-check of the
            chain's own index level, never a price.
        history: Recorded sessions, newest first.

    """

    chain: Observation[ChainSnapshot] | None = None
    rate: Observation[float] | None = None
    index_spot: Observation[float] | None = None
    history: tuple[SessionRecord, ...] = ()


def read_feed(
    provider: MarketDataProvider | None,
    ips_config: IpsConfig | None,
    history_dir: Path | None,
) -> FeedInputs:
    """Read, once, the cached series and the recorded history.

    A series nothing has cached is ``None``, not an error: the resolver
    looks further down the ladder.

    Args:
        provider: The market-data provider (read-only in the app), or
            ``None`` for none.
        ips_config: The policy.
        history_dir: ``exports/chain-history``, or ``None``.

    Returns:
        The readings.

    """
    history = () if history_dir is None else read_recent_sessions(history_dir)
    if provider is None or ips_config is None:
        return FeedInputs(history=history)
    instrument = ips_config.program.instrument
    chain = None
    try:
        chain = provider.get_option_chain(instrument)
    except MarketDataError:
        chain = None
    rate = None
    try:
        rate = provider.get_rate(ips_config.pricing_feed.rate_series)
    except MarketDataError:
        rate = None
    index_spot = None
    try:
        index_spot = provider.get_spot(instrument)
    except MarketDataError:
        index_spot = None
    return FeedInputs(
        chain=chain,
        rate=rate,
        index_spot=index_spot,
        history=history,
    )


@dataclass(frozen=True)
class ResolvedValue:
    """One effective input, with where it came from.

    Attributes:
        value: The number the book is priced on, or ``None`` for an
            ``UNMEASURED`` option.
        origin: Where it came from.
        detail: The label shown beside it ("chain index level, 2026-11-16
            close"). It names the source and never an age: it is fixed when
            the feed is read, and an age is said as of the reader's instant.
        session: The session a fed or fill value is from, else ``None``.
        fetched: The feed's own figure when an override prices instead, so a
            reader sees both.
        quality: The feed reading's source grade for a fed value.
        sessions_behind: How many releasable sessions old a fed value was
            when the process read the feed.

    """

    value: float | None
    origin: InputOrigin
    detail: str
    session: date | None = None
    fetched: float | None = None
    quality: DataQuality | None = None
    sessions_behind: int | None = None

    @property
    def from_feed(self) -> bool:
        """Whether the feed's own number prices this input."""
        return self.origin in FEED_ORIGINS


def origin_at(value: ResolvedValue, *, now: datetime) -> InputOrigin:
    """Return the origin of a spot or a lot's IV as of *now*.

    Not for the rate, which ages on the bond market's calendar.
    """
    behind = (
        None
        if value.session is None
        else chain_sessions_behind(value.session, now=now)
    )
    return aged_origin(value.origin, behind)


@dataclass(frozen=True)
class SeriesUse:
    """One feed series, as the book's prices use it.

    Attributes:
        name: ``"chain"`` or ``"rate"``.
        quality: The reading's grade; ``UNAVAILABLE`` when there is nothing
            at all.
        as_of: The observation date of the datum itself.
        fetched_at: When the process last retrieved it, for the cache.
        detail: One clause for a panel.
        sessions_behind: How many releasable sessions old, when read.

    """

    name: str
    quality: DataQuality
    as_of: datetime | None
    fetched_at: datetime | None
    detail: str
    sessions_behind: int | None = None


@dataclass(frozen=True)
class ResolvedInputs:  # pylint: disable=too-many-instance-attributes  # the resolution, stated
    """The book's effective inputs, each with its origin.

    Attributes:
        spot: The index level, or ``None``: nothing prices the book.
        risk_free_rate: The continuous rate, or ``None``.
        dividend_yield: The typed continuous yield (always typed).
        legs: Each recorded leg's IV by ``position_id``.
        readings: The quote behind each leg that was read: the one that
            priced it, else the newest one.
        series: What the chain and rate are, for provenance.
        priced_session: The close the index level and quotes are from.
        rate_session: The observation date of the rate.
        feed_down_after_sessions: The policy limit, or ``None`` without a
            policy.
        error: Why resolving failed, or ``None``.
        resolved_at: When the process read the feed.
        surface_error: Why the candidate surface could not be built from the
            chain (candidates are then unmeasured), or ``None``. Set by
            ``ProgramState`` after resolving.

    """

    spot: ResolvedValue | None
    risk_free_rate: ResolvedValue | None
    dividend_yield: float
    legs: Mapping[str, ResolvedValue]
    readings: Mapping[str, ChainReading]
    series: tuple[SeriesUse, ...]
    priced_session: date | None
    rate_session: date | None
    feed_down_after_sessions: int | None
    error: str | None
    resolved_at: datetime
    surface_error: str | None = None

    @property
    def priced(self) -> bool:
        """Whether the book can be priced at all."""
        return self.spot is not None and self.risk_free_rate is not None

    @property
    def unmeasured_legs(self) -> frozenset[str]:
        """The ids of the recorded legs no price could be found for."""
        return frozenset(
            position_id
            for position_id, leg in self.legs.items()
            if leg.origin is InputOrigin.UNMEASURED
        )

    @classmethod
    def unpriced(
        cls,
        book: BookInputs,
        *,
        resolved_at: datetime,
        error: str | None,
        legs: Sequence[LegTerms] = (),
        feed_down_after_sessions: int | None = None,
    ) -> ResolvedInputs:
        """Say that nothing prices the book, and why."""
        return cls(
            spot=None,
            risk_free_rate=None,
            dividend_yield=book.dividend_yield,
            legs={
                leg.position_id: ResolvedValue(
                    None,
                    InputOrigin.UNMEASURED,
                    "the book is not priced",
                )
                for leg in legs
            },
            readings={},
            series=(),
            priced_session=None,
            rate_session=None,
            feed_down_after_sessions=feed_down_after_sessions,
            error=error,
            resolved_at=resolved_at,
        )


def sessions_behind(
    resolution: ResolvedInputs,
    *,
    now: datetime,
) -> int | None:
    """Return how many releasable sessions old the prices are at *now*.

    The older of the priced close and the rate, so a rate feed that stops
    while the chain keeps arriving is not hidden. ``None`` when neither has
    a date. Graded at *now*, not at ``resolved_at``: a process that is not
    restarted must not go on reporting its start-up age.
    """
    ages: list[int] = []
    if resolution.priced_session is not None:
        ages.append(chain_sessions_behind(resolution.priced_session, now=now))
    if resolution.rate_session is not None:
        ages.append(rate_sessions_behind(resolution.rate_session, now=now))
    return max(ages) if ages else None


def lagging_rate(resolution: ResolvedInputs, *, now: datetime) -> date | None:
    """Return the rate's observation date when the rate is the older input.

    ``None`` when the rate is no older than the priced close, so the age
    :func:`sessions_behind` reports is the close's, and ``None`` with no
    chain close to be older than.
    """
    rate = resolution.rate_session
    close = resolution.priced_session
    if rate is None or close is None:
        return None
    if rate_sessions_behind(rate, now=now) <= chain_sessions_behind(
        close,
        now=now,
    ):
        return None
    return rate


@dataclass(frozen=True)
class FeedAlarm:
    """The one freshness alarm: PRICING FEED DOWN.

    Attributes:
        priced: Whether anything is priced.
        sessions: How many sessions old the prices are, or ``None`` when
            nothing is priced or there is no chain close at all.
        session: The close the prices are from, if any.
        rate_session: The rate's observation date when it, not the close, is
            what is *sessions* old; else ``None``.
        limit: ``pricing_feed.feed_down_after_sessions``, which the sentence
            states so a reader knows what "down" is counted against (#663).

    """

    priced: bool
    sessions: int | None
    session: date | None
    rate_session: date | None = None
    limit: int | None = None

    @property
    def headline(self) -> str:
        """``PRICING FEED DOWN (n sessions)``, or what there is none of."""
        if not self.priced:
            return f"{FEED_DOWN_WORD} (not priced)"
        if self.sessions is None:
            return f"{FEED_DOWN_WORD} (no chain)"
        return f"{FEED_DOWN_WORD} ({format_sessions(self.sessions, old=True)})"

    @property
    def stale_mark(self) -> str | None:
        """What a verdict computed on these prices says beside itself."""
        if not self.priced:
            return None
        if self.sessions is None:
            return "with no chain close"
        what = "on prices" if self.rate_session is None else "on a rate"
        return f"{what} {format_sessions(self.sessions, old=True)}"

    @property
    def sentence(self) -> str:
        """The alarm in one sentence, for a header or a report."""
        if not self.priced:
            return (
                f"{FEED_DOWN_WORD}: nothing is priced. There is no spot or "
                "no rate from the feed or its history; run the refresh "
                "(docs/RUNBOOK.md §9)."
            )
        age = (
            None
            if self.sessions is None
            else format_sessions(self.sessions, old=True)
        )
        if self.sessions is None:
            cause = (
                "no option chain is cached or recorded; spot is your override"
            )
        elif self.rate_session is None:
            cause = (
                f"prices from the {format_date(self.session)} close, {age} "
                "(counted to the "
                "newest released close)"
            )
        else:
            cause = (
                f"the rate, observed {format_date(self.rate_session)}, "
                f"is {age} (counted to the newest published rate); spot "
                "and quotes are "
                f"from the {format_date(self.session)} close"
            )
        allows = (
            ""
            if self.limit is None
            else f" The policy allows {format_count(self.limit, 'session')}."
        )
        return (
            f"{FEED_DOWN_WORD}: {cause}.{allows} Run the refresh and "
            "restart the app (docs/RUNBOOK.md §9)."
        )


def feed_alarm(
    resolution: ResolvedInputs,
    *,
    now: datetime,
) -> FeedAlarm | None:
    """Return the feed alarm, or ``None``: the one rule (A3).

    It fires when, and only when, the prices are more than
    ``feed_down_after_sessions`` old at *now*, there is no chain close at
    all, or nothing is priced.
    """
    if not resolution.priced:
        return FeedAlarm(priced=False, sessions=None, session=None)
    if resolution.priced_session is None:
        # Only an override spot prices a book with no chain: no age to
        # grade, and nothing from the feed to be inside the limit.
        return FeedAlarm(
            priced=True,
            sessions=None,
            session=None,
            limit=resolution.feed_down_after_sessions,
        )
    behind = sessions_behind(resolution, now=now)
    limit = resolution.feed_down_after_sessions
    if behind is None or limit is None or behind <= limit:
        return None
    return FeedAlarm(
        priced=True,
        sessions=behind,
        session=resolution.priced_session,
        rate_session=lagging_rate(resolution, now=now),
        limit=limit,
    )


#: Origins whose volatility is read off a dated quote or fill, so it has an
#: age of its own beside the prices'.
_DATED_ORIGINS: Final = frozenset(
    {InputOrigin.FETCHED, InputOrigin.LAST_GOOD, InputOrigin.FILL},
)


def _dated_lots(
    resolution: ResolvedInputs,
    *,
    now: datetime,
) -> list[tuple[int, date, InputOrigin]]:
    """Each priced lot's quote or fill: its age at *now*, date and origin."""
    return [
        (
            chain_sessions_behind(value.session, now=now),
            value.session,
            value.origin,
        )
        for value in resolution.legs.values()
        if value.origin in _DATED_ORIGINS and value.session is not None
    ]


def oldest_quote_sessions(
    resolution: ResolvedInputs,
    *,
    now: datetime,
) -> int | None:
    """Return the age in sessions of the oldest quote or fill pricing a lot.

    ``None`` when no priced lot rests on a dated quote or fill.
    """
    ages = [age for age, _, _ in _dated_lots(resolution, now=now)]
    return max(ages) if ages else None


@dataclass(frozen=True)
class OldQuotes:
    """Lots priced on a quote or fill past the limit, among newer prices.

    A warning of its own, not the feed alarm: the prices around these lots
    are newer, so the feed is delivering. A thinly quoted contract can stay
    like this for weeks, and an alarm that stayed up for it would hide a
    real outage.

    Attributes:
        lots: How many.
        oldest_sessions: The oldest one's age in sessions.
        quotes: Whether any of them is priced on a quote.
        fills: Whether any is priced on its opening fill.
        limit: ``pricing_feed.feed_down_after_sessions``.

    """

    lots: int
    oldest_sessions: int
    quotes: bool
    fills: bool
    limit: int

    @property
    def _source(self) -> str:
        if self.quotes and self.fills:
            return "quotes or fills"
        if self.fills:
            return plural_phrase(self.lots, "its opening fill", "opening fills")
        return plural_phrase(self.lots, "a quote", "quotes")

    @property
    def _age(self) -> str:
        age = format_sessions(self.oldest_sessions, old=True)
        return plural_phrase(self.lots, age, f"up to {age}")

    @property
    def mark(self) -> str:
        """What a verdict says beside itself."""
        count = format_count(self.lots, "lot")
        return f"{count} on {self._source} {self._age}"

    @property
    def sentence(self) -> str:
        """The warning in one sentence, for a header or a report."""
        count = plural_phrase(
            self.lots,
            "{count} lot is",
            "{count} lots are",
        )
        return (
            f"{count} priced on {self._source} {self._age}, past the limit "
            f"of {format_count(self.limit, 'session')}. See Market data."
        )


def old_quotes(
    resolution: ResolvedInputs,
    *,
    now: datetime,
) -> OldQuotes | None:
    """Return the lots resting on an old quote or fill, or ``None``.

    A lot counts when its quote or fill is more than
    ``feed_down_after_sessions`` old at *now* **and** older than the close
    the other prices are from. A lot as old as that close is the feed's
    age, which :func:`feed_alarm` says.
    """
    limit = resolution.feed_down_after_sessions
    if not resolution.priced or limit is None:
        return None
    close = resolution.priced_session
    old = [
        (age, origin)
        for age, session, origin in _dated_lots(resolution, now=now)
        if age > limit and (close is None or session < close)
    ]
    if not old:
        return None
    return OldQuotes(
        lots=len(old),
        oldest_sessions=max(age for age, _ in old),
        quotes=any(origin is not InputOrigin.FILL for _, origin in old),
        fills=any(origin is InputOrigin.FILL for _, origin in old),
        limit=limit,
    )


def stale_verdict_mark(
    alarm: FeedAlarm | None,
    old: OldQuotes | None,
) -> str | None:
    """Return what a verdict says beside itself about its prices' age."""
    parts = [
        part
        for part in (
            None if alarm is None else alarm.stale_mark,
            None if old is None else old.mark,
        )
        if part is not None
    ]
    return "; ".join(parts) or None


def newer_cached_session(
    provider: MarketDataProvider,
    ips_config: IpsConfig | None,
    resolution: ResolvedInputs,
) -> date | None:
    """Return the chain session cached now, if it is later than the priced one.

    The app reads the feed once, at start, so a refresh that lands after the
    start is cached but not adopted until the next restart. This is the one
    question the pages and ``/health`` ask to say so. Never raises.

    Args:
        provider: The market-data provider.
        ips_config: The policy.
        resolution: What the process priced the book on.

    Returns:
        The newer session's date, or ``None``.

    """
    if ips_config is None:
        return None
    try:
        cached = provider.get_option_chain(ips_config.program.instrument)
    except MarketDataError:
        return None
    session = cached.value.session_date
    if resolution.priced_session is None or session > resolution.priced_session:
        return session
    return None


@dataclass(frozen=True)
class _Session:
    """One session's chain, from the cache or the history."""

    session: date
    snapshot: ChainSnapshot
    rate_pct: float | None
    source: Source
    fetched_at: datetime | None


def _sessions(feed: FeedInputs, program_date: date) -> list[_Session]:
    """Every session available on or before *program_date*, newest first.

    The cached chain wins over the history's rows for its own session: it
    lists the whole chain, where the history lists held and market points.
    """
    found: dict[date, _Session] = {}
    for record in feed.history:
        if record.session <= program_date:
            found[record.session] = _Session(
                session=record.session,
                snapshot=record.snapshot(),
                rate_pct=(
                    None if record.rate is None else record.rate.value_pct
                ),
                source=Source.CACHED,
                fetched_at=None,
            )
    chain = feed.chain
    if chain is not None and chain.value.session_date <= program_date:
        session = chain.value.session_date
        recorded = found.get(session)
        found[session] = _Session(
            session=session,
            snapshot=chain.value,
            rate_pct=None if recorded is None else recorded.rate_pct,
            source=chain.source,
            fetched_at=chain.fetched_at,
        )
    return [found[day] for day in sorted(found, reverse=True)]


def _age_origin(behind: int) -> InputOrigin:
    return aged_origin(InputOrigin.FETCHED, behind)


def _resolve_rate(
    policy: IpsPricingFeed,
    feed: FeedInputs,
    program_date: date,
    now: datetime,
) -> tuple[ResolvedValue | None, date | None, SeriesUse]:
    """Choose the rate: the newest observation, cached or recorded."""
    candidates: dict[date, tuple[float, Source, datetime | None]] = {}
    for record in feed.history:
        rate = record.rate
        if rate is None or rate.series != policy.rate_series:
            continue
        observed = rate.observed or record.session
        if observed <= program_date:
            candidates.setdefault(
                observed,
                (rate.value_pct, Source.CACHED, None),
            )
    cached = feed.rate
    if cached is not None and cached.as_of is not None:
        observed = cached.as_of.date()
        if observed <= program_date:
            candidates[observed] = (
                cached.value,
                cached.source,
                cached.fetched_at,
            )
    if not candidates:
        return (
            None,
            None,
            SeriesUse(
                "rate",
                DataQuality.UNAVAILABLE,
                None,
                None,
                f"no {policy.rate_series} observation cached or recorded",
            ),
        )
    observed = max(candidates)
    value_pct, source, fetched_at = candidates[observed]
    behind = rate_sessions_behind(observed, now=now)
    detail = f"FRED {policy.rate_series}, {format_date(observed)}"
    return (
        ResolvedValue(
            cmt_to_continuous(value_pct),
            _age_origin(behind),
            detail,
            session=observed,
            quality=data_quality_of(source),
            sessions_behind=behind,
        ),
        observed,
        SeriesUse(
            "rate",
            data_quality_of(source),
            datetime.combine(observed, datetime.min.time(), tzinfo=UTC),
            fetched_at,
            detail,
            sessions_behind=behind,
        ),
    )


def _chain_series(sessions: Sequence[_Session], now: datetime) -> SeriesUse:
    if not sessions:
        return SeriesUse(
            "chain",
            DataQuality.UNAVAILABLE,
            None,
            None,
            "no option chain cached or recorded",
        )
    newest = sessions[0]
    behind = chain_sessions_behind(newest.session, now=now)
    return SeriesUse(
        "chain",
        data_quality_of(newest.source),
        newest.snapshot.session_close,
        newest.fetched_at,
        f"{format_date(newest.session)} session",
        sessions_behind=behind,
    )


def _resolve_spot(
    book: BookInputs,
    sessions: Sequence[_Session],
    now: datetime,
) -> ResolvedValue | None:
    """Choose spot: your override, else the newest session's index level."""
    newest = sessions[0] if sessions else None
    pin = book.spot_override
    if pin is not None:
        return ResolvedValue(
            pin.value,
            InputOrigin.OVERRIDE,
            f"your override, set {format_date(pin.set_at)}",
            session=None if newest is None else newest.session,
            fetched=None if newest is None else newest.snapshot.spot,
        )
    if newest is None:
        return None
    behind = chain_sessions_behind(newest.session, now=now)
    return ResolvedValue(
        newest.snapshot.spot,
        _age_origin(behind),
        f"chain index level, {format_date(newest.session)} close",
        session=newest.session,
        quality=data_quality_of(newest.source),
        sessions_behind=behind,
    )


@dataclass(frozen=True)
class _LegSearch:
    """What the ladder knows when it prices one leg."""

    sessions: Sequence[_Session]
    risk_free_rate: float
    dividend_yield: float
    policy: IpsPricingFeed
    now: datetime

    def rate_at(self, index: int) -> float:
        """Return the rate to solve session *index* at.

        The newest session is solved at the rate the book is priced on, so
        its mid reprices exactly; an earlier one at its own recorded rate.
        """
        recorded = self.sessions[index].rate_pct
        if index == 0 or recorded is None:
            return self.risk_free_rate
        return cmt_to_continuous(recorded)

    def read(self, leg: LegTerms, label: str, index: int) -> ChainReading:
        """Read *leg* off session *index*, solved at that session's rate."""
        return read_contract(
            self.sessions[index].snapshot,
            label=label,
            expiry=leg.expiry,
            option_type=leg.option_type,
            strike=leg.strike,
            risk_free_rate=self.rate_at(index),
            dividend_yield=self.dividend_yield,
            max_spread_pct=self.policy.max_spread_pct,
            stale_after_sessions=self.policy.feed_down_after_sessions,
            now=self.now,
        )


def _quoted_iv(
    leg: LegTerms,
    label: str,
    search: _LegSearch,
) -> tuple[ResolvedValue | None, ChainReading | None]:
    """Return the newest usable quote's IV, and the quote to show.

    The reading shown is the one that priced; when nothing priced, the
    newest session's (which says why).
    """
    newest: ChainReading | None = None
    for index, held in enumerate(search.sessions):
        reading = search.read(leg, label, index)
        if newest is None:
            newest = reading
        if reading.usable and reading.solved_iv is not None:
            behind = chain_sessions_behind(held.session, now=search.now)
            return (
                ResolvedValue(
                    reading.solved_iv,
                    _age_origin(behind),
                    f"solved from the {format_date(held.session)} close mid",
                    session=held.session,
                    quality=data_quality_of(held.source),
                    sessions_behind=behind,
                ),
                reading,
            )
    return None, newest


def _fill_iv(
    leg: LegTerms,
    fill: OpeningFill | None,
    search: _LegSearch,
    spot: float,
) -> ResolvedValue | None:
    """Return the IV solved from the lot's own opening fill, or ``None``.

    At the trade session's index level and rate when they are recorded, else
    at the ones the book is priced on.
    """
    if fill is None:
        return None
    at_trade = next(
        (
            (index, held)
            for index, held in enumerate(search.sessions)
            if held.session == fill.session
        ),
        None,
    )
    solved = solve_implied_vol(
        price=fill.price_per_share,
        strike=leg.strike,
        expiry=leg.expiry,
        option_type=leg.option_type,
        spot=spot if at_trade is None else at_trade[1].snapshot.spot,
        risk_free_rate=(
            search.risk_free_rate
            if at_trade is None
            else search.rate_at(at_trade[0])
        ),
        dividend_yield=search.dividend_yield,
        valuation_date=fill.session,
    )
    if solved is None:
        return None
    return ResolvedValue(
        solved,
        InputOrigin.FILL,
        f"from your fill, {format_date(fill.session)}",
        session=fill.session,
    )


def _why_unmeasured(
    reading: ChainReading | None,
    fill: OpeningFill | None,
) -> str:
    if reading is None:
        quote = "no option chain cached or recorded"
    else:
        quote = describe_flags(reading.flags) or "no usable quote"
    fill_note = (
        "no opening fill is recorded"
        if fill is None
        else "its fill price has no implied volatility"
    )
    return f"{NOT_MEASURED}: {quote}, and {fill_note}"


def _resolve_leg(  # pylint: disable=too-many-arguments
    leg: LegTerms,
    label: str,
    book: BookInputs,
    fill: OpeningFill | None,
    search: _LegSearch,
    *,
    spot: float,
    program_date: date,
) -> tuple[ResolvedValue, ChainReading | None]:
    """Walk one held option down its ladder."""
    quoted, reading = _quoted_iv(leg, label, search)
    pin = book.leg_overrides.get(leg.position_id)
    if pin is not None:
        return (
            ResolvedValue(
                pin.value,
                InputOrigin.OVERRIDE,
                f"your override, set {format_date(pin.set_at)}",
                session=None if quoted is None else quoted.session,
                fetched=None if quoted is None else quoted.value,
            ),
            reading,
        )
    if leg.expiry <= program_date:
        return (
            ResolvedValue(
                _EXPIRED_NOMINAL_VOL,
                InputOrigin.EXPIRED,
                "expired: priced at intrinsic value",
            ),
            reading,
        )
    if quoted is not None:
        return quoted, reading
    from_fill = _fill_iv(leg, fill, search, spot)
    if from_fill is not None:
        return from_fill, reading
    return (
        ResolvedValue(
            None,
            InputOrigin.UNMEASURED,
            _why_unmeasured(reading, fill),
        ),
        reading,
    )


def resolve_pricing_inputs(  # pylint: disable=too-many-arguments,too-many-locals
    *,
    book: BookInputs,
    legs: Sequence[LegTerms],
    fills: Mapping[str, OpeningFill],
    policy: IpsPricingFeed | None,
    feed: FeedInputs,
    program_date: date,
    resolved_at: datetime,
) -> ResolvedInputs:
    """Choose every pricing input's effective value and its origin.

    Pure. The order is fixed (rate, yield, spot, then each IV) because an IV
    and the rate and yield it was solved with are a pair.

    Args:
        book: The typed dividend yield and the pins.
        legs: Every recorded leg's contract, in book order.
        fills: Each lot's opening fill, by ``position_id``, from the
            position history.
        policy: ``ips.yaml``'s ``pricing_feed`` section, or ``None`` when no
            policy loaded (nothing can then be priced).
        feed: The feed as read once at start (:func:`read_feed`).
        program_date: The program's trading date, for expiry.
        resolved_at: When the feed was read (aware).

    Returns:
        The resolution.

    """
    if policy is None:
        return ResolvedInputs.unpriced(
            book,
            resolved_at=resolved_at,
            error="no ips.yaml is loaded, so there is no pricing policy",
            legs=legs,
        )
    rate, rate_session, rate_use = _resolve_rate(
        policy,
        feed,
        program_date,
        resolved_at,
    )
    sessions = _sessions(feed, program_date)
    spot = _resolve_spot(book, sessions, resolved_at)
    series = (_chain_series(sessions, resolved_at), rate_use)
    if spot is None or rate is None or spot.value is None or rate.value is None:
        unpriced = ResolvedInputs.unpriced(
            book,
            resolved_at=resolved_at,
            error=None,
            legs=legs,
            feed_down_after_sessions=policy.feed_down_after_sessions,
        )
        return replace(
            unpriced,
            spot=spot,
            risk_free_rate=rate,
            series=series,
            priced_session=sessions[0].session if sessions else None,
            rate_session=rate_session,
        )

    search = _LegSearch(
        sessions=sessions,
        risk_free_rate=rate.value,
        dividend_yield=book.dividend_yield,
        policy=policy,
        now=resolved_at,
    )
    resolved_legs: dict[str, ResolvedValue] = {}
    readings: dict[str, ChainReading] = {}
    for number, leg in enumerate(legs, start=1):
        value, reading = _resolve_leg(
            leg,
            f"L{number}",
            book,
            fills.get(leg.position_id),
            search,
            spot=spot.value,
            program_date=program_date,
        )
        resolved_legs[leg.position_id] = value
        if reading is not None:
            readings[leg.position_id] = reading

    return ResolvedInputs(
        spot=spot,
        risk_free_rate=rate,
        dividend_yield=book.dividend_yield,
        legs=resolved_legs,
        readings=readings,
        series=series,
        priced_session=sessions[0].session if sessions else None,
        rate_session=rate_session,
        feed_down_after_sessions=policy.feed_down_after_sessions,
        error=None,
        resolved_at=resolved_at,
    )


def resolve_safely(  # pylint: disable=too-many-arguments
    *,
    book: BookInputs,
    legs: Sequence[LegTerms],
    fills: Mapping[str, OpeningFill],
    policy: IpsPricingFeed | None,
    feed: FeedInputs,
    program_date: date,
    resolved_at: datetime,
) -> tuple[ResolvedInputs, Exception | None]:
    """Resolve; on a fault, retry on the recorded history. Never raises.

    A fault in resolving (a bug, not a missing feed) is retried on the
    history alone, without the cache; if that faults too, the book is not
    priced and says why. There is no typed value to fall back on.

    Returns:
        The resolution, carrying ``error`` when anything faulted, and the
        exception of the first fault for the caller's log, or ``None``.

    """
    kwargs = {
        "book": book,
        "legs": legs,
        "fills": fills,
        "policy": policy,
        "program_date": program_date,
        "resolved_at": resolved_at,
    }
    try:
        return resolve_pricing_inputs(feed=feed, **kwargs), None  # type: ignore[arg-type]
    except Exception as exc:  # pylint: disable=broad-exception-caught  # contained: the caller logs it and every surface states it
        fault = exc
    reason = f"{type(fault).__name__}: {fault}"
    try:
        retried = resolve_pricing_inputs(
            feed=FeedInputs(history=feed.history),
            **kwargs,  # type: ignore[arg-type]
        )
    except Exception:  # pylint: disable=broad-exception-caught  # contained: reported as unpriced
        return (
            ResolvedInputs.unpriced(
                book,
                resolved_at=resolved_at,
                error=reason,
                legs=legs,
                feed_down_after_sessions=(
                    None if policy is None else policy.feed_down_after_sessions
                ),
            ),
            fault,
        )
    return (
        replace(
            retried,
            error=f"{reason}; priced from the recorded history alone",
        ),
        fault,
    )
