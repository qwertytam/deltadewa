"""The action queue's vocabulary: levels, items, inputs and the queue itself.

The queue is the one place a surface says "do this" (9c.4, B1). Its words,
three levels a reader can rank by, are defined here once; the builder that
fills it is :func:`deltadewa.analysis.action_queue.build_action_queue`, and
what each source contributes is in :mod:`deltadewa.analysis.queue_sources`.
They are three modules so that the sources and the builder both import this
one, with no cycle.

Pure and UI-free: ``/monitor``, ``/design`` and the weekly digest render an
:class:`ActionQueue`, and the digest's subject is its :meth:`headline`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.breach_escalation import BreachState
from deltadewa.analysis.breach_text import CONVEXITY_FLOOR_KEY, breach_line
from deltadewa.analysis.runs import RunStart
from deltadewa.formatters.values import format_count, format_date

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date

    from deltadewa.analysis.breach_escalation import BreachStanding
    from deltadewa.analysis.breach_text import BreachReading
    from deltadewa.analysis.compliance import (
        IpsComplianceRow,
        IpsComplianceSection,
    )
    from deltadewa.analysis.decision_matrix import DecisionResult
    from deltadewa.analysis.health import ConvexityCliff
    from deltadewa.analysis.hedge_triggers import HedgeTriggerSet
    from deltadewa.analysis.history_health import HistoryHealth
    from deltadewa.analysis.monetization import MonetizationPlan
    from deltadewa.analysis.pricing_resolution import FeedAlarm
    from deltadewa.analysis.provenance import ProvenanceLedger
    from deltadewa.analysis.quarterly_review import ReviewStatus
    from deltadewa.analysis.roll_planner import NextRoll
    from deltadewa.analysis.roll_status import RollStatusRecord
    from deltadewa.analysis.roll_target import RollTarget
    from deltadewa.analysis.runs import SnapshotRecord
    from deltadewa.portfolio.decisions import ReviewLog

__all__ = [
    "ActionItem",
    "ActionQueue",
    "Choice",
    "ItemSource",
    "Level",
    "QueueInputs",
    "QueueOutcome",
    "QueueUnavailable",
    "Where",
    "convexity_waits_on",
    "keys_reading",
]


class Level(StrEnum):
    """How much a reader owes an item. The words every surface rolls up to."""

    NOTHING = "Nothing needs you"
    LOOK = "Worth a look"
    DO = "Do this"

    @property
    def rank(self) -> int:
        """Order the levels: a bigger number is more urgent."""
        return _LEVEL_RANK[self]


_LEVEL_RANK: Final = {Level.NOTHING: 0, Level.LOOK: 1, Level.DO: 2}


class ItemSource(StrEnum):
    """Where an item comes from, which also sets its rank within a level."""

    FEED = "feed"
    HISTORY = "history"
    BREACH = "breach"
    MEASURE = "measure"
    ROLL = "roll"
    EXPIRY = "expiry"
    OVERRIDE = "override"
    DIVIDEND = "dividend"
    REVIEW = "review"
    TIMING = "timing"
    CLIFF = "cliff"
    TRIGGER = "trigger"
    MARKET = "market"


class Where:
    """The ``/design`` anchors an item can link to.

    Named once here so a source never types an anchor, and a test checks each
    against the page's own table of contents.
    """

    COMPLIANCE: Final = "section-compliance"
    MARKET_ENVIRONMENT: Final = "section-market-environment"
    ROLL_PLAN: Final = "section-roll-plan"
    ROLL_STATUS: Final = "section-roll-status"
    MARKET_DATA: Final = "section-market-data"
    HEDGE_TRIGGERS: Final = "section-hedge-triggers"
    CONVEXITY_CLIFF: Final = "section-convexity-cliff"
    MONETIZATION: Final = "section-monetization"
    TRADES: Final = "section-trades"
    REVIEW: Final = "section-quarterly-review"
    BOOK_CHANGES: Final = "section-book-changes"

    ALL: Final = (
        COMPLIANCE,
        MARKET_ENVIRONMENT,
        ROLL_PLAN,
        ROLL_STATUS,
        MARKET_DATA,
        HEDGE_TRIGGERS,
        CONVEXITY_CLIFF,
        MONETIZATION,
        TRADES,
        REVIEW,
        BOOK_CHANGES,
    )


@dataclass(frozen=True)
class Choice:
    """One thing a decision item offers, and what taking it costs.

    Attributes:
        label: The choice, as a reader would say it ("Act on one band").
        detail: What it costs or what follows from it.

    """

    label: str
    detail: str


@dataclass(frozen=True)
class ActionItem:
    """One thing a reader may need to do, in the words a reader needs.

    Attributes:
        key: The dedup key, e.g. ``"roll:<structure>"``, ``"breach:<metric>"``.
            One item per key, and the key a run is counted under.
        level: How much it is owed.
        what: The title: the verdict first, as a reader would say it ("Roll
            PUT 5,300"). The digest's subject is the top item's.
        why: The reason, one clause or two; for a decision, why it is one.
        by: The deadline, a program date, or ``None`` when there is none.
        since: When the condition began, when known.
        weeks: Consecutive weekly snapshots it has stood: the longest run
            among the rows it covers, never the shortest (#492); ``None``
            when it has no run.
        unrecorded_weeks: How many of :attr:`weeks` no snapshot recorded,
            bridged because the snapshots on both sides held the condition
            (9d.3, #548). Said beside the count; ``0`` when none were.
        start: Where the run's first week sits against the weekly digests
            (#646, #678): after the latest, before any, or at the first.
        act_by: For a decision, the day its action is due (the next roll's);
            the decision itself is due now (#677).
        how: What doing it looks like, one sentence; empty when the item
            offers :attr:`choices` instead.
        source: Where it comes from.
        where: The ``/design`` anchor id it links to (see :class:`Where`).
        stale: ``True`` when it rests on prices past the feed limit, so the
            surface can say so beside it.
        needs_decision: ``True`` when it asks for a recorded choice (act,
            amend or accept), which ranks it above other breaches.
        deferred: ``True`` when the operator has already decided what to do
            and by when, which ranks it below every other item of its level.
        readings: One reading beside its policy for each breached row the
            item covers (#593), so no surface has to take them out of prose.
        choices: What a decision offers, each with what it costs.
        default: What happens if nothing is chosen, or empty.

    """

    key: str
    level: Level
    what: str
    why: str
    by: date | None
    since: date | None
    weeks: int | None
    how: str
    source: ItemSource
    where: str
    stale: bool = False
    needs_decision: bool = False
    deferred: bool = False
    unrecorded_weeks: int = 0
    start: RunStart = RunStart.COUNTED
    act_by: date | None = None
    readings: tuple[BreachReading, ...] = ()
    choices: tuple[Choice, ...] = ()
    default: str = ""


@dataclass(frozen=True)
class QueueInputs:
    """Everything the queue reads, built once by the surface that asks.

    The three surfaces build these through one function
    (``reporting/queue_inputs.py``), so they cannot read different things.
    With nothing priced, every field but ``ledger`` and ``history`` is empty:
    the queue is then the feed item, the overrides and the dividend.

    Attributes:
        ledger: What the book is priced on and how old: the feed alarm, old
            quotes, unmeasured lots, active overrides and the dividend.
        compliance: The IPS rows, or ``None`` when nothing is priced.
        decision: The market-timing verdict, or ``None`` when there is none
            (nothing priced, or no convexity policy loaded).
        roll_records: One roll status per priced leg.
        triggers: The hedge rebalance triggers, or ``None`` if unpriced.
        monetization: The advisory monetization plan, or ``None``.
        cliff: The convexity runway and the long puts it is measured from.
        history: Every weekly snapshot written so far.
        review_log: The recorded reviews and breach decisions, or ``None``
            when this program keeps none or they cannot be read.
        review_log_error: Why they cannot be read, or ``None``.
        history_health: What the position history's check found (9d.3),
            or ``None`` when this program keeps no history.
        roll_targets: The Roll plan's later-expiry targets, by item key
            (#585); ``None`` when the plan could not be built.
        regrouped: The latest day each lot was tagged or untagged, by id
            (#571).
        candidates_priced: Whether the chain can price a candidate (the
            book has a volatility source for strikes it does not hold). A
            restructure is costed on candidates, so with ``False`` its choice
            says it cannot be (#662).

    """

    ledger: ProvenanceLedger
    compliance: IpsComplianceSection | None = None
    decision: DecisionResult | None = None
    roll_records: Sequence[RollStatusRecord] = ()
    triggers: HedgeTriggerSet | None = None
    monetization: MonetizationPlan | None = None
    cliff: ConvexityCliff | None = None
    history: Sequence[SnapshotRecord] = ()
    review_log: ReviewLog | None = None
    review_log_error: str | None = None
    history_health: HistoryHealth | None = None
    roll_targets: Mapping[str, RollTarget] | None = field(default_factory=dict)
    regrouped: Mapping[str, date] = field(default_factory=dict)
    candidates_priced: bool = True


@dataclass(frozen=True)
class ActionQueue:
    """The ranked queue, and what a headline says of it.

    Attributes:
        items: Every item, most urgent first.
        feed_alarm: ``PRICING FEED DOWN``, or ``None``. Carried beside the
            items because the headline prefixes it.
        stale_mark: What an item that rests on old prices carries beside it
            ("on prices 4 sessions old"; "1 lot on a quote 6 sessions old"),
            from the one function the compliance strip and digest §6 read, so
            the queue marks what they mark; ``None`` when nothing is old.
        breaches: Each breached row's place on the ladder, by metric: what
            the compliance strip and the review form read, so that neither
            works it out again.
        review: Where the quarterly review stands, or ``None`` when no
            review can be recorded here.
        compliance_rows: The rows the breaches were read from, so that the
            review form shows the figures the queue judged.
        notes: What every surface says beside the queue that asks nothing:
            a weekly snapshot that could not be read, and so what the week
            counts rest on (9d.3, #548).
        roll_targets: The targets the roll items say (#585), for a surface
            that tabulates them; ``None`` when the plan could not be built.
        next_roll: The roll "at the next roll" means in an act text, read once
            for the queue and the review form; ``None`` when no leg has a
            roll date.

    """

    items: tuple[ActionItem, ...]
    feed_alarm: FeedAlarm | None
    stale_mark: str | None = None
    breaches: tuple[BreachStanding, ...] = ()
    review: ReviewStatus | None = None
    compliance_rows: tuple[IpsComplianceRow, ...] = ()
    notes: tuple[str, ...] = ()
    roll_targets: Mapping[str, RollTarget] | None = field(default_factory=dict)
    next_roll: NextRoll | None = None

    def asking(self) -> tuple[ActionItem, ...]:
        """Return the items that ask something: not the quiet lines."""
        return tuple(i for i in self.items if i.level is not Level.NOTHING)

    def quiet(self) -> tuple[ActionItem, ...]:
        """Return the quiet lines: what is known and asks nothing."""
        return self.top(Level.NOTHING)

    def accepted_on(self) -> dict[str, date]:
        """Return the day each accepted breach was accepted, by metric.

        Only breaches still accepted today. A surface that grades a row
        reads this to say so beside the FAIL, never instead of it.
        """
        return {
            standing.metric: standing.decision.decided_at.date()
            for standing in self.breaches
            if standing.decision is not None
            and standing.lapse is None
            and standing.state is BreachState.ACCEPTED
        }

    @property
    def level(self) -> Level:
        """The highest level any item holds, or ``NOTHING`` for none."""
        return self.items[0].level if self.items else Level.NOTHING

    def top(self, level: Level) -> tuple[ActionItem, ...]:
        """Return the items at exactly *level*, in rank order."""
        return tuple(item for item in self.items if item.level is level)

    def summary(self) -> str:
        """Answer "does anything need doing?", as the pages do (#593).

        Counts, not the top item's words: the items are listed below it. The
        digest's subject stays :meth:`headline`, which names the top item.
        """
        prefix = (
            "" if self.feed_alarm is None else f"{self.feed_alarm.headline} — "
        )
        doing = self.top(Level.DO)
        looking = len(self.top(Level.LOOK))
        look = (
            ""
            if not looking
            else f"{format_count(looking, 'thing')} worth a look"
        )
        if doing:
            decisions = sum(item.needs_decision for item in doing)
            tasks = len(doing) - decisions
            asked = [
                format_count(count, noun)
                for count, noun in ((decisions, "decision"), (tasks, "task"))
                if count
            ]
            tail = f"; {look}" if look else ""
            return f"{prefix}Yes: {' and '.join(asked)}{tail}."
        if look:
            return f"{prefix}No: {Level.NOTHING.value}; {look}."
        return f"{prefix}No: {Level.NOTHING.value}."

    def headline(self) -> str:
        """Say the queue in one line: the digest's subject.

        ``[PRICING FEED DOWN (n sessions) — ]<LEVEL>: <top item>[ by <date>]
        [ (+k more)]``, or ``NOTHING NEEDS YOU`` when no item asks anything.
        The prefix composes with the rest and never replaces it, as the
        alarm is orthogonal to what the book needs. ``NO ACTION`` is not a
        word this program says (#494): a quiet line is printed only when the
        queue holds no Do-this and no Worth-a-look item.
        """
        prefix = (
            "" if self.feed_alarm is None else f"{self.feed_alarm.headline} — "
        )
        top = self.items[0] if self.items else None
        if top is None or top.level is Level.NOTHING:
            return f"{prefix}{Level.NOTHING.value.upper()}"
        by = "" if top.by is None else f" by {format_date(top.by)}"
        more = len(self.asking()) - 1
        rest = f" (+{more} more)" if more else ""
        # One line, always: this is an email subject, and a line break in it
        # would raise when the message header is built.
        what = " ".join(top.what.split())
        return f"{prefix}{top.level.value.upper()}: {what}{by}{rest}"


@dataclass(frozen=True)
class QueueUnavailable:
    """The queue could not be built; what every surface says instead.

    A raise while building the queue must not blank a page, stop the digest
    or silence its heartbeat, and it must not read as a quiet week either: an
    unbuilt queue is "could not check", never "nothing needs you".

    Attributes:
        reason: Why, in words (the exception's type).
        feed_alarm: The feed alarm, which is read apart from the queue and so
            still stands when the queue does not.

    """

    reason: str
    feed_alarm: FeedAlarm | None = None

    items: tuple[ActionItem, ...] = ()
    notes: tuple[str, ...] = ()

    def accepted_on(self) -> dict[str, date]:
        """Nothing is called accepted when the queue was not built."""
        return {}

    @property
    def level(self) -> Level:
        """An unbuilt queue holds nothing, and says so as not built."""
        return Level.NOTHING

    def top(self, level: Level) -> tuple[ActionItem, ...]:
        """Return the items at *level*: none, as there are none."""
        return tuple(item for item in self.items if item.level is level)

    def summary(self) -> str:
        """Answer with the headline: nothing could be counted."""
        return self.headline()

    def headline(self) -> str:
        """Say the queue could not be built, with the alarm if it stands."""
        prefix = (
            "" if self.feed_alarm is None else f"{self.feed_alarm.headline} — "
        )
        return f"{prefix}ACTION QUEUE NOT BUILT: {self.reason}"


#: What a surface gets back: the queue, or why there is none.
QueueOutcome = ActionQueue | QueueUnavailable


def keys_reading(outcome: QueueOutcome, band_key: str) -> tuple[str, ...]:
    """Return the keys of the items that carry a breach of *band_key*.

    A breach can stand alone, be grouped with others or be held as accepted,
    so a table pointing at it asks which item reads it rather than guessing
    the item's key.
    """
    if not isinstance(outcome, ActionQueue):
        return ()
    return tuple(
        item.key
        for item in outcome.items
        if any(reading.band_key == band_key for reading in item.readings)
    )


def convexity_waits_on(outcome: QueueOutcome) -> str | None:
    """Say what a roll for convexity waits on: the reading and the decision.

    The queue item carrying the crash-convexity shortfall, whichever shape it
    has taken (its own breach, a decision, a conflict, an accepted line), so a
    leg's "ROLL IF ADDING" points at the one place that decides it (#592).

    Returns:
        The sentence, or ``None`` when no item carries the shortfall.

    """
    if not isinstance(outcome, ActionQueue):
        return None
    for item in outcome.items:
        for reading in item.readings:
            if reading.band_key != CONVEXITY_FLOOR_KEY:
                continue
            said = breach_line(reading)
            if item.level is Level.NOTHING:
                return (
                    f"You accepted the shortfall ({said}), so no leg rolls for "
                    "it unless you choose to act."
                )
            if item.deferred and item.by is not None:
                return (
                    f"You decided to act on the shortfall ({said}) by "
                    f"{format_date(item.by)}."
                )
            if item.deferred:
                return (
                    f"You decided to change the band, and the shortfall "
                    f"({said}) stands until that is done."
                )
            asks = "your choice in" if item.needs_decision else "the breach in"
            return f"It waits on {asks} “{item.what}” ({said})."
    return None
