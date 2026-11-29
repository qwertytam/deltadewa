"""The provenance ledger: one worst-of grade over every pricing input.

Batch 3d / #367. ``build_chrome`` (``app/chrome.py``) and the weekly digest
have graded only ``MarketEnvironment.data_quality`` — the six *fetched*
market readings (VIX, term structure, SKEW). Four inputs a book is
actually **priced** on are hand-entered and never fetched at all: spot,
the risk-free rate, the dividend yield (book-level,
``deltadewa.portfolio.stamps.MarketParameterStamps``), and per-leg
implied volatility (``OptionPosition.volatility_as_of``). None of them
have a feed to grade staleness against, so "stale" here means "unconfirmed
for longer than the review cadence ``ips_config.IpsPricingInputs``
sets" — a policy judgment, not a market fact.

This module builds one ``ProvenanceLedger`` covering both kinds of input
side by side, so a single worst-of can drive the banner and the digest
gate (#367's acceptance) while ``/health`` can still show fetched market
data and hand-entered pricing inputs as two separate, never-merged
objects (#368) — a stale hand-entered rate must never make ``/health``
claim the *market data feed itself* is stale.

``Freshness`` is deliberately a different vocabulary from ``DataQuality``:
a hand-entered input was never "cached" or "live" in the fetched sense,
and an input that has *never* been confirmed (``UNKNOWN``) is a strictly
worse — not merely different — condition than one confirmed long ago
(``AGING``), which is itself worse than one with no confirmation date
because the channel was never fetched at all in a way that makes an
age meaningful (that last case does not occur for hand-entered inputs;
see ``InputProvenance`` on ``MISSING``). ``ProvenanceLedger.combined_quality``
maps the overall worst grade back onto ``DataQuality`` so the digest's
existing ``_STALE_OR_WORSE`` gate needs no new grade string — see that
property for the (deliberate, lossy) mapping. ``/health`` is the one
consumer that deliberately refuses it (#393): collapsing both channels
would make a spot stamp one day past its cadence indistinguishable from
a dead feed, so the endpoint grades each channel on its own cut instead
— see ``app/health_checks.py``'s module docstring.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.market_environment import DataQuality, worst_quality
from deltadewa.analysis.pricing_resolution import InputOrigin, SeriesUse

if TYPE_CHECKING:
    from collections.abc import Collection
    from datetime import date

    from deltadewa.analysis.market_environment import MarketEnvironment
    from deltadewa.analysis.pricing_resolution import (
        ResolvedInputs,
        ResolvedValue,
    )
    from deltadewa.ips_config import IpsPricingInputs
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.portfolio.position import OptionPosition


class InputKind(StrEnum):
    """Whether an input is fetched from a provider or hand-entered."""

    FETCHED = "FETCHED"
    """Comes from a ``MarketDataProvider`` — graded via ``DataQuality``."""
    HAND_ENTERED = "HAND_ENTERED"
    """Typed by an operator — graded via a review-age policy instead."""


class Freshness(StrEnum):
    """How trustworthy a single provenance entry currently is.

    Ordered ``FRESH < AGING < UNKNOWN < MISSING``. ``UNKNOWN`` outranks
    ``AGING`` deliberately: an aging input's damage is bounded (you know
    it is, say, 40 days stale), while an unconfirmed one's is not — it
    could be five minutes old or five years old, and nothing here can
    tell the difference.
    """

    FRESH = "FRESH"
    """Fetched within its TTL, or hand-entered and confirmed recently."""
    AGING = "AGING"
    """Fetched past its TTL (cache-served), or confirmed but overdue."""
    UNKNOWN = "UNKNOWN"
    """Synthetic fetch, or a hand-entered input never explicitly confirmed."""
    MISSING = "MISSING"
    """A fetched channel with no cached reading at all. Hand-entered inputs
    never take this grade — a book always carries *some* value for spot,
    rate, dividend yield, and per-leg IV; only its confirmation age can be
    unknown, which is ``UNKNOWN`` above, a distinct and lesser condition."""


_FRESHNESS_SEVERITY: Final[dict[Freshness, int]] = {
    Freshness.FRESH: 0,
    Freshness.AGING: 1,
    Freshness.UNKNOWN: 2,
    Freshness.MISSING: 3,
}

# How a FETCHED entry's own DataQuality maps onto the shared Freshness
# scale. Monotonic with _SOURCE_SEVERITY in marketdata._observation, so
# comparing a FETCHED entry against a HAND_ENTERED one on Freshness alone
# is meaningful.
_QUALITY_TO_FRESHNESS: Final[dict[DataQuality, Freshness]] = {
    DataQuality.LIVE: Freshness.FRESH,
    DataQuality.CACHED: Freshness.FRESH,
    DataQuality.STALE: Freshness.AGING,
    DataQuality.STATIC: Freshness.UNKNOWN,
    DataQuality.UNAVAILABLE: Freshness.MISSING,
}

# The reverse mapping, for HAND_ENTERED entries only (a FETCHED entry's
# own .quality is used verbatim instead — see combined_quality). A
# deliberate, lossy re-use of DataQuality's existing vocabulary rather
# than a new grade string, so the digest's _STALE_OR_WORSE gate and
# /health's consumers need no changes to recognize a stale hand-entered
# input. No FRESH entry here: a HAND_ENTERED entry that is the ledger's
# worst *and* FRESH means nothing anywhere is worse than fine, so
# combined_quality falls back to the fetched market data's own quality.
_FRESHNESS_TO_QUALITY: Final[dict[Freshness, DataQuality]] = {
    Freshness.AGING: DataQuality.STALE,
    Freshness.UNKNOWN: DataQuality.STATIC,
    Freshness.MISSING: DataQuality.UNAVAILABLE,
}


@dataclass(frozen=True)
class InputProvenance:
    """One graded pricing input — fetched or hand-entered.

    Attributes:
        key: Stable identifier (e.g. ``"book.spot"``,
            ``"leg.<position_id>.iv"``, ``"market_data"``).
        label: Human-readable name for the panel/banner.
        kind: Whether this is fetched or hand-entered.
        freshness: The graded freshness.
        as_of: When this value was last confirmed (hand-entered) or
            observed (fetched). ``None`` iff never confirmed/unavailable.
        age_days: Whole calendar days between ``as_of`` and the ledger's
            ``as_of`` (see ``build_provenance_ledger``). ``None`` iff
            ``as_of`` is ``None``.
        max_age_days: The policy age this was graded against.
            ``None`` for ``FETCHED`` entries, which have no such policy.
        quality: The underlying ``DataQuality``, ``FETCHED`` entries only.
        detail: A one-clause human explanation of the grade.
        origin: Where a typed input's value came from when the feed is
            adopted (``OVERRIDE`` or ``FALLBACK``), else ``None``.
        sessions_behind: For a pricing-feed series, how many sessions behind
            the newest releasable one it is: what it is graded on, where
            ``age_days`` is only the calendar distance. ``None`` otherwise.
        max_sessions_behind: The policy limit for it, or ``None``.

    """

    key: str
    label: str
    kind: InputKind
    freshness: Freshness
    as_of: datetime | None
    age_days: int | None
    max_age_days: int | None
    quality: DataQuality | None
    detail: str
    origin: str | None = None
    sessions_behind: int | None = None
    max_sessions_behind: int | None = None


@dataclass(frozen=True)
class OverrideNote:
    """One active override, for the lists that must not let it be forgotten.

    Attributes:
        key: ``"book.spot"`` or ``"leg.<position_id>.iv"``.
        label: Human-readable name.
        value: Your pinned value.
        fetched: What the feed says today, when it says anything.
        stamp: When you last confirmed your value.
        age_days: Whole days since *stamp*, or ``None`` if never stamped.

    """

    key: str
    label: str
    value: float
    fetched: float | None
    stamp: datetime | None
    age_days: int | None

    def show(self, value: float | None) -> str:
        """Format one of this override's figures: an index level or an IV."""
        if value is None:
            return "—"
        if self.key == "book.spot":
            return f"{value:,.2f}"
        return f"{value:.2%}"

    def sentence(self) -> str:
        """Say what is pinned, how old it is, and what the feed says now."""
        confirmed = (
            f"confirmed {self.age_days}d ago"
            if self.age_days is not None
            else "never confirmed"
        )
        feed = (
            f"the feed says {self.show(self.fetched)} today"
            if self.fetched is not None
            else "the feed has no figure today"
        )
        return (
            f"Override: {self.label} is your {self.show(self.value)} "
            f"({confirmed}); {feed}."
        )


