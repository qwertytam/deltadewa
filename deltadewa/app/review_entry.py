"""The quarterly review as one form: what it shows and what it records (B7).

The logic behind `/design`'s Quarterly review, with no Dash import, so it is
tested with plain values, like :mod:`deltadewa.app.trade_entry`. Three steps:

1. :func:`build_review_view` reads what there is to confirm: the dividend
   yield, each active override, and each breach that asks for a decision or
   already follows one.
2. :func:`parse_review` turns the form's raw values into one
   :class:`~deltadewa.portfolio.decisions.ReviewSubmission` and says, in
   words, what confirming would record. Nothing is written.
3. The page replays the same raw values through :func:`parse_review` and
   hands the result to :meth:`~deltadewa.state.ProgramState.record_review`.

Which breaches are listed, and where each stands, come from the action queue
(:attr:`~deltadewa.analysis.queue_items.ActionQueue.breaches`): the form
never works out for itself whether a row is in policy or how long it has
been out.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, Final

from deltadewa.analysis.breach_escalation import BreachState
from deltadewa.analysis.breach_text import breach_reading, breach_values
from deltadewa.analysis.queue_items import ActionQueue
from deltadewa.analysis.queue_sources import LAPSED_WORDS, next_roll_words
from deltadewa.analysis.sentences import Context, sentence
from deltadewa.analysis.vocabulary import say
from deltadewa.formatters.values import (
    format_band_edge,
    format_date,
    format_days,
    format_pct,
)
from deltadewa.portfolio.decisions import (
    BreachChoice,
    DecisionDraft,
    ReviewSubmission,
)
from deltadewa.reporting.compliance_sections import (
    compliance_sections_at_ips_anchor,
)
from deltadewa.reporting.program_report import build_ips_compliance

if TYPE_CHECKING:
    from collections.abc import Mapping

    from deltadewa.analysis.breach_escalation import BreachStanding
    from deltadewa.analysis.compliance import IpsComplianceRow
    from deltadewa.analysis.quarterly_review import ReviewStatus
    from deltadewa.analysis.queue_items import QueueOutcome
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.book_record import BookRecord
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.portfolio.decisions import BreachDecision

__all__ = [
    "KEEP",
    "LATER",
    "BreachRow",
    "OverrideRow",
    "ReviewEntryError",
    "ReviewView",
    "build_review_view",
    "clearing_line",
    "parse_review",
]

#: A breach choice that renews the decision already recorded.
KEEP: Final = "keep"
#: Record nothing for this breach; the queue goes on asking.
LATER: Final = "later"
#: Yields at or above this are not a dividend yield (as the new-yield form).
_MAX_DIVIDEND_PCT: Final = 20.0


class ReviewEntryError(ValueError):
    """What was entered cannot be recorded; the message says why."""


@dataclass(frozen=True)
class OverrideRow:
    """One active override: kept or cleared at the review."""

    key: str
    sentence: str


@dataclass(frozen=True)
class BreachRow:
    """One breached row the review asks about.

    Attributes:
        metric: The compliance row's name.
        reading: The row's figure and band, as the compliance strip says it.
        standing: Where it is on the ladder.
        row: The compliance row itself.
        review: Where the quarterly review stands, if its record reads.

    """

    metric: str
    reading: str
    standing: BreachStanding
    row: IpsComplianceRow
    review: ReviewStatus | None = None

    @property
    def holds_until(self) -> str | None:
        """Say how long the held decision lasts, and why that day (#584)."""
        held = self.held
        if held is None:
            return None
        if held.act_by is not None:
            return (
                f"Act by {format_date(held.act_by)}; the decision itself is "
                f"reviewed again by {format_date(held.review_by)}."
            )
        said = (
            sentence(
                "review.accepted_until",
                context=Context.DETAIL,
                date=held.review_by,
            ).removesuffix(".")
            + ", unless a review renews it"
        )
        review = self.review
        if (
            review is None
            or review.due is None
            or review.overdue_after != held.review_by
        ):
            return f"{said}. That is the review's due date plus its grace."
        grace = format_days((held.review_by - review.due).days)
        return (
            f"{said}. The next review is due {format_date(review.due)}; "
            f"the grace period of {grace} follows it."
        )

    @property
    def held(self) -> BreachDecision | None:
        """The decision it follows today, which may be kept, or ``None``."""
        return self.standing.decision if self.standing.held else None

    @property
    def lapsed(self) -> str | None:
        """Say what became of a decision that no longer holds, or ``None``."""
        decision = self.standing.decision
        if decision is None or self.standing.held:
            return None
        said = (
            f"Decided {format_date(decision.decided_at)}: "
            f"'{say(decision.choice)}' ({decision.reason})."
        )
        if self.standing.lapse is not None:
            return (
                f"{said} It no longer holds: "
                f"{LAPSED_WORDS[self.standing.lapse]}."
            )
        act_by = format_date(decision.act_by)
        return (
            f"{said} {say(BreachState.ACT_OVERDUE).capitalize()}: the "
            f"act-by date, {act_by}, has passed."
        )


@dataclass(frozen=True)
class ReviewView:
    """What the review form shows.

    Attributes:
        title: The disclosure's title, with when the review is due.
        dividend_pct: The yield now, in percent, as the input shows it.
        dividend_words: The yield and when it was last confirmed.
        overrides: Every active override.
        breaches: Every breach asking for a decision or following one.
        next_roll: Which roll "at the next roll" means, in the queue's own
            words, as the act-by help says it; empty when no roll is
            scheduled, so the form says that instead.
        next_roll_due_now: ``True`` when that roll is due now (or has no
            date), so the form asks for an act-by date from today rather
            than reading the roll's.

    """

    title: str
    dividend_pct: str
    dividend_words: str
    overrides: tuple[OverrideRow, ...]
    breaches: tuple[BreachRow, ...]
    next_roll: str = ""
    next_roll_due_now: bool = False


def _title(queue: ActionQueue) -> str:
    status = queue.review
    if status is None:
        return "Quarterly review (the record cannot be read)"
    if status.due is None:
        return sentence("review.none", context=Context.CARD)
    return sentence("review.due", context=Context.CARD, date=status.due)


def _overrides(
    record: BookRecord,
    queue: ActionQueue,
) -> tuple[OverrideRow, ...]:
    """List every active override, in the words the queue says of it."""
    said = {
        item.key.removeprefix("override:"): item.why
        for item in queue.items
        if item.key.startswith("override:")
    }
    rows: list[OverrideRow] = []
    if record.spot_override is not None:
        rows.append(OverrideRow("book.spot", said.get("book.spot", "Spot")))
    for leg in record.legs:
        if leg.volatility_override is None:
            continue
        key = f"leg.{leg.position_id}.iv"
        rows.append(OverrideRow(key, said.get(key, f"{leg.label()} IV")))
    return tuple(rows)


def _breaches(queue: ActionQueue) -> tuple[BreachRow, ...]:
    """List the breaches that ask for a decision or follow one.

    Every row of an item that asks for a decision is listed, not only the
    rows that reached that step: the queue names them together, so the form
    must be able to answer each of them (#593).
    """
    rows = {row.metric: row for row in queue.compliance_rows}
    asked = {
        reading.metric
        for item in queue.items
        if item.needs_decision
        for reading in item.readings
    }
    return tuple(
        BreachRow(
            metric=standing.metric,
            reading=breach_values(breach_reading(rows[standing.metric])),
            standing=standing,
            row=rows[standing.metric],
            review=queue.review,
        )
        for standing in queue.breaches
        if standing.needs_decision or standing.held or standing.metric in asked
    )


def build_review_view(
    record: BookRecord,
    queue: QueueOutcome,
) -> ReviewView:
    """Read what there is to confirm.

    Args:
        record: The saved book: the dividend yield and the overrides.
        queue: The action queue built for the same book.

    Returns:
        What the form shows.

    Raises:
        ReviewEntryError: If the queue could not be built. A review drawn
            without it would not show the breaches, and confirming it would
            read as having considered them.

    """
    if not isinstance(queue, ActionQueue):
        raise ReviewEntryError(
            "The action queue could not be built, so the review cannot show "
            "what there is to decide. Nothing can be recorded until it can.",
        )
    dividend = record.dividend_yield
    pct = format_band_edge(dividend.value * 100)
    confirmed = (
        "never confirmed"
        if dividend.confirmed_at is None
        else f"confirmed {format_date(dividend.confirmed_at)}"
    )
    return ReviewView(
        title=_title(queue),
        dividend_pct=pct,
        dividend_words=(
            f"Your dividend yield is {_yield_text(dividend.value)}, "
            f"{confirmed}."
        ),
        overrides=_overrides(record, queue),
        breaches=_breaches(queue),
        next_roll=(
            "" if queue.next_roll is None else next_roll_words(queue.next_roll)
        ),
        next_roll_due_now=(
            queue.next_roll is not None
            and (queue.next_roll.due_now or queue.next_roll.by is None)
        ),
    )


def _text(raw: Mapping[str, Any], key: str) -> str:
    value = raw.get(key)
    return "" if value is None else str(value).strip()


def _yield_text(fraction: float) -> str:
    """Say a dividend yield as an annual percentage of the index."""
    return format_pct(fraction * 100, of="the index a year", places=None)


def _dividend(raw: object, view: ReviewView, current: float) -> float:
    """Read the yield: the current one exactly when the input is untouched."""
    typed = "" if raw is None else str(raw).replace("%", "").strip()
    if not typed:
        raise ReviewEntryError("Enter the dividend yield.")
    if typed == view.dividend_pct:
        return current
    try:
        pct = float(typed)
    except ValueError as exc:
        raise ReviewEntryError("The dividend yield is not a number.") from exc
    if not math.isfinite(pct) or not 0 <= pct < _MAX_DIVIDEND_PCT:
        raise ReviewEntryError(
            f"The dividend yield must be from 0 to under "
            f"{format_band_edge(_MAX_DIVIDEND_PCT)} percent.",
        )
    return pct / 100.0


def _act_by(metric: str, typed: str, today: date) -> date:
    if not typed:
        raise ReviewEntryError(f"{metric}: enter the date you will act by.")
    try:
        act_by = date.fromisoformat(typed)
    except ValueError as exc:
        raise ReviewEntryError(
            f"{metric}: write the act-by date as YYYY-MM-DD.",
        ) from exc
    if act_by < today:
        raise ReviewEntryError(f"{metric}: the act-by date is in the past.")
    return act_by


def _draft(
    breach: BreachRow,
    entry: Mapping[str, Any],
    today: date,
) -> tuple[DecisionDraft, str] | None:
    """Turn one breach's entry into a choice and the line saying it."""
    chosen = _text(entry, "choice")
    held = breach.held
    if chosen in {"", LATER}:
        if chosen == "" and held is None:
            raise ReviewEntryError(
                f"{breach.metric}: choose what to do, or choose to decide "
                "later.",
            )
        return None
    if chosen == KEEP:
        if held is None:
            raise ReviewEntryError(
                f"{breach.metric}: there is no decision to keep; choose again.",
            )
        choice = held.choice
    else:
        choice = BreachChoice(chosen)
    reason = _text(entry, "reason")
    revisit = _text(entry, "revisit")
    if not reason:
        raise ReviewEntryError(f"{breach.metric}: give your reason.")
    if not revisit:
        raise ReviewEntryError(
            f"{breach.metric}: say what would make you look again.",
        )
    act_by = (
        _act_by(breach.metric, _text(entry, "act_by"), today)
        if choice is BreachChoice.ACT
        else None
    )
    row = breach.row
    if row.side is None or row.reading is None:  # pragma: no cover
        raise ReviewEntryError(f"{breach.metric}: it has no reading to keep.")
    draft = DecisionDraft(
        metric=breach.metric,
        direction=row.side,
        choice=choice,
        reason=reason,
        revisit_if=revisit,
        act_by=act_by,
        band=(row.floor, row.ceiling),
        reading=row.reading,
    )
    by = "" if act_by is None else f" by {format_date(act_by)}"
    verb = "Keep" if chosen == KEEP else "Record"
    return draft, (
        f"{breach.metric}: {verb.lower()} '{say(choice)}'{by}. "
        f"Reason: {reason}. Revisit if: {revisit}."
    )


def clearing_line(
    before: OptionPortfolio,
    after: OptionPortfolio | None,
    ips_config: IpsConfig,
) -> str:
    """Say what clearing an override does to carry and convexity (#674).

    Both books are graded by the one grader
    (:func:`~deltadewa.reporting.compliance_sections.
    compliance_sections_at_ips_anchor`), so the figures are the rows' own
    ``actual`` words. *after* is the book as Confirm would price it, or
    ``None`` when nothing prices it: Confirm then leaves the book unpriced.

    Args:
        before: The priced book the decision is made on.
        after: The shadow book without the cleared overrides.
        ips_config: The policy both are graded against.

    Returns:
        One sentence.

    """
    if after is None:
        return sentence("review.clearing_unprices", context=Context.DETAIL)
    was = _readings(before, ips_config)
    now = _readings(after, ips_config)
    return " ".join(
        [
            sentence(
                "review.clearing_reprices_carry",
                context=Context.DETAIL,
                was=was[0],
                now=now[0],
            ),
            sentence(
                "review.clearing_reprices_convexity",
                context=Context.DETAIL,
                was=was[1],
                now=now[1],
            ),
        ],
    )


def _readings(book: OptionPortfolio, ips_config: IpsConfig) -> tuple[str, str]:
    """Read the carry row's and the convexity row's own words for *book*.

    The convexity row's metric carries its shock depth, so it is matched by
    its leading words.
    """
    sections = compliance_sections_at_ips_anchor(book, ips_config)
    rows = build_ips_compliance(*sections).rows
    carry = next(r.actual for r in rows if r.metric == _CARRY)
    convexity = next(r.actual for r in rows if r.metric.startswith(_CONVEXITY))
    return carry, convexity


_CARRY: Final = "Annual carry cost"
_CONVEXITY: Final = "Crash convexity"


def parse_review(
    raw: Mapping[str, Any],
    view: ReviewView,
    *,
    current_yield: float,
    today: date,
) -> tuple[ReviewSubmission, tuple[str, ...]]:
    """Turn the form's raw values into one submission and what it says.

    Args:
        raw: ``{"dividend": str, "overrides": {key: "keep"|"clear"},
            "breaches": {metric: {"choice", "reason", "revisit",
            "act_by"}}}``.
        view: The form as built now.
        current_yield: The saved yield, as a fraction.
        today: The program's day.

    Returns:
        The submission, and one line per thing it will record.

    Raises:
        ReviewEntryError: If an entry is missing or unreadable, or the form
            was drawn against breaches or overrides that have since changed.

    """
    dividend = _dividend(raw.get("dividend"), view, current_yield)
    lines = [
        f"Dividend yield: confirm {_yield_text(current_yield)}."
        if dividend == current_yield
        else (
            f"Dividend yield: change {_yield_text(current_yield)} to "
            f"{_yield_text(dividend)}, and reprice the book."
        ),
    ]
    choices: Mapping[str, Any] = raw.get("overrides") or {}
    entries: Mapping[str, Any] = raw.get("breaches") or {}
    if set(choices) != {o.key for o in view.overrides} or set(entries) != {
        b.metric for b in view.breaches
    }:
        raise ReviewEntryError(
            "The overrides or breaches have changed since this form was "
            "drawn; reload the page and review them again.",
        )
    keep: set[str] = set()
    clear: set[str] = set()
    for override in view.overrides:
        choice = choices[override.key]
        if choice == KEEP:
            keep.add(override.key)
            lines.append(f"Keep: {override.sentence}")
        elif choice == "clear":
            clear.add(override.key)
            lines.append(f"Clear, and use the feed: {override.sentence}")
        else:
            raise ReviewEntryError(
                f"Choose keep or clear for: {override.sentence}",
            )
    drafts: list[DecisionDraft] = []
    for breach in view.breaches:
        parsed = _draft(breach, entries[breach.metric], today)
        if parsed is None:
            lines.append(
                f"{breach.metric}: nothing recorded; the queue goes on "
                f"saying '{say(BreachState.DECISION_NEEDED)}'."
                if breach.held is None
                else f"{breach.metric}: the earlier decision is left as it is.",
            )
            continue
        drafts.append(parsed[0])
        lines.append(parsed[1])
    return (
        ReviewSubmission(
            dividend_yield=dividend,
            keep_overrides=frozenset(keep),
            clear_overrides=frozenset(clear),
            decisions=tuple(drafts),
        ),
        tuple(lines),
    )
