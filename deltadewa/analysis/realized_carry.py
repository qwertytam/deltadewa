"""Realized carry: what the hedge actually cost over a past period (#313).

The handbook's `Realized Carry Methodology
<https://qwertytam.github.io/deltadewa-handbook/part-7/realized-carry-methodology/>`_,
computed from :mod:`deltadewa.portfolio.history`::

    Gross $ = V0 + P - R_routine - V1
    Net $   = Gross $ - R_monetization          (positive = a cost)
    annual  = $ / portfolio value x 365 / days in period

A period is the span between two **marks**, never between two arbitrary
dates. The mark that ends one period starts the next and is reused rather
than recomputed, so two adjacent periods sum exactly to the period that
spans them. A fill belongs to the period whose marks bracket its
``trade_date``; one dated on a mark's own date falls on the side of that
mark it was recorded on
(:func:`~deltadewa.portfolio.history.is_after_mark`).

This is not theta carry
    ``WeeklySnapshot.cumulative_carry_cost`` integrates the current
    book's theta over time. That is the handbook's *forward* measure, and
    it will not agree with this one: the book changes, the model is not
    the market, and theta never sees a fee. See the handbook's Ratio
    Disambiguation page. Nothing here reads or back-fills from it.

Breaks, not guesses
    Some periods cannot be reconciled against a statement. The book may
    have been edited without a fill, a fee or price may not have been
    captured, a lot may have expired without its settlement being
    recorded, or a fill may have been recorded after the mark that
    should have included it. The figure is still computed from what *was*
    recorded, and each cause is listed in :attr:`RealizedCarry.breaks` by
    name. A period with any break is :attr:`RealizedCarry.reconcilable`
    ``False``. The figure is never silently patched, and an uncaptured
    fee is never treated as zero.

Re-pricings are not breaks
    A lot priced from its fill price at one mark and from the feed at the
    next was re-priced with no trade, and the identity books that as
    carry. It is named in :attr:`RealizedCarry.repricings`, because a
    reader must tell it from a missing fee, but every fill and fee can
    still tie to the marks, so the period stays reconcilable.

UI-free: renderers decide how to show a break, this module only names it.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from enum import StrEnum
from itertools import pairwise
from math import isclose
from typing import TYPE_CHECKING, Final

from deltadewa.formatters.values import format_count, format_date
from deltadewa.portfolio.history import (
    TYPED_ORIGIN,
    BookMark,
    CloseReason,
    EditKind,
    Fill,
    FillKind,
    MarkBasis,
    PositionHistory,
    is_after_mark,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from datetime import date, datetime

    from deltadewa.portfolio.book_record import LegRecord
    from deltadewa.portfolio.history import BookEdit

_DAYS_PER_YEAR: Final = 365


class BreakKind(StrEnum):
    """What kind of thing stops a period tying to a statement.

    The value is the phrase a surface groups the reasons under.
    """

    UNCAPTURED = "a price or fee not captured"
    BOOK_EDIT = "the book edited without a fill"
    EXPIRED_UNSETTLED = "a lot past expiry with no settlement recorded"
    LATE_FILL = "a fill on the wrong side of a mark"
    STALE_PRICE = "a mark priced from an opening price since corrected"
    UNPRICED = "a lot a mark could not price"


@dataclass(frozen=True)
class Break:
    """One reason a period cannot be reconciled against a statement.

    Attributes:
        kind: Which sort of reason, for grouping.
        text: The operator-readable sentence.

    """

    kind: BreakKind
    text: str


@dataclass(frozen=True)
class Repricing:
    """A lot priced one way at one mark and another way at a later one.

    The lot was re-priced with no trade, so part of the period's figure is
    that, not carry. It is not a reconciliation break: every fill and fee
    can still tie to the marks.

    Attributes:
        position_id: The lot.
        lot: The contract, as a reader names it.
        was: Where its IV came from at the earlier mark.
        now: Where it came from at the later one.
        earlier_mark: The date of the last mark before ``mark`` that priced
            the lot: not the one just before when that one could not.
        mark: The later mark's date, the one that re-priced it.

    """

    position_id: str
    lot: str
    was: str
    now: str
    earlier_mark: date
    mark: date

    def describe(self) -> str:
        """Say it as one sentence."""
        return (
            f"{self.lot}: its IV changed source from {self.was} to {self.now} "
            f"between the {format_date(self.earlier_mark)} mark and the "
            f"{format_date(self.mark)} mark"
        )


@dataclass(frozen=True)
class RealizedCarry:  # pylint: disable=too-many-instance-attributes  # the identity's terms, each shown
    """One period's realized carry, with every term of the identity.

    Attributes:
        start: The opening mark's date.
        end: The closing mark's date.
        days: Calendar days between them.
        basis: The marks' shared pricing basis.
        v0: Hedge book value at ``start``.
        v1: Hedge book value at ``end``.
        paid: P. Net cash paid for lots opened in the period, fees
            included (negative if the opens were net credits, e.g. sold
            legs).
        received_routine: Routine R. Cash from routine closes and every
            settlement, net of fees.
        received_monetization: Monetization R. Cash from closes recorded
            as ``MONETIZATION``, net of fees.
        gross: ``v0 + paid - received_routine - v1``. The insurance
            premium, which the realized-cost gauge sets beside the carry
            budget (the theta carry row is still the budget's one grade).
            Positive is a cost.
        net: ``gross - received_monetization``: the economic outcome.
        portfolio_value: The hedged portfolio's value at ``start``.
        notional_years: ``|portfolio_value| * days / 365`` summed over the
            periods the figure covers: how much notional was carried, for
            how long.
        gross_annual_pct: ``gross`` per notional-year, as a percent: the
            carry budget's own unit, "of notional a year". ``None`` when
            there was no notional.
        net_annual_pct: The same for ``net``.
        start_sessions_behind: How many sessions old the close the start
            mark was priced on was, or ``None`` on a mark taken before 9c.3.
        end_sessions_behind: The same for the end mark.
        breaks: One reason per cause this period cannot be reconciled
            against a statement.
        repricings: Each lot whose IV source at the end mark differs from
            the last mark up to the start that priced it. Not a break: see
            :class:`Repricing`.
        shared_close: The close both marks were priced on, when it is one
            close and nothing was traded between them (#672). Only time
            moved, so realized carry is the book's time decay and the
            model's theta carry should match it; otherwise ``None``.

    """

    start: date
    end: date
    days: int
    basis: MarkBasis
    v0: float
    v1: float
    paid: float
    received_routine: float
    received_monetization: float
    gross: float
    net: float
    portfolio_value: float
    notional_years: float
    gross_annual_pct: float | None
    net_annual_pct: float | None
    start_sessions_behind: int | None
    end_sessions_behind: int | None
    breaks: tuple[Break, ...]
    #: Whether the mark at either end could not price a lot, so every amount
    #: here is over part of the book.
    leaves_out_lots: bool = False
    repricings: tuple[Repricing, ...] = ()
    shared_close: date | None = None

    @property
    def reconcilable(self) -> bool:
        """Whether nothing recorded stops this tying to a statement."""
        return not self.breaks


@dataclass(frozen=True)
class HedgedReturn:
    """The hedged portfolio's return over one period, hedge and no hedge.

    Attributes:
        before_hedge_pct: The underlying's price return,
            ``spot1 / spot0 - 1``, in percent. Dividends are excluded:
            the program records a dividend *yield* assumption, not
            dividends received, and a modelled figure is not a
            measurement.
        after_hedge_pct: ``before_hedge_pct`` less **net** realized carry
            as a percent of the starting portfolio value. Net, because
            monetization proceeds are cash the hedged portfolio actually
            received, so they belong in its return.
        unavailable_reason: Why the two figures are ``None``, if they are.

    """

    before_hedge_pct: float | None
    after_hedge_pct: float | None
    unavailable_reason: str | None


def _fill_cash_parts(fill: Fill) -> tuple[float, list[Break]]:
    """Return the fill's known cash and a break for each unknown part."""
    missing: list[str] = []
    cash = 0.0
    if fill.price_per_share is None:
        missing.append("price")
    else:
        cash -= fill.quantity * fill.price_per_share * fill.terms.contract_size
    if fill.fees is None:
        missing.append("fees")
    else:
        cash -= fill.fees
    if not missing:
        return cash, []
    return cash, [
        Break(
            BreakKind.UNCAPTURED,
            f"{fill.kind.value} {fill.terms.describe()} on "
            f"{format_date(fill.trade_date)}: "
            f"{' and '.join(missing)} not captured",
        ),
    ]


def _split_by(history: PositionHistory, fill: Fill, mark: BookMark) -> bool:
    """Whether *mark* includes the lot's change but not its cash, or not."""
    booked = history.booked_at(fill)
    return (booked <= mark.marked_at) == is_after_mark(
        fill.trade_date,
        booked,
        mark,
    )


def _late_fill_breaks(
    history: PositionHistory,
    start: BookMark,
    end: BookMark,
) -> list[Break]:
    """Name fills whose cash and whose lot fall on different sides of a mark.

    A mark includes a lot's change when the trade was recorded by the time
    the mark was taken; it counts the trade's cash by the trade's date
    (:func:`~deltadewa.portfolio.history.is_after_mark`). The period is
    broken when, from one end to the other, those two change differently:

    * the cash is in this period but the trade was recorded after the end
      mark, so V1 lacks the lot;
    * the cash is in an earlier period but the trade was recorded between
      the two marks, so the lot is in V1 and not in V0;
    * a correction re-dated the fill across a mark, so the lot moved in one
      period and its cash in another. Both are broken.

    A fill recorded after *both* marks with its cash in an earlier period
    changes neither between them: it is that earlier period's break.
    """
    breaks: list[Break] = []
    for fill in history.fills:
        booked = history.booked_at(fill)
        lot_in = [booked <= m.marked_at for m in (start, end)]
        cash_in = [
            not is_after_mark(fill.trade_date, booked, m) for m in (start, end)
        ]
        if lot_in[1] - lot_in[0] == cash_in[1] - cash_in[0]:
            continue
        wrong, lot_there = next(
            (m, lot)
            for m, lot, cash in zip((start, end), lot_in, cash_in, strict=True)
            if lot != cash
        )
        named = (
            f"{fill.kind.value} {fill.terms.describe()} dated "
            f"{format_date(fill.trade_date)}"
        )
        breaks.append(
            Break(
                BreakKind.LATE_FILL,
                f"{named} is dated after the "
                f"{format_date(wrong.mark_date)} mark, which "
                "already includes it"
                if lot_there
                else f"{named} was recorded after the "
                f"{format_date(wrong.mark_date)} mark "
                "was taken, so that mark does not include it",
            ),
        )
    return breaks


def _stale_fill_price_breaks(
    history: PositionHistory,
    marks: Iterable[BookMark],
) -> list[Break]:
    """Name marks that priced a lot from an opening price since corrected.

    A lot the chain has not quoted is marked at the IV its opening fill
    implies. A mark is never recomputed, so one taken before the price or
    date was corrected still holds the value read from the wrong one.
    """
    corrected = {
        f.position_id: f
        for f in history.fills
        if f.kind is FillKind.OPEN and f.supersedes is not None
    }
    breaks: list[Break] = []
    for mark in marks:
        for leg in mark.legs:
            now = corrected.get(leg.position_id)
            if now is None or leg.volatility_origin != "FILL":
                continue
            # The version in force when the mark was taken.
            versions = [
                record
                for record in history.recorded_fills
                if record.position_id == leg.position_id
                and record.kind is FillKind.OPEN
                and record.recorded_at <= mark.marked_at
            ]
            then = versions[-1] if versions else history.original_of(now)
            if (then.price_per_share, then.trade_date) != (
                now.price_per_share,
                now.trade_date,
            ):
                breaks.append(
                    Break(
                        BreakKind.STALE_PRICE,
                        f"{leg.terms.describe()}: the "
                        f"{format_date(mark.mark_date)} mark "
                        "priced it from an opening price or date since "
                        "corrected, so that mark's value is wrong",
                    ),
                )
    return breaks


def _edit_breaks(edits: Iterable[BookEdit]) -> list[Break]:
    # A GROUP edit changes which lots roll together, not what is held.
    return [
        Break(
            BreakKind.BOOK_EDIT,
            f"book edited without a fill on "
            f"{format_date(edit.effective_date)} "
            f"({edit.kind.value}): {edit.detail}",
        )
        for edit in edits
        if edit.kind is not EditKind.GROUP
    ]


def _expired_breaks(marks: Iterable[BookMark]) -> list[Break]:
    return [
        Break(
            BreakKind.EXPIRED_UNSETTLED,
            f"{leg.terms.describe()} was past expiry at the "
            f"{format_date(mark.mark_date)} "
            "mark with no settlement recorded — the model marks it at its "
            "intrinsic value at the mark's spot, not its settlement value",
        )
        for mark in marks
        for leg in mark.expired_unsettled_legs
    ]


#: What each IV origin is for the "re-priced with no trade" test. Two marks
#: in one class were priced the same way: a ``LAST_GOOD`` week is the same
#: chain from an earlier night, which is market movement. ``FILL`` is the
#: lot's own trade price, and ``TYPED`` (marks before 9c.3) a person's
#: number.
_ORIGIN_CLASS: Final[dict[str, str]] = {
    "FETCHED": "the feed",
    "LAST_GOOD": "the feed",
    "FILL": "its fill price",
    "OVERRIDE": "your override",
    TYPED_ORIGIN: "a typed value",
}


def _origin_class(origin: str) -> str:
    return _ORIGIN_CLASS.get(origin, origin)


def _last_priced(
    history: PositionHistory,
    start: BookMark,
) -> dict[str, tuple[str, date]]:
    """Return each lot's origin and date at the last mark that priced it.

    Read at *start* and the marks before it, since the last change of basis.
    """
    seen: dict[str, tuple[str, date]] = {}
    earlier = (m for m in history.marks if m.mark_date < start.mark_date)
    for mark in (*earlier, start):
        if mark.basis is not start.basis:
            seen.clear()
            continue
        for leg in mark.legs:
            if leg.priced:
                seen[leg.position_id] = (leg.volatility_origin, mark.mark_date)
    return seen


def _repricings(
    history: PositionHistory,
    start: BookMark,
    end: BookMark,
) -> list[Repricing]:
    """Name each lot *end* priced from another source than before (9b, D11).

    A lot priced one way at one mark and another at a later one (it handed
    over from its fill price to the feed, an override was set or cleared,
    or this is the first week of feed-only pricing) was re-priced with no
    trade, and the identity books that as carry. Compared by *class*
    (:data:`_ORIGIN_CLASS`), against the last mark up to *start* that priced
    the lot, so a mark that could not price it hides nothing (#606). A lot
    opened or closed in the period is a trade, and an unpriced one is named
    by :func:`_unpriced_breaks`.
    """
    before = _last_priced(history, start)
    found: list[Repricing] = []
    for leg in end.legs:
        if not leg.priced or leg.position_id not in before:
            continue
        origin, earlier = before[leg.position_id]
        was = _origin_class(origin)
        now = _origin_class(leg.volatility_origin)
        if was != now:
            found.append(
                Repricing(
                    position_id=leg.position_id,
                    lot=leg.terms.describe(),
                    was=was,
                    now=now,
                    earlier_mark=earlier,
                    mark=end.mark_date,
                ),
            )
    return found


def _unpriced_breaks(marks: Iterable[BookMark]) -> list[Break]:
    return [
        Break(
            BreakKind.UNPRICED,
            f"{leg.terms.describe()} not priced at the "
            f"{format_date(mark.mark_date)} mark, "
            "so that mark leaves its value out",
        )
        for mark in marks
        for leg in mark.unpriced_legs
    ]


def _notional_years(portfolio_value: float, days: int) -> float:
    """Return a period's notional-years: ``|value| * days / 365``.

    ``portfolio_value`` is the underlying's value at the period's start,
    signed as stored; the budget is written against its size, so a short
    holding is measured too. Zero when there is no underlying.
    """
    return abs(portfolio_value) * days / _DAYS_PER_YEAR


def _annualised_pct(amount: float, notional_years: float) -> float | None:
    """Return *amount* per notional-year, in percent, or ``None``.

    The same basis the carry budget is written on: a share of notional a
    year (#607). ``None`` when there was no notional to take a share of.
    """
    if notional_years <= 0:
        return None
    return amount / notional_years * 100.0


def realized_carry(
    history: PositionHistory,
    *,
    start: BookMark,
    end: BookMark,
) -> RealizedCarry:
    """Compute the identity over the period ``[start, end]``.

    Args:
        history: Everything recorded.
        start: The mark opening the period.
        end: The mark closing it. Must be later than *start*.

    Returns:
        Every term of the identity, the gross and net figures, and the
        reasons (if any) the period cannot be reconciled.

    Raises:
        ValueError: If *end* is not after *start*, or the two marks were
            priced on different bases. A cross-basis figure would be a
            number with no meaning, so none is produced.

    """
    if end.mark_date <= start.mark_date:
        raise ValueError(
            f"period end {format_date(end.mark_date)} is not after start "
            f"{format_date(start.mark_date)}",
        )
    if start.basis is not end.basis:
        raise ValueError(
            f"the {format_date(start.mark_date)} mark is "
            f"{start.basis.value} and the {format_date(end.mark_date)} mark "
            f"is {end.basis.value}; realized carry "
            "needs one basis at both ends",
        )

    fills = history.fills_between(start, end)
    paid = 0.0
    received_routine = 0.0
    received_monetization = 0.0
    breaks: list[Break] = []
    for fill in fills:
        cash, missing = _fill_cash_parts(fill)
        breaks.extend(missing)
        if fill.kind is FillKind.OPEN:
            paid -= cash
        elif fill.effective_reason is CloseReason.MONETIZATION:
            received_monetization += cash
        else:
            received_routine += cash

    breaks.extend(
        _edit_breaks(history.edits_between(start, end)),
    )
    breaks.extend(_expired_breaks((start, end)))
    breaks.extend(_late_fill_breaks(history, start, end))
    breaks.extend(_stale_fill_price_breaks(history, (start, end)))
    repricings = _repricings(history, start, end)
    unpriced = _unpriced_breaks((start, end))
    breaks.extend(unpriced)

    v0 = start.hedge_value
    v1 = end.hedge_value
    gross = v0 + paid - received_routine - v1
    net = gross - received_monetization
    days = (end.mark_date - start.mark_date).days
    portfolio_value = start.portfolio_value
    notional_years = _notional_years(portfolio_value, days)
    return RealizedCarry(
        start=start.mark_date,
        end=end.mark_date,
        days=days,
        basis=start.basis,
        v0=v0,
        v1=v1,
        paid=paid,
        received_routine=received_routine,
        received_monetization=received_monetization,
        gross=gross,
        net=net,
        portfolio_value=portfolio_value,
        notional_years=notional_years,
        gross_annual_pct=_annualised_pct(gross, notional_years),
        net_annual_pct=_annualised_pct(net, notional_years),
        start_sessions_behind=start.sessions_behind,
        end_sessions_behind=end.sessions_behind,
        breaks=tuple(breaks),
        leaves_out_lots=bool(unpriced),
        repricings=tuple(repricings),
        shared_close=(
            start.priced_session
            if not fills and start.priced_session == end.priced_session
            else None
        ),
    )


@dataclass(frozen=True)
class CorrectionEffect:
    """What appending a correcting fill would do to the periods.

    Attributes:
        broken: Periods, as ``(start, end)`` mark dates, that gain a reason
            they cannot be reconciled.
        restated: Periods whose gross or net figure changes and that gain
            no such reason.
        next_period_broken: Whether the period still open, after the latest
            mark, will be unreconcilable because of the correction.

    """

    broken: tuple[tuple[date, date], ...]
    restated: tuple[tuple[date, date], ...]
    next_period_broken: bool


def correction_effect(
    history: PositionHistory,
    corrected: Fill,
) -> CorrectionEffect:
    """Work every period out with and without *corrected*, and compare.

    Args:
        history: Everything recorded so far.
        corrected: The superseding fill that would be appended.

    Returns:
        Which periods would change, and how.

    """
    after = PositionHistory(
        recorded_fills=(*history.recorded_fills, corrected),
        edits=history.edits,
        marks=history.marks,
    )
    broken: list[tuple[date, date]] = []
    restated: list[tuple[date, date]] = []
    for start, end in pairwise(history.marks):
        if start.basis is not end.basis:
            continue
        was = realized_carry(history, start=start, end=end)
        now = realized_carry(after, start=start, end=end)
        span = (start.mark_date, end.mark_date)
        if set(now.breaks) - set(was.breaks):
            broken.append(span)
        elif not all(
            isclose(a, b, abs_tol=0.005)
            for a, b in ((was.gross, now.gross), (was.net, now.net))
        ):
            restated.append(span)
    next_broken = False
    if history.marks:
        last = history.marks[-1]
        old = next(
            f for f in history.fills if f.event_id == corrected.supersedes
        )
        next_broken = (
            _split_by(after, corrected, last)
            and not _split_by(history, old, last)
        ) or bool(
            set(_stale_fill_price_breaks(after, (last,)))
            - set(_stale_fill_price_breaks(history, (last,))),
        )
    return CorrectionEffect(tuple(broken), tuple(restated), next_broken)


class CostStatus(StrEnum):
    """How far the history has got towards a cost since inception."""

    NOT_STARTED = "NOT_STARTED"
    ONE_MARK = "ONE_MARK"
    MEASURED = "MEASURED"
    LEAVES_OUT_LOTS = "LEAVES_OUT_LOTS"


@dataclass(frozen=True)
class ProgramCost:
    """What the program has cost, from the opening mark to the latest.

    Attributes:
        status: Whether there is a figure, and whether it is the whole book.
        carry: The span's realized carry. ``None`` until the marks on one
            basis number two. With ``LEAVES_OUT_LOTS`` it is still set, over
            part of the book, and a surface must not print its amounts.
        repricings: Every source change at any period boundary in the span.
        periods: Each period in the span, for the reasons one of them has
            that the span, read at its two ends, does not.
        unpriced_inside: The dates of marks between the two ends that left a
            lot unpriced. The span's figure does not read their values, so it
            is still exact; the periods either side of each are not.
        holding_changed: Whether the underlying holding differs at any mark
            in the span, so the span's rate has no one book to be a share of.
        basis_since: The date the marks last changed basis, when they did.
            The span starts there: the identity refuses a cross-basis period.
        start_mark: The mark the span starts at, when there is a span.
        end_mark: The mark it ends at, when there is a span.

    """

    status: CostStatus
    carry: RealizedCarry | None = None
    repricings: tuple[Repricing, ...] = ()
    basis_since: date | None = None
    start_mark: BookMark | None = None
    end_mark: BookMark | None = None
    periods: tuple[RealizedCarry, ...] = ()
    holding_changed: bool = False
    unpriced_inside: tuple[date, ...] = ()


#: The reasons read off a fill or an edit, which one period owns.
_PERIOD_KINDS: Final = frozenset({BreakKind.UNCAPTURED, BreakKind.BOOK_EDIT})


def _whole_span(
    history: PositionHistory,
    run: Sequence[BookMark],
    periods: Sequence[RealizedCarry],
) -> RealizedCarry:
    """Add the periods of one run of marks into the span's carry.

    The marks between share their values, so ``v0 - v1`` telescopes and the
    sum is the end-to-end identity. The reasons are the union over the
    periods, except two that are facts of the span's two ends and are read
    there: a fill on the wrong side of a mark (a re-dated fill moves its lot
    and its cash across an inner mark and the span still ties), and a lot a
    mark could not price (an inner mark's value cancels, whatever it left
    out; #605).
    """
    first, last = run[0], run[-1]
    gross = sum(p.gross for p in periods)
    net = sum(p.net for p in periods)
    days = (last.mark_date - first.mark_date).days
    # Each period is carried on its own starting notional, so a spot move
    # between marks is in the rate and not averaged away (#607).
    notional_years = sum(p.notional_years for p in periods)
    # What a fill or an edit says belongs to one period. What a mark says is
    # read once over the run, however many periods share that mark.
    breaks = (
        *(b for p in periods for b in p.breaks if b.kind in _PERIOD_KINDS),
        *_expired_breaks(run),
        *_stale_fill_price_breaks(history, run),
        *_unpriced_breaks((first, last)),
        *_late_fill_breaks(history, first, last),
    )
    return RealizedCarry(
        start=first.mark_date,
        end=last.mark_date,
        days=days,
        basis=first.basis,
        v0=periods[0].v0,
        v1=periods[-1].v1,
        paid=sum(p.paid for p in periods),
        received_routine=sum(p.received_routine for p in periods),
        received_monetization=sum(p.received_monetization for p in periods),
        gross=gross,
        net=net,
        portfolio_value=first.portfolio_value,
        notional_years=notional_years,
        gross_annual_pct=_annualised_pct(gross, notional_years),
        net_annual_pct=_annualised_pct(net, notional_years),
        start_sessions_behind=first.sessions_behind,
        end_sessions_behind=last.sessions_behind,
        breaks=breaks,
        leaves_out_lots=bool(first.unpriced_legs or last.unpriced_legs),
        repricings=tuple(r for p in periods for r in p.repricings),
        shared_close=_one_close(periods),
    )


def _one_close(periods: Sequence[RealizedCarry]) -> date | None:
    """Return the close every period's marks share, or ``None``."""
    closes = {p.shared_close for p in periods}
    return closes.pop() if len(closes) == 1 else None


def cost_since_inception(history: PositionHistory) -> ProgramCost:
    """Work out what the program has cost, from the first mark to the latest.

    The one function for the figure. It adds every period between
    consecutive marks, so a source change at any boundary is named, not
    only one at the two ends (#566), and on one basis the sum equals the
    end-to-end identity. A change of :class:`MarkBasis` starts the span
    again: it runs from the latest change, and ``basis_since`` says when.

    Returns:
        The span, or why there is none yet. One mark is a starting point,
        not a measurement: the caller says so rather than show a zero.

    """
    marks = history.marks
    if not marks:
        return ProgramCost(CostStatus.NOT_STARTED)
    began = len(marks) - 1
    while began > 0 and marks[began - 1].basis is marks[-1].basis:
        began -= 1
    basis_since = marks[began].mark_date if began else None
    run = marks[began:]
    if len(run) < 2:  # a period needs two ends
        return ProgramCost(CostStatus.ONE_MARK, basis_since=basis_since)
    periods = [
        realized_carry(history, start=a, end=b) for a, b in pairwise(run)
    ]
    carry = _whole_span(history, run, periods)
    return ProgramCost(
        status=(
            CostStatus.LEAVES_OUT_LOTS
            if carry.leaves_out_lots
            else CostStatus.MEASURED
        ),
        carry=carry,
        repricings=carry.repricings,
        basis_since=basis_since,
        start_mark=run[0],
        end_mark=run[-1],
        periods=tuple(periods),
        holding_changed=any(
            m.underlying_quantity != run[0].underlying_quantity for m in run
        ),
        unpriced_inside=tuple(
            m.mark_date for m in run[1:-1] if m.unpriced_legs
        ),
    )


def every_period(history: PositionHistory) -> tuple[RealizedCarry, ...]:
    """Return realized carry between every two consecutive marks.

    A pair priced on two bases is left out: the identity refuses it.
    """
    return tuple(
        realized_carry(history, start=start, end=end)
        for start, end in pairwise(history.marks)
        if start.basis is end.basis
    )


def latest_period(history: PositionHistory) -> RealizedCarry | None:
    """Realized carry between the two most recent marks, or ``None``.

    ``None`` too when the two were priced on different bases: the identity
    refuses such a period, and a surface that asks for the latest one must
    not fail for it.
    """
    if len(history.marks) < 2:  # a period needs two ends
        return None
    if history.marks[-2].basis is not history.marks[-1].basis:
        return None
    return realized_carry(
        history,
        start=history.marks[-2],
        end=history.marks[-1],
    )


def hedged_return(
    carry: RealizedCarry,
    *,
    start: BookMark,
    end: BookMark,
) -> HedgedReturn:
    """Before- and after-hedge return over the period *carry* covers.

    Args:
        carry: The period's realized carry.
        start: The mark *carry* starts at.
        end: The mark *carry* ends at.

    Returns:
        Both figures, or neither with the reason. They are ``None`` when
        the underlying quantity changed between the marks, because a
        price return no longer describes the portfolio's return without
        the flows, which are not recorded. They are also ``None`` when the
        starting portfolio value is not positive.

    Raises:
        ValueError: If *start*/*end* are not the marks *carry* was
            computed between.

    """
    if (start.mark_date, end.mark_date) != (carry.start, carry.end):
        raise ValueError("hedged_return needs the marks carry was computed on")
    if start.underlying_quantity != end.underlying_quantity:
        return HedgedReturn(
            before_hedge_pct=None,
            after_hedge_pct=None,
            unavailable_reason=(
                "the underlying holding changed between "
                f"{format_date(start.mark_date)} "
                f"({format_count(start.underlying_quantity, 'share')}) and "
                f"{format_date(end.mark_date)} "
                f"({format_count(end.underlying_quantity, 'share')}); its "
                "flows are not "
                "recorded, so a return over this period would be invented"
            ),
        )
    if start.portfolio_value <= 0:
        return HedgedReturn(
            before_hedge_pct=None,
            after_hedge_pct=None,
            unavailable_reason="no underlying holding is recorded",
        )
    before = (end.spot / start.spot - 1.0) * 100.0
    after = before - carry.net / start.portfolio_value * 100.0
    return HedgedReturn(
        before_hedge_pct=before,
        after_hedge_pct=after,
        unavailable_reason=None,
    )


def _apply(
    quantities: dict[str, int],
    event: Fill | BookEdit,
) -> None:
    if isinstance(event, Fill):
        quantities[event.position_id] += event.quantity
    elif event.kind is EditKind.DELETE and event.position_id is not None:
        quantities[event.position_id] = 0
    elif (
        event.kind is EditKind.AMEND
        and event.position_id is not None
        and event.quantity_after is not None
    ):
        quantities[event.position_id] = event.quantity_after


def _compare(
    expected: dict[str, int],
    actual: dict[str, int],
    *,
    label: str,
) -> list[str]:
    findings: list[str] = []
    for lot in sorted(set(expected) | set(actual)):
        want = expected.get(lot, 0)
        got = actual.get(lot, 0)
        if want != got:
            findings.append(
                f"{label}: lot {lot} — the history implies "
                f"{format_count(want, 'contract')}, {got} held",
            )
    return findings


def _segment_findings(
    baseline: BookMark,
    events: Sequence[Fill | BookEdit],
    actual: dict[str, int],
    *,
    label: str,
) -> list[str]:
    replaced = [
        e
        for e in events
        if not isinstance(e, Fill) and e.kind is EditKind.REPLACE
    ]
    if replaced:
        return [
            (
                f"{label}: the book was replaced by an import on "
                f"{format_date(replaced[0].effective_date)}, so its lots "
                "cannot be checked against the history until the next mark"
            ),
        ]
    expected: dict[str, int] = defaultdict(int)
    for leg in baseline.legs:
        expected[leg.position_id] = leg.quantity
    for event in events:
        _apply(expected, event)
    return _compare(
        {k: v for k, v in expected.items() if v},
        actual,
        label=label,
    )


def _events_after(
    history: PositionHistory,
    after: datetime,
    until: datetime | None,
) -> list[Fill | BookEdit]:
    # Each trade once, when it was first recorded: a correction was not a
    # book change. It takes the corrected quantity, which can differ only
    # while no mark lay between the two (see _resolve_supersession).
    quantity = {
        history.original_of(f).event_id: f.quantity for f in history.fills
    }
    originals: list[Fill | BookEdit] = [
        replace(f, quantity=quantity[f.event_id])
        for f in history.recorded_fills
        if f.supersedes is None
    ]
    events = [
        e
        for e in [*originals, *history.edits]
        if e.recorded_at > after and (until is None or e.recorded_at <= until)
    ]
    return sorted(events, key=lambda e: e.recorded_at)


def reconcile_book(
    history: PositionHistory,
    positions: Sequence[LegRecord],
) -> tuple[str, ...]:
    """Check that the history explains every lot the book holds.

    Each mark is a snapshot of the book as it stood when the mark was
    taken. Starting from each mark and applying every fill and edit
    recorded after it must reproduce the next mark's lots, and the last
    mark plus everything since must reproduce the live book. Any
    difference means a change reached the book without reaching the
    history, or the reverse. Nothing is replayed into the book: this
    only reports.

    Args:
        history: Everything recorded.
        positions: The saved book's lots (priced or not).

    Returns:
        One finding per lot that disagrees, or per segment that cannot be
        checked. Empty when the history explains the book, or when there
        is no mark to start from.

    """
    findings: list[str] = []
    marks = history.marks
    for prior, following in pairwise(marks):
        findings.extend(
            _segment_findings(
                prior,
                _events_after(history, prior.marked_at, following.marked_at),
                {leg.position_id: leg.quantity for leg in following.legs},
                label=f"{format_date(following.mark_date)} mark",
            ),
        )
    if marks:
        findings.extend(
            _segment_findings(
                marks[-1],
                _events_after(history, marks[-1].marked_at, None),
                {p.position_id: int(p.quantity) for p in positions},
                label="live book",
            ),
        )
    return tuple(findings)