@dataclass(frozen=True)
class ProvenanceLedger:
    """One worst-of view over every pricing input, fetched and hand-entered.

    ``entries`` is what the banner and the provenance panel iterate;
    ``market_data_*``/``oldest_series`` are carried as separate top-level
    fields (rather than requiring a consumer to filter ``entries`` for
    the ``"market_data"`` key) specifically so ``/health`` can render a
    ``market_data`` object and a ``pricing_inputs`` object as two never-
    merged siblings (#368) — a stale hand-entered rate must not make
    ``/health`` say the *fetched market data* is stale.
    """

    entries: tuple[InputProvenance, ...]
    market_data_as_of: datetime | None
    market_data_fetched_at: datetime | None
    market_data_quality: DataQuality
    oldest_series: str | None
    overrides: tuple[OverrideNote, ...] = ()
    """Every pin above the feed, with its age and the feed's own figure (D7)."""
    input_notes: tuple[str, ...] = ()
    """Plain lines: inputs in fallback, a resolver fault. Never graded."""
    priced_at: datetime | None = None
    """When the process read the prices; ``None`` unless a feed is adopted."""
    priced_session: date | None = None
    """The chain session those prices are from, if any."""
    flat_iv_note: str | None = None
    """A nudge, not a grade: set when every leg carries one IV (N7).

    Deliberately outside ``entries``/``worst``/``needs_banner`` — it says
    nothing about how *old* an input is, so it must not move the banner,
    ``/health`` or the digest's alarm. Rendered by the provenance panel
    only. See ``flat_iv_nudge``.
    """

    @property
    def worst(self) -> InputProvenance | None:
        """The single least-trustworthy entry, or ``None`` if empty."""
        if not self.entries:
            return None
        return max(
            self.entries,
            key=lambda entry: _FRESHNESS_SEVERITY[entry.freshness],
        )

    @property
    def needs_banner(self) -> bool:
        """Whether an unmissable banner (not just the quiet stamp) is due.

        Only when the worst entry is not ``FRESH`` — a healthy fetched
        pipeline that happens to include one lagged-but-CACHED series
        (VIX's normal FRED lag, #368) must not mount a banner, or every
        addition #367 makes to what gets graded would make the banner
        permanently on, and operators would stop reading it.
        """
        worst = self.worst
        return worst is not None and worst.freshness is not Freshness.FRESH

    @property
    def combined_quality(self) -> DataQuality:
        """The ledger's worst entry, re-expressed as a ``DataQuality``.

        This is what the digest's existing ``_STALE_OR_WORSE`` gate and
        ``/health``'s vocabulary read — a deliberate, lossy trade so
        neither needs a new grade string. A ``FETCHED`` worst entry's own
        ``quality`` is used verbatim (preserving the ``LIVE``/``CACHED``
        distinction ``Freshness`` collapses); a ``HAND_ENTERED`` worst
        entry maps through ``_FRESHNESS_TO_QUALITY``, falling back to the
        fetched market data's own quality when the worst entry is
        ``FRESH`` (nothing anywhere is worse than fine).
        """
        worst = self.worst
        if worst is None:
            return self.market_data_quality
        if worst.quality is not None:
            return worst.quality
        return _FRESHNESS_TO_QUALITY.get(
            worst.freshness,
            self.market_data_quality,
        )

    def by_kind(self, kind: InputKind) -> tuple[InputProvenance, ...]:
        """Return only the entries of the given *kind*."""
        return tuple(entry for entry in self.entries if entry.kind is kind)

    def worst_of(self, kind: InputKind) -> InputProvenance | None:
        """Return the worst entry restricted to one *kind*, or ``None`` if none.

        For ``/health``'s ``pricing_inputs`` object (#368), which must
        report the worst *hand-entered* input on its own — never the
        ledger's overall worst, which could be the fetched market-data
        channel instead. Merging the two here would make a stale
        hand-entered rate read as "the market data feed is stale," the
        same confusion #368 exists to remove, just moved to a new field.
        """
        entries = self.by_kind(kind)
        if not entries:
            return None
        return max(
            entries,
            key=lambda entry: _FRESHNESS_SEVERITY[entry.freshness],
        )


