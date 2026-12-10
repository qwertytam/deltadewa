"""What the book is priced on, and how old it is: one channel (A3).

Since 9c.3 the feed prices spot, the rate and every held option, so there is
one freshness question, "how many sessions old are the prices?", with one
alarm (:func:`~deltadewa.analysis.pricing_resolution.feed_alarm`): PRICING
FEED DOWN, when and only when the priced close is more than
``pricing_feed.feed_down_after_sessions`` old, there is no chain close at
all, or nothing is priced. It
replaces #398's two-channel rule, which graded a hand-entered channel that no
longer exists.

Two neighbouring cases are stated but never raise that alarm:

- the market-environment readings (VIX, the term structure, SKEW) past their
  TTL: they feed the timing verdict, which already withholds itself on bad
  data, not the prices;
- the dividend yield's confirmation age and any active override: review
  items, not data quality;
- a lot on a quote or fill past the limit while the other prices are newer:
  warned, and marked beside the verdicts (:func:`~deltadewa.analysis.
  pricing_resolution.old_quotes`).

**Ages are computed when they are shown.** The app reads the feed once, at
start; a process that is not restarted after a refresh fails must still
report its prices growing older, so everything here takes the instant it is
asked at. :func:`build_provenance_ledger` is built per request and never
raises: every field it reads is a plain attribute, with no provider call.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.market_environment import DataQuality
from deltadewa.analysis.pricing_resolution import (
    FeedAlarm,
    InputOrigin,
    OldQuotes,
    SeriesUse,
    feed_alarm,
    lagging_rate,
    old_quotes,
    sessions_behind,
)
from deltadewa.analysis.vocabulary import say
from deltadewa.formatters.values import (
    format_date,
    format_days,
    format_index,
    format_pct,
    format_sessions,
)

if TYPE_CHECKING:
    from deltadewa.analysis.market_environment import MarketEnvironment
    from deltadewa.analysis.pricing_resolution import ResolvedInputs
    from deltadewa.ips_config import IpsReview
    from deltadewa.portfolio.book_record import BookRecord, Override

__all__ = [
    "SERIES_WORDS",
    "STALE_OR_WORSE",
    "DividendReview",
    "OverrideNote",
    "ProvenanceLedger",
    "build_provenance_ledger",
]

#: Market-environment grades that are worth stating beside the prices.
STALE_OR_WORSE: Final[frozenset[DataQuality]] = frozenset(
    {DataQuality.STALE, DataQuality.STATIC, DataQuality.UNAVAILABLE},
)


def _age_days(as_of: date, stamp: datetime) -> int:
    """Whole calendar days from *stamp* to *as_of*, never negative.

    Calendar-date subtraction, the discipline ``clock.days_between``
    applies. A stamp "in the future" has no honest negative age.
    """
    return max((as_of - stamp.date()).days, 0)


@dataclass(frozen=True)
class OverrideNote:
    """One active override, for the lists that must not let it be forgotten.

    Attributes:
        key: ``"book.spot"`` or ``"leg.<position_id>.iv"``.
        label: Human-readable name.
        value: Your pinned value.
        fetched: What the feed says, when it says anything.
        set_at: When you pinned it.
        reason: Why you pinned it.
        age_days: Whole days since then.
        unreviewed_days: Whole days since it was pinned or a review last
            kept it, whichever is later.
        max_age_days: How long it may go without either.

    """

    key: str
    label: str
    value: float
    fetched: float | None
    set_at: datetime
    reason: str
    age_days: int
    unreviewed_days: int
    max_age_days: int

    @property
    def due(self) -> bool:
        """Whether it has stood too long without a review keeping it."""
        return self.unreviewed_days > self.max_age_days

    def show(self, value: float | None) -> str:
        """Format one of this override's figures: an index level or an IV."""
        if value is None:
            return "—"
        if self.key == "book.spot":
            return format_index(value, places=2)
        return format_pct(value * 100, of=None, places=2)

    @property
    def _kept_words(self) -> str:
        if self.unreviewed_days >= self.age_days:
            return ""
        return f", kept at a review {format_days(self.unreviewed_days)} ago"

    @property
    def _feed_words(self) -> str:
        if self.fetched is None:
            return "the feed has no figure"
        return f"the feed says {self.show(self.fetched)}"

    @property
    def _why_words(self) -> str:
        return self.reason.rstrip(".")

    def sentence(self) -> str:
        """Say what is pinned, how old it is, the feed's figure and why."""
        return (
            f"Override active: {self.label} is your "
            f"{self.show(self.value)}, set {format_days(self.age_days)} ago"
            f"{self._kept_words}; {self._feed_words}. "
            f"Reason given: {self._why_words}."
        )

    def row_words(self) -> str:
        """Say it in the input's own table row, beside the pinned value."""
        return (
            f"Override, set {format_days(self.age_days)} ago; "
            f"{self._feed_words}; "
            f"reason given: {self._why_words}"
        )


