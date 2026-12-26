"""Say what the program has cost since inception, once (9d.4, #447, #566).

:func:`~deltadewa.analysis.realized_carry.cost_since_inception` works the
figure out; :func:`cost_lines` words it. The ``/monitor`` headline and block,
digest §1 and §4 all read the :class:`CostLines` this returns, so one figure
cannot be said two ways. (§4's row for the latest period, a different span,
prints its own amount, through the same formatter.)

The figure is gross realized carry on model marks, from the opening mark to
the latest. It reads no price today, so it carries no live-book gate: a lot
unpriced *now* does not unmeasure it. A lot a *mark* could not price does.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.book_changes import describe_roll, roll_totals
from deltadewa.analysis.carry import carry_phrase
from deltadewa.analysis.convexity_band import NOT_MEASURED
from deltadewa.analysis.realized_carry import BreakKind, CostStatus
from deltadewa.formatters.values import (
    PER_YEAR,
    format_count,
    format_date,
    format_days,
    format_money,
    format_pct,
    format_sessions,
    plural_phrase,
)

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import date

    from deltadewa.analysis.realized_carry import (
        Break,
        ProgramCost,
        RealizedCarry,
        Repricing,
    )
    from deltadewa.portfolio.history import PositionHistory

__all__ = [
    "BUDGET_PERIOD_DAYS",
    "CLEAN_SPAN",
    "NOT_YET",
    "CostLines",
    "cost_lines",
    "grouped_reasons",
    "mark_ages",
    "repricing_lead",
]

#: The words for a span with fewer than two marks.
NOT_YET: Final = "not yet measurable"

#: The carry budget is written for a year, so a shorter record is not read
#: against it. This is the budget's own period, not a policy threshold.
BUDGET_PERIOD_DAYS: Final = 365

#: One positive line for a span that reconciles.
CLEAN_SPAN: Final = (
    "Every recorded fill and fee ties to the marks, and every lot held is "
    "explained."
)

#: The theta row is the budget's one grade; this reading only sits beside it.
_ONE_GRADE: Final = "The theta carry row stays the budget's one grade."


@dataclass(frozen=True)
class CostLines:
    """The figure, and every sentence a surface says about it.

    Attributes:
        figure: Gross realized carry in whole dollars, or why there is none
            (``not measured``, ``not yet measurable``).
        net_figure: The same net of monetization (equal to ``figure`` when
            none was received), or ``None`` with no figure.
        annualised: The gross figure as a percent of notional a year (the
            budget's own unit), or ``None``.
        net_annualised: The same for the net figure.
        note: The clause beside the figure: since when, what a re-pricing or
            a basis change did to it, and whether it is reconciled.
        budget: The gauge sentence: the figure against the carry budget, or
            that it is ungraded and why. ``None`` where there is nothing to
            set against it.
        repricings: Every source change in the span, one sentence each.
        inside: What is unmeasured between the span's two ends, or ``None``.
        ages: How old the prices were at the span's start and end marks, one
            sentence for each that was older than that day's close, or whose
            age was not recorded (#572).
        measured: Whether ``figure`` is a dollar amount.

    """

    figure: str
    net_figure: str | None
    annualised: str | None
    net_annualised: str | None
    note: str
    budget: str | None
    repricings: tuple[str, ...]
    measured: bool
    inside: str | None = None
    ages: tuple[str, ...] = ()
    rolls: tuple[str, ...] = ()

    @property
    def detail(self) -> tuple[str, ...]:
        """What ``/monitor`` says under the figure: gauge, ages, changes."""
        listed = (
            (repricing_lead(len(self.repricings)), *self.repricings)
            if self.repricings
            else ()
        )
        gauge = (self.budget,) if self.budget else ()
        return (*gauge, *self.ages, *self.rolls, *listed)


def repricing_lead(count: int) -> str:
    """Introduce the list of re-pricings, wherever it is printed."""
    return (
        f"{format_count(count, 're-pricing')} in this span: a lot priced one "
        "way at one mark and another way at a later one, with no trade. Part "
        "of the figure is that, not carry. It is not a break in the "
        "reconciliation:"
    )


def _mark_points(
    spans: Iterable[RealizedCarry],
) -> list[tuple[date, int | None]]:
    """Return each span end and its prices' age, once each, in date order."""
    found = {
        day: behind
        for span in spans
        for day, behind in (
            (span.start, span.start_sessions_behind),
            (span.end, span.end_sessions_behind),
        )
    }
    return sorted(found.items())


def _age_sentence(
    day: date,
    behind: int | None,
    limit_sessions: int | None,
) -> str | None:
    if behind is None:
        # Unknown is said: it must not read as that day's close.
        return (
            f"The {format_date(day)} mark does not record how old its prices "
            "were."
        )
    if behind <= 0:
        return None
    if limit_sessions is not None and behind > limit_sessions:
        return (
            f"On {format_date(day)} the book was marked on prices "
            f"{format_sessions(behind, old=True)}."
        )
    return (
        f"The {format_date(day)} mark was priced on a close "
        f"{format_sessions(behind, old=True)}."
    )


def mark_ages(
    spans: Iterable[RealizedCarry],
    *,
    limit_sessions: int | None,
) -> tuple[str, ...]:
    """Say how old the prices were at each end of *spans* (#488, #572).

    Args:
        spans: The periods shown.
        limit_sessions: ``pricing_feed.feed_down_after_sessions``, or
            ``None`` with no policy loaded.
        changes_after_mark: How many changes to the book were recorded after
            the latest weekly mark (``BookChangeLog.since_last_mark``); the
            figure does not include them, and says so.

    Returns:
        One sentence for each mark priced on an older close, or on one whose
        age was not recorded, in date order.

    """
    said = (
        _age_sentence(day, behind, limit_sessions)
        for day, behind in _mark_points(spans)
    )
    return tuple(sentence for sentence in said if sentence is not None)


def _old_marks_clause(
    carry: RealizedCarry,
    limit_sessions: int | None,
) -> str | None:
    """Say, beside the figure, that a mark was priced past the limit."""
    if limit_sessions is None:
        return None
    old = [
        f"the {format_date(day)} mark was priced "
        f"{format_sessions(behind, old=True)}"
        for day, behind in _mark_points((carry,))
        if behind is not None and behind > limit_sessions
    ]
    if not old:
        return None
    limit = format_sessions(limit_sessions)
    return f"{' and '.join(old)}, past the limit of {limit}"


def _short(repricing: Repricing) -> str:
    return (
        f"{repricing.lot}, {repricing.was} to {repricing.now}, at the "
        f"{format_date(repricing.mark)} mark"
    )


def _annualised(percent: float | None) -> str | None:
    if percent is None:
        return None
    shown = format_pct(percent, of="notional", places=2, signed=True)
    return f"{shown} {PER_YEAR}"


def _repricing_clause(repricings: tuple[Repricing, ...]) -> str | None:
    if not repricings:
        return None
    if len(repricings) == 1:
        return f"includes a re-pricing: {_short(repricings[0])}"
    return (
        f"includes {format_count(len(repricings), 're-pricing')}, the first: "
        f"{_short(repricings[0])}"
    )


def _since(carry: RealizedCarry, basis_since: date | None) -> str:
    to = f"to the {format_date(carry.end)} weekly mark"
    since = f"since {format_date(carry.start)}"
    gloss = (
        "the hedge's value lost between weekly marks, with any trades "
        "recorded, before monetization (protection sold for cash)"
    )
    if basis_since is None:
        return f"{since}, {to}: {gloss}"
    return f"{since}, when the marks changed basis, {to}: {gloss}"


def _inside(unpriced: tuple[date, ...]) -> str | None:
    """Say which marks between the ends left a lot unpriced (#605)."""
    if not unpriced:
        return None
    marks = plural_phrase(len(unpriced), "mark", "marks")
    dates = ", ".join(format_date(day) for day in unpriced)
    return (
        f"a lot was unpriced at the {dates} {marks} inside the span: the "
        "figure reads the two ends, which price every lot, but the periods "
        f"either side are {NOT_MEASURED}"
    )


def _unmeasured_ends(cost: ProgramCost) -> str:
    """Say which end of the span left a lot unpriced."""
    dates = [
        format_date(mark.mark_date)
        for mark in (cost.start_mark, cost.end_mark)
        if mark is not None and mark.unpriced_legs
    ]
    marks = plural_phrase(len(dates), "mark", "marks")
    return f"a lot was unpriced at the {' and '.join(dates)} {marks}"


def _later_changes(count: int) -> str:
    """Say changes recorded after the span's last mark are not in it (#648)."""
    return (
        f"{format_count(count, 'change')} to the book recorded after it "
        f"{plural_phrase(count, 'is', 'are')} not in this figure"
    )


def _note(
    cost: ProgramCost,
    carry: RealizedCarry,
    limit_sessions: int | None,
    changes_after_mark: int,
) -> str:
    parts = [_since(carry, cost.basis_since)]
    old = _old_marks_clause(carry, limit_sessions)
    if old:
        parts.append(old)
    if carry.received_monetization:
        parts.append(f"{format_money(carry.net)} after it")
    clause = _repricing_clause(cost.repricings)
    if clause:
        parts.append(clause)
    inside = _inside(cost.unpriced_inside)
    if inside:
        parts.append(inside)
    if changes_after_mark:
        parts.append(_later_changes(changes_after_mark))
    if not carry.reconcilable:
        count = len(carry.breaks)
        parts.append(
            f"not reconciled: {format_count(count, 'reason')}, see the digest"
        )
    # One sentence for each clause: a joined note ran past thirty words.
    return " ".join(f"{part[:1].upper()}{part[1:]}." for part in parts)


def _budget_sentence(
    cost: ProgramCost, carry: RealizedCarry, budget_pct: float
) -> str:
    budget = format_pct(budget_pct, of="notional", places=2)
    head = f"Against the annual carry budget of {budget}: "
    if carry.days < BUDGET_PERIOD_DAYS:
        return (
            f"Not checked yet: against the annual carry budget of {budget}, "
            f"this record covers {format_days(carry.days)} and the budget is "
            f"for a year. {_ONE_GRADE}"
        )
    if not carry.reconcilable:
        return (
            f"{head}not checked, because the figure is not reconciled. "
            f"{_ONE_GRADE}"
        )
    if cost.holding_changed:
        return (
            f"{head}not graded: the underlying holding changed during the "
            "span, so a share of the starting notional is not a rate on one "
            f"book. {_ONE_GRADE}"
        )
    if carry.gross_annual_pct is None:
        return (
            f"{head}{NOT_MEASURED}: the book held no underlying on "
            f"{format_date(carry.start)}, so there is no notional to take a "
            f"rate of. {_ONE_GRADE}"
        )
    verdict = "within" if carry.gross_annual_pct <= budget_pct else "over"
    qualifier = (
        f" It includes {format_count(len(cost.repricings), 're-pricing')}, "
        "and a re-pricing is not carry."
        if cost.repricings
        else ""
    )
    return (
        f"{head}{carry_phrase(carry.gross_annual_pct, budget_pct)}, over "
        f"{format_days(carry.days)}: {verdict} it.{qualifier} {_ONE_GRADE}"
    )


def cost_lines(
    cost: ProgramCost,
    *,
    budget_pct: float | None,
    limit_sessions: int | None,
    changes_after_mark: int,
    history: PositionHistory | None = None,
) -> CostLines:
    """Word the cost since inception, and the rolls it does not hold yet.

    A roll recorded after the span's last mark is not in the figure. Its cash
    is totalled and said beside it, by the one function that totals a roll
    (:func:`~deltadewa.analysis.book_changes.roll_totals`), when *history*
    is given (#668).
    """
    lines = _cost_lines(cost, budget_pct, limit_sessions, changes_after_mark)
    if history is None:
        return lines
    rolls = tuple(
        describe_roll(total)
        for total in roll_totals(history)
        if total.since_last_mark
    )
    return replace(lines, rolls=rolls)


def _cost_lines(
    cost: ProgramCost,
    budget_pct: float | None,
    limit_sessions: int | None,
    changes_after_mark: int,
) -> CostLines:
    """Word the cost since inception for every surface that shows it.

    Args:
        cost: The result of ``cost_since_inception``.
        budget_pct: ``budget.annual_carry_pct``, or ``None`` with no policy
            loaded (the gauge sentence is then left out).
        limit_sessions: ``pricing_feed.feed_down_after_sessions``, or
            ``None`` with no policy loaded.
        changes_after_mark: How many changes to the book were recorded after
            the latest weekly mark (``BookChangeLog.since_last_mark``); the
            figure does not include them, and says so.

    Returns:
        The figure and its sentences. Nothing here reads a price today.

    """
    if cost.status is CostStatus.NOT_STARTED:
        return CostLines(
            NOT_YET,
            None,
            None,
            None,
            "the position history has not started; run history_cli init",
            None,
            (),
            measured=False,
        )
    carry = cost.carry
    if cost.status is CostStatus.ONE_MARK or carry is None:
        since = (
            f"; the marks changed basis on {format_date(cost.basis_since)}, "
            "so the span starts again there"
            if cost.basis_since is not None
            else ""
        )
        return CostLines(
            NOT_YET,
            None,
            None,
            None,
            f"one mark so far; the next weekly mark makes a span{since}",
            None,
            (),
            measured=False,
        )
    lines = tuple(r.describe() for r in cost.repricings)
    if cost.status is CostStatus.LEAVES_OUT_LOTS:
        return CostLines(
            NOT_MEASURED,
            None,
            None,
            None,
            _unmeasured_ends(cost),
            None,
            lines,
            measured=False,
        )
    return CostLines(
        figure=format_money(carry.gross),
        net_figure=format_money(carry.net),
        annualised=_annualised(carry.gross_annual_pct),
        net_annualised=_annualised(carry.net_annual_pct),
        note=_note(cost, carry, limit_sessions, changes_after_mark),
        budget=(
            None
            if budget_pct is None
            else _budget_sentence(cost, carry, budget_pct)
        ),
        repricings=lines,
        measured=True,
        inside=_inside(cost.unpriced_inside),
        ages=mark_ages((carry,), limit_sessions=limit_sessions),
    )


def grouped_reasons(
    breaks: tuple[Break, ...],
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Group reconciliation breaks by kind, in the kinds' own order.

    Returns:
        ``(heading, sentences)`` for each kind that has any.

    """
    return tuple(
        (kind.value, tuple(b.text for b in breaks if b.kind is kind))
        for kind in BreakKind
        if any(b.kind is kind for b in breaks)
    )