def _age_days(as_of: date, stamp: datetime) -> int:
    """Whole calendar days from *stamp* to *as_of*, never negative.

    Calendar-date subtraction, not instant subtraction — the same
    discipline ``clock.days_between`` applies, just against a plain
    ``date`` rather than another ``datetime`` (callers here are the
    weekly digest, which already narrows to a ``date``, and any
    per-request builder, which can narrow the same way). Clamped at
    zero: a stamp that is, by clock skew or a backdated confirmation,
    "in the future" relative to *as_of* has no honest negative age to
    report.
    """
    return max((as_of - stamp.date()).days, 0)


def grade_hand_entered(
    *,
    key: str,
    label: str,
    stamp: datetime | None,
    max_age_days: int,
    as_of: date,
) -> InputProvenance:
    """Grade one hand-entered input against its policy max age.

    Public since 8c (N10): ``analysis.liquidity`` ages a recorded quote by
    this same rule rather than inventing a second staleness rule for one
    metric. A liquidity quote is graded *here* but deliberately never
    added to a ``ProvenanceLedger`` — see ``analysis.liquidity``.

    ``stamp is None`` — never explicitly confirmed, including every
    position and book that predates #367 — grades ``UNKNOWN``, never
    ``FRESH``: an unrecorded confirmation date is not the same as a
    fresh one, and treating it as fresh would launder every existing
    stale input into a clean banner the first time this code runs.
    """
    if stamp is None:
        return InputProvenance(
            key=key,
            label=label,
            kind=InputKind.HAND_ENTERED,
            freshness=Freshness.UNKNOWN,
            as_of=None,
            age_days=None,
            max_age_days=max_age_days,
            quality=None,
            detail=f"{label} has never been confirmed",
        )
    age_days = _age_days(as_of, stamp)
    freshness = Freshness.FRESH if age_days <= max_age_days else Freshness.AGING
    detail = f"{label} confirmed {age_days}d ago (policy: {max_age_days}d)"
    return InputProvenance(
        key=key,
        label=label,
        kind=InputKind.HAND_ENTERED,
        freshness=freshness,
        as_of=stamp,
        age_days=age_days,
        max_age_days=max_age_days,
        quality=None,
        detail=detail,
    )