@dataclass(frozen=True)
class DividendReview:
    """The typed dividend yield and whether it is due for confirmation.

    Attributes:
        value: The yield, as a fraction.
        confirmed_at: When it was last confirmed, or ``None`` if never.
        age_days: Whole days since then, or ``None``.
        max_age_days: ``review.dividend_yield_max_age_days``.

    """

    value: float
    confirmed_at: datetime | None
    age_days: int | None
    max_age_days: int
    interval_days: int

    @property
    def due(self) -> bool:
        """Whether it was never confirmed or is older than the policy."""
        return self.age_days is None or self.age_days > self.max_age_days

    @property
    def coming_due(self) -> bool:
        """Whether it is a review interval old but not yet overdue."""
        return (
            not self.due
            and self.age_days is not None
            and self.age_days >= self.interval_days
        )

    @property
    def detail(self) -> str:
        """The dividend's confirmation in one clause."""
        if self.confirmed_at is None:
            return "never confirmed"
        clause = f"confirmed {format_date(self.confirmed_at)}"
        if self.due:
            every = format_days(self.max_age_days)
            return f"{clause}, due for review (every {every})"
        return clause


@dataclass(frozen=True)
class ProvenanceLedger:  # pylint: disable=too-many-instance-attributes  # one field per fact shown
    """What the book is priced on and how old, with what else needs saying.

    Attributes:
        market_data_quality: The market-environment readings' grade.
        market_data_as_of: Their observation date.
        market_data_fetched_at: When they were fetched.
        oldest_series: The oldest of those series.
        series: The chain and rate the prices come from.
        priced: Whether the book is priced at all.
        priced_session: The close the prices are from.
        priced_at: When the process read the feed.
        sessions_behind: How old the prices are now, in sessions.
        feed_down_after_sessions: The policy limit.
        alarm: PRICING FEED DOWN, or ``None``.
        lagging_rate: The rate's observation date when its age is what
            ``sessions_behind`` reports, else ``None``.
        old_quotes: The lots on a quote or fill past the limit while the
            other prices are newer, or ``None``.
        overrides: Every active override.
        dividend: The dividend yield's confirmation.
        unmeasured: One line per lot nothing prices, which every total
            leaves out.
        faults: A resolver or candidate-surface fault, in words.
        notes: One line per lot priced from its fill or a last good quote.

    """

    market_data_quality: DataQuality
    market_data_as_of: datetime | None
    market_data_fetched_at: datetime | None
    oldest_series: str | None
    series: tuple[SeriesUse, ...]
    priced: bool
    priced_session: date | None
    priced_at: datetime | None
    sessions_behind: int | None
    feed_down_after_sessions: int | None
    alarm: FeedAlarm | None
    lagging_rate: date | None = None
    old_quotes: OldQuotes | None = None
    overrides: tuple[OverrideNote, ...] = ()
    dividend: DividendReview | None = None
    unmeasured: tuple[str, ...] = ()
    faults: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def freshness_sentence(self) -> str:
        """The one line every surface opens with: what prices the book."""
        if self.alarm is not None:
            return self.alarm.sentence
        sentence = f"Prices from the {format_date(self.priced_session)} close"
        if self.sessions_behind:
            age = format_sessions(self.sessions_behind, old=True)
            sentence += (
                f" ({age})"
                if self.lagging_rate is None
                else (
                    f"; the rate, observed {format_date(self.lagging_rate)}, "
                    f"is {age}"
                )
            )
        return sentence + "."

    @property
    def market_readings_note(self) -> str | None:
        """Say the market readings are stale, or ``None`` when they are not."""
        if self.market_data_quality not in STALE_OR_WORSE:
            return None
        note = (
            "Market readings (VIX, term structure, SKEW) are "
            f"{say(self.market_data_quality)}"
        )
        if self.oldest_series is not None:
            oldest = SERIES_WORDS.get(self.oldest_series, self.oldest_series)
            note += f" (the oldest is the {oldest})"
        return note + "; they do not price the book."


#: What a reader calls each market reading, by the key the environment
#: stores it under.
SERIES_WORDS: Final = {
    "vix": "VIX",
    "vix_term_structure": "VIX term structure",
    "skew_index": "SKEW index",
    "skew_percentile": "SKEW percentile",
}


def _unreviewed_days(as_of: date, pin: Override) -> int:
    """Whole days since a pin was set or last kept by a review."""
    stamps = [pin.set_at, pin.reviewed_at]
    return _age_days(as_of, max(s for s in stamps if s is not None))