def _leg_label(position: OptionPosition) -> str:
    """Human-readable label for one position's IV provenance entry."""
    option = position.option
    return (
        f"{option.option_type.value} {option.strike_price:g} exp "
        f"{option.maturity_date:%Y-%m-%d} IV"
    )


#: Two IVs closer than this render identically at the 2-decimal percent
#: precision the volatility profile shows ("range 0.00% wide"), so they
#: are the same number to a reader. A display tolerance, not policy.
_FLAT_IV_TOLERANCE: Final[float] = 5e-5


def flat_iv_nudge(
    portfolio: OptionPortfolio,
    *,
    only: Collection[str] | None = None,
) -> str | None:
    """Return a "really?" note when every leg is marked at one IV, else None.

    N7 (8f): a book whose legs sit at different strikes or maturities and
    all carry the same implied volatility is almost never the market's
    surface — a real chain has skew and term structure — and it prices
    today's marks, carry and the roll planner's economics off that flat
    surface. Crash pricing still steepens via kappa, so scenario numbers
    survive and nothing else on the page looks wrong, which is why this
    needs saying.

    This is a process nudge, never a correction: it changes no value and
    grades nothing. The distinction it points the operator at is
    CONFIRM (the numbers were checked and are right) versus RE-MARK
    (re-read from the chain); see ``docs/continuity-annex.md``.

    Legs sharing one strike *and* maturity legitimately share an IV, so
    the check needs at least two distinct strike/maturity points.

    Args:
        portfolio: The live book.
        only: When the feed prices some legs (9b), the ``position_id`` of
            each leg whose **typed** IV is what prices it. A fetched IV is
            the market's own surface, so it is never "flat" in this sense
            and is left out. ``None`` considers every leg.

    Returns:
        The note, or ``None`` when the book has fewer than two distinct
        strike/maturity points or any IV differs.

    """
    options = [
        position.option
        for position in portfolio.positions
        if only is None or position.position_id in only
    ]
    points = {(o.strike_price, o.maturity_date) for o in options}
    if len(points) < 2:
        return None
    vols = [o.volatility for o in options]
    if max(vols) - min(vols) >= _FLAT_IV_TOLERANCE:
        return None
    return (
        f"All {len(options)} legs ({len(points)} distinct strike/maturity "
        f"points) are marked at one IV, {vols[0]:.2%} (range 0.00% wide) "
        "— really? A real chain carries skew and term structure, so a "
        "flat surface misprices today's marks, carry and roll economics. "
        "Re-mark from the chain; confirm only if each leg was checked."
    )


#: How a typed input that the feed was meant to price is described.
_TYPED_ORIGIN_LABEL: Final[dict[InputOrigin, str]] = {
    InputOrigin.OVERRIDE: "your override",
    InputOrigin.FALLBACK: "feed unusable, priced on your value",
}


def _typed_entry(
    entry: InputProvenance,
    value: ResolvedValue | None,
) -> InputProvenance:
    """Say, on a typed input's entry, that it is an override or a fallback."""
    if value is None or value.origin not in _TYPED_ORIGIN_LABEL:
        return entry
    reason = (
        value.detail
        if value.origin is InputOrigin.FALLBACK
        else _TYPED_ORIGIN_LABEL[value.origin]
    )
    return replace(
        entry,
        origin=value.origin.value,
        detail=f"{reason} — {entry.detail}",
    )


def _fallback_stamp_text(
    resolution: ResolvedInputs,
    portfolio: OptionPortfolio,
) -> str:
    """Name the oldest typed value the book is falling back on."""
    # Compared as dates (the text only shows a date): a hand-edited file can
    # carry a naive stamp beside aware ones, and ``min`` of mixed datetimes
    # raises, which would take the digest build down.
    stamps: list[datetime | None] = []
    if resolution.spot.origin is InputOrigin.FALLBACK:
        stamps.append(portfolio.stamps.spot_as_of)
    if resolution.risk_free_rate.origin is InputOrigin.FALLBACK:
        stamps.append(portfolio.stamps.risk_free_rate_as_of)
    stamps.extend(
        position.volatility_as_of
        for position in portfolio.positions
        if (leg := resolution.legs.get(position.position_id)) is not None
        and leg.origin is InputOrigin.FALLBACK
    )
    if not stamps:
        return "pricing on your values"
    if any(stamp is None for stamp in stamps):
        return "pricing on your values (never confirmed)"
    oldest = min(stamp.date() for stamp in stamps if stamp is not None)
    return f"pricing on your value from {oldest:%Y-%m-%d}"


#: A stand-in series for a resolver fault, so it folds into the ledger's
#: market-data quality the way a dead feed does (one rule, one alarm).
_RESOLUTION_SERIES: Final = SeriesUse(
    name="pricing inputs",
    quality=DataQuality.UNAVAILABLE,
    as_of=None,
    fetched_at=None,
    detail="could not be resolved",
)

#: Sorts a series with no date as older than every dated one.
_EPOCH: Final = datetime.min.replace(tzinfo=UTC)


def _resolution_entry(resolution: ResolvedInputs) -> InputProvenance:
    """Grade a fault in the resolving code itself, as a dead feed is."""
    return InputProvenance(
        key="feed.resolution",
        label="Pricing inputs: could not be resolved",
        kind=InputKind.FETCHED,
        freshness=_QUALITY_TO_FRESHNESS[DataQuality.UNAVAILABLE],
        as_of=None,
        age_days=None,
        max_age_days=None,
        quality=DataQuality.UNAVAILABLE,
        detail=(
            f"could not be resolved ({resolution.error}); the book is "
            "priced on your typed values"
        ),
    )


def _priced_session(resolution: ResolvedInputs) -> date | None:
    """Return the close the book was priced on, if any input is fed."""
    if resolution.session_date is not None:
        return resolution.session_date
    return resolution.spot.session if resolution.spot.from_feed else None


def _feed_entry(
    use: SeriesUse,
    resolution: ResolvedInputs,
    portfolio: OptionPortfolio,
    as_of: date,
) -> InputProvenance:
    """Grade one adopted feed series as the fetched data it is."""
    detail = use.detail
    if use.quality is DataQuality.UNAVAILABLE:
        since = (
            f"feed down since {resolution.feed_down_since}"
            if resolution.feed_down_since is not None
            else "no feed data cached"
        )
        detail = f"{since}; {_fallback_stamp_text(resolution, portfolio)}"
    return InputProvenance(
        key=f"feed.{use.name}",
        label=f"Pricing feed: {use.name}",
        kind=InputKind.FETCHED,
        freshness=_QUALITY_TO_FRESHNESS[use.quality],
        as_of=use.as_of,
        age_days=(
            _age_days(as_of, use.as_of) if use.as_of is not None else None
        ),
        max_age_days=None,
        quality=use.quality,
        detail=detail,
        sessions_behind=use.sessions_behind,
        max_sessions_behind=use.max_sessions_behind,
    )