def _override_notes(
    resolution: ResolvedInputs,
    record: BookRecord,
    as_of: date,
    *,
    max_age_days: int,
) -> tuple[OverrideNote, ...]:
    """List every pin above the feed, with the feed's own figure beside it.

    Read from the saved book, not the resolution, so an override on a book
    that is not priced is still listed.
    """
    notes: list[OverrideNote] = []
    pin = record.spot_override
    if pin is not None:
        spot = resolution.spot
        notes.append(
            OverrideNote(
                key="book.spot",
                label="Spot",
                value=pin.value,
                fetched=None if spot is None else spot.fetched,
                set_at=pin.set_at,
                reason=pin.reason,
                age_days=_age_days(as_of, pin.set_at),
                unreviewed_days=_unreviewed_days(as_of, pin),
                max_age_days=max_age_days,
            ),
        )
    for leg in record.legs:
        pin = leg.volatility_override
        if pin is None:
            continue
        resolved = resolution.legs.get(leg.position_id)
        notes.append(
            OverrideNote(
                key=f"leg.{leg.position_id}.iv",
                label=f"{leg.label()} IV",
                value=pin.value,
                fetched=None if resolved is None else resolved.fetched,
                set_at=pin.set_at,
                reason=pin.reason,
                age_days=_age_days(as_of, pin.set_at),
                unreviewed_days=_unreviewed_days(as_of, pin),
                max_age_days=max_age_days,
            ),
        )
    return tuple(notes)


def _faults(resolution: ResolvedInputs) -> tuple[str, ...]:
    """Say, in words, any fault in resolving or in the candidate surface."""
    faults: list[str] = []
    if resolution.error is not None:
        faults.append(f"Pricing fault: {resolution.error}.")
    if resolution.surface_error is not None:
        faults.append(
            "Candidate options (the strike grid, sizing, the ladder composer "
            "and a roll's cost) are not priced: building the chain's surface "
            f"failed ({resolution.surface_error}).",
        )
    return tuple(faults)


def _lot_notes(
    resolution: ResolvedInputs,
    record: BookRecord,
    origins: tuple[InputOrigin, ...],
) -> tuple[str, ...]:
    """Say, per lot of one of *origins*, what prices it instead."""
    if not resolution.priced:
        return ()
    lines: list[str] = []
    for leg in record.legs:
        resolved = resolution.legs.get(leg.position_id)
        if resolved is not None and resolved.origin in origins:
            lines.append(f"{leg.label()}: {resolved.detail}.")
    return tuple(lines)


def build_provenance_ledger(
    environment: MarketEnvironment,
    record: BookRecord,
    review: IpsReview,
    *,
    resolution: ResolvedInputs,
    as_of: date,
    now: datetime,
) -> ProvenanceLedger:
    """Say what the book is priced on and how old it is, as of *now*.

    Args:
        environment: A pre-assessed ``MarketEnvironment``; this fetches
            nothing.
        record: The saved book: its dividend yield and overrides.
        review: ``ips_config.review``.
        resolution: What priced the book (``ProgramState.resolution``).
        as_of: The program's trading date, for the dividend's and
            overrides' ages.
        now: The instant the feed's age is graded at (aware). Pass the
            current instant: the age is never the start-up one.

    Returns:
        The ledger.

    """
    dividend = record.dividend_yield
    return ProvenanceLedger(
        market_data_quality=environment.data_quality,
        market_data_as_of=environment.as_of,
        market_data_fetched_at=environment.fetched_at,
        oldest_series=environment.oldest_series,
        series=resolution.series,
        priced=resolution.priced,
        priced_session=resolution.priced_session,
        priced_at=resolution.resolved_at,
        sessions_behind=sessions_behind(resolution, now=now),
        feed_down_after_sessions=resolution.feed_down_after_sessions,
        alarm=feed_alarm(resolution, now=now),
        lagging_rate=lagging_rate(resolution, now=now),
        old_quotes=old_quotes(resolution, now=now),
        overrides=_override_notes(
            resolution,
            record,
            as_of,
            max_age_days=review.override_max_age_days,
        ),
        dividend=DividendReview(
            value=dividend.value,
            confirmed_at=dividend.confirmed_at,
            age_days=(
                None
                if dividend.confirmed_at is None
                else _age_days(as_of, dividend.confirmed_at)
            ),
            max_age_days=review.dividend_yield_max_age_days,
            interval_days=review.interval_days,
        ),
        unmeasured=_lot_notes(resolution, record, (InputOrigin.UNMEASURED,)),
        faults=_faults(resolution),
        notes=_lot_notes(
            resolution,
            record,
            (InputOrigin.FILL, InputOrigin.LAST_GOOD),
        ),
    )