def _override_notes(
    resolution: ResolvedInputs,
    portfolio: OptionPortfolio,
    as_of: date,
) -> tuple[OverrideNote, ...]:
    """List every pin above the feed, with the feed's own figure beside it."""
    notes: list[OverrideNote] = []
    if resolution.spot.origin is InputOrigin.OVERRIDE:
        stamp = portfolio.stamps.spot_as_of
        notes.append(
            OverrideNote(
                key="book.spot",
                label="Spot price",
                value=resolution.spot.value,
                fetched=resolution.spot.fetched,
                stamp=stamp,
                age_days=None if stamp is None else _age_days(as_of, stamp),
            ),
        )
    for position in portfolio.positions:
        leg = resolution.legs.get(position.position_id)
        if leg is None or leg.origin is not InputOrigin.OVERRIDE:
            continue
        stamp = position.volatility_as_of
        notes.append(
            OverrideNote(
                key=f"leg.{position.position_id}.iv",
                label=_leg_label(position),
                value=leg.value,
                fetched=leg.fetched,
                stamp=stamp,
                age_days=None if stamp is None else _age_days(as_of, stamp),
            ),
        )
    return tuple(notes)


def _input_notes(
    resolution: ResolvedInputs,
    portfolio: OptionPortfolio,
) -> tuple[str, ...]:
    """Say, in words, which inputs are on a fallback and why."""
    notes: list[str] = []
    if resolution.error is not None:
        notes.append(
            "The pricing inputs could not be resolved "
            f"({resolution.error}); the book is priced on your typed values.",
        )
    if resolution.surface_error is not None:
        notes.append(
            "Candidate options (the strike grid, sizing, the ladder composer "
            "and a roll's cost) are priced on the book's flat volatility, "
            "not the chain: building the chain's surface failed "
            f"({resolution.surface_error}).",
        )
    if resolution.spot.origin is InputOrigin.FALLBACK:
        notes.append(f"Spot price: {resolution.spot.detail}.")
    if resolution.risk_free_rate.origin is InputOrigin.FALLBACK:
        notes.append(f"Risk-free rate: {resolution.risk_free_rate.detail}.")
    notes.extend(
        f"{_leg_label(position)}: {leg.detail}."
        for position in portfolio.positions
        if (leg := resolution.legs.get(position.position_id)) is not None
        and leg.origin is InputOrigin.FALLBACK
    )
    return tuple(notes)


def build_provenance_ledger(  # pylint: disable=too-many-locals
    environment: MarketEnvironment,
    portfolio: OptionPortfolio,
    policy: IpsPricingInputs,
    *,
    as_of: date,
    resolution: ResolvedInputs | None = None,
) -> ProvenanceLedger:
    """Build the ledger covering fetched market data and hand-entered inputs.

    Never raises: every field it reads (``environment``'s already-assessed
    quality, ``portfolio.stamps``, each position's ``volatility_as_of``,
    the resolution's own fields) is a plain attribute with no provider call
    behind it, so there is nothing here to fail. Safe to call unguarded
    from ``build_chrome`` and ``/health``, which both render
    unconditionally.

    With a *resolution* (9b) the two channels split by what actually prices
    the book. An input the feed prices is graded as **fetched** (through its
    series, ``feed.chain`` / ``feed.rate``); its typed twin is not graded at
    all, since it is not what prices anything. An input the feed does not
    price (an override, a fallback, anything not adopted) is graded as
    hand-entered, by its stamp, exactly as before. The adopted series'
    quality is folded into ``market_data_quality``, so the one #393/#398
    rule (:func:`assess_freshness`) alarms on a dead feed with no change.

    Args:
        environment: A pre-assessed ``MarketEnvironment`` — this function
            does not fetch anything itself; pass the same instance the
            page (or digest) already built, per the "one grader" rule.
        portfolio: The live book — read for ``portfolio.stamps`` and
            each position's ``volatility_as_of``.
        policy: ``ips_config.pricing_inputs`` — the review-cadence bands.
        as_of: The program's current trading date (a plain ``date``,
            e.g. ``program_trading_date().date()``), against which every
            hand-entered stamp's age is measured.
        resolution: What the feed priced, from
            ``ProgramState.resolution``, or ``None`` when the feed is not
            in play (every input is then hand-entered, as before 9b).

    Returns:
        A ``ProvenanceLedger`` with one entry for the fetched market data
        as a whole, one per adopted feed series, one each for the typed
        book-level spot/rate/dividend stamps, and one per typed position
        volatility stamp.

    """
    market_data_freshness = _QUALITY_TO_FRESHNESS[environment.data_quality]
    market_data_entry = InputProvenance(
        key="market_data",
        label="Fetched market data (VIX, term structure, SKEW)",
        kind=InputKind.FETCHED,
        freshness=market_data_freshness,
        as_of=environment.as_of,
        age_days=(
            _age_days(as_of, environment.as_of)
            if environment.as_of is not None
            else None
        ),
        max_age_days=None,
        quality=environment.data_quality,
        detail=f"combined grade: {environment.data_quality.value}",
    )

    entries: list[InputProvenance] = [market_data_entry]
    market_quality = environment.data_quality
    oldest_series = environment.oldest_series
    market_as_of = environment.as_of
    market_fetched_at = environment.fetched_at
    if resolution is not None:
        entries.extend(
            _feed_entry(use, resolution, portfolio, as_of)
            for use in resolution.series
        )
        if resolution.error is not None:
            entries.append(_resolution_entry(resolution))
        series = list(resolution.series)
        if resolution.error is not None:
            series.append(_RESOLUTION_SERIES)
        fed_worst = (
            worst_quality(use.quality for use in series) if series else None
        )
        if fed_worst is not None:
            combined = worst_quality([market_quality, fed_worst])
            if combined is not market_quality:
                # The feed is what is worst. The stamp pairs a date with a
                # series name, so both come from the same series: the one
                # that is worst, and of those the one whose data is oldest.
                worst_use = min(
                    (use for use in series if use.quality is combined),
                    key=lambda use: (
                        use.as_of is not None,
                        use.as_of or _EPOCH,
                    ),
                )
                oldest_series = f"{worst_use.name} (pricing feed)"
                market_as_of = worst_use.as_of
                market_fetched_at = worst_use.fetched_at
            market_quality = combined

    typed_legs: Collection[str] | None = None
    if resolution is None or not resolution.spot.from_feed:
        entries.append(
            _typed_entry(
                grade_hand_entered(
                    key="book.spot",
                    label="Spot price",
                    stamp=portfolio.stamps.spot_as_of,
                    max_age_days=policy.spot_max_age_days,
                    as_of=as_of,
                ),
                None if resolution is None else resolution.spot,
            ),
        )
    if resolution is None or not resolution.risk_free_rate.from_feed:
        entries.append(
            _typed_entry(
                grade_hand_entered(
                    key="book.risk_free_rate",
                    label="Risk-free rate",
                    stamp=portfolio.stamps.risk_free_rate_as_of,
                    max_age_days=policy.risk_free_rate_max_age_days,
                    as_of=as_of,
                ),
                None if resolution is None else resolution.risk_free_rate,
            ),
        )
    entries.append(
        grade_hand_entered(
            key="book.dividend_yield",
            label="Dividend yield",
            stamp=portfolio.stamps.dividend_yield_as_of,
            max_age_days=policy.dividend_yield_max_age_days,
            as_of=as_of,
        ),
    )
    if resolution is not None:
        typed_legs = resolution.typed_in_use().legs
    for position in portfolio.positions:
        if typed_legs is not None and position.position_id not in typed_legs:
            continue
        entries.append(
            _typed_entry(
                grade_hand_entered(
                    key=f"leg.{position.position_id}.iv",
                    label=_leg_label(position),
                    stamp=position.volatility_as_of,
                    max_age_days=policy.volatility_max_age_days,
                    as_of=as_of,
                ),
                None
                if resolution is None
                else resolution.legs.get(position.position_id),
            ),
        )

    adopting = resolution is not None and resolution.adopting
    return ProvenanceLedger(
        entries=tuple(entries),
        market_data_as_of=market_as_of,
        market_data_fetched_at=market_fetched_at,
        market_data_quality=market_quality,
        oldest_series=oldest_series,
        overrides=(
            _override_notes(resolution, portfolio, as_of)
            if resolution is not None
            else ()
        ),
        input_notes=(
            _input_notes(resolution, portfolio)
            if resolution is not None
            else ()
        ),
        priced_at=resolution.resolved_at if adopting and resolution else None,
        priced_session=(
            _priced_session(resolution) if adopting and resolution else None
        ),
        flat_iv_note=flat_iv_nudge(portfolio, only=typed_legs),
    )


# ── The #393/#398 alarm rule ────────────────────────────────────────────
#
# Originated in app/health_checks.py for /health's status field (#393,
# PR #397) and generalized here (#398) once the weekly digest was found
# gating its own "STALE DATA —" headline and caveat on combined_quality
# instead — the same merge this module's docstring already explains is
# wrong for /health, for the identical reason: it maps a hand-entered
# input that is merely AGING (routine under a short review cadence, e.g.
# spot_max_age_days: 1 — a book confirmed Friday is AGING by Sunday) onto
# DataQuality.STALE, so a healthy program alarms on an ordinary week.
#
# Public (no leading underscore): more than one module now imports these
# directly, so mirroring them locally per-module (the convention several
# small `_STALE_OR_WORSE` copies elsewhere in this codebase still follow,
# for genuinely trivial constant sets) would recreate the exact "two
# definitions" defect this generalization exists to remove. Consumers:
# app/health_checks.py (re-exports these under their old private names
# for its own callers/tests), reporting/program_report.py, and
# reporting/weekly_snapshot.py / reporting/weekly_report.py (via the
# needs_alarm flag program_report.py threads through).
STALE_OR_WORSE: Final[frozenset[DataQuality]] = frozenset(
    {DataQuality.STALE, DataQuality.STATIC, DataQuality.UNAVAILABLE},
)
UNCONFIRMED_OR_WORSE: Final[frozenset[Freshness]] = frozenset(
    {Freshness.UNKNOWN, Freshness.MISSING},
)


def assess_freshness(ledger: ProvenanceLedger) -> str | None:
    """Return why *ledger* should alarm a reader, or ``None``.

    One rule, two channels, two cuts on the one ``FRESH < AGING < UNKNOWN
    < MISSING`` ordering — originally written for ``/health``'s
    ``status`` field (#393) and now shared by the weekly digest's
    headline/caveat and the embedded program report's own Market Context
    caveat (#398), so the three surfaces cannot drift into disagreeing
    verdicts the way #367/#368 already had to fix once for the banner.

    - **Fetched** (``market_data_quality``) degrades at
      ``STALE_OR_WORSE`` — ``STALE``/``STATIC``/``UNAVAILABLE``. ``LIVE``
      and ``CACHED`` stay quiet.
    - **Hand-entered** (``worst_of(InputKind.HAND_ENTERED)``) degrades
      only at ``UNKNOWN`` or worse. ``AGING`` stays quiet — see this
      module's docstring and ``app/health_checks.py``'s for the full
      argument (an aging input's damage is bounded and expected under a
      weekly review rhythm; an unconfirmed one's is not).

    Deliberately does **not** read ``combined_quality`` — see that
    property's own docstring for why collapsing the two channels first
    would reintroduce exactly this bug.

    Args:
        ledger: An already-built ``ProvenanceLedger``.

    Returns:
        ``None`` when nothing about freshness should alarm; otherwise a
        one-line reason naming the channel, its grade, and the entry.

    """
    if ledger.market_data_quality in STALE_OR_WORSE:
        # Named ahead of the hand-entered channel when both degrade: it
        # is the half an operator acts on first (the refresh job, the
        # provider), and the other half is still fully rendered
        # elsewhere. One reason, not one per channel.
        reason = f"market_data {ledger.market_data_quality.value}"
        if ledger.oldest_series is not None:
            reason += f" (oldest series: {ledger.oldest_series})"
        return reason

    worst = ledger.worst_of(InputKind.HAND_ENTERED)
    if worst is not None and worst.freshness in UNCONFIRMED_OR_WORSE:
        return f"pricing_inputs {worst.freshness.value} ({worst.detail})"
    return None
