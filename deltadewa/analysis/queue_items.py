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

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date

    from deltadewa.analysis.compliance import IpsComplianceSection
    from deltadewa.analysis.decision_matrix import DecisionResult
    from deltadewa.analysis.hedge_triggers import HedgeTriggerSet
    from deltadewa.analysis.monetization import MonetizationPlan
    from deltadewa.analysis.pricing_resolution import FeedAlarm
    from deltadewa.analysis.provenance import ProvenanceLedger
    from deltadewa.analysis.roll_status import RollStatusRecord
    from deltadewa.analysis.runs import SnapshotRecord

__all__ = [
    "ActionItem",
    "ActionQueue",
    "ItemSource",
    "Level",
    "QueueInputs",
    "QueueOutcome",
    "QueueUnavailable",
    "Where",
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
    BREACH = "breach"
    MEASURE = "measure"
    ROLL = "roll"
    EXPIRY = "expiry"
    OVERRIDE = "override"
    DIVIDEND = "dividend"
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
    )


@dataclass(frozen=True)
class ActionItem:
    """One thing a reader may need to do, in the words a reader needs.

    Attributes:
        key: The dedup key, e.g. ``"roll:<structure>"``, ``"breach:<metric>"``.
            One item per key, and the key a run is counted under.
        level: How much it is owed.
        what: The verdict first, as a reader would say it: "Roll PUT 5,300".
        why: The reason, one clause or two.
        by: The deadline, a program date, or ``None`` when there is none.
        since: When the condition began, when known.
        weeks: Consecutive weekly snapshots it has stood: the longest run
            among the rows it covers, never the shortest (#492); ``None``
            when it has no run.
        how: What doing it looks like, one sentence.
        source: Where it comes from.
        where: The ``/design`` anchor id it links to (see :class:`Where`).
        stale: ``True`` when it rests on prices past the feed limit, so the
            surface can say so beside it.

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
        cliff_days: Days until the nearest long put enters its high-gamma
            window, or ``None`` when the book holds no long put.
        history: Every weekly snapshot written so far.

    """

    ledger: ProvenanceLedger
    compliance: IpsComplianceSection | None = None
    decision: DecisionResult | None = None
    roll_records: Sequence[RollStatusRecord] = ()
    triggers: HedgeTriggerSet | None = None
    monetization: MonetizationPlan | None = None
    cliff_days: int | None = None
    history: Sequence[SnapshotRecord] = ()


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

    """

    items: tuple[ActionItem, ...]
    feed_alarm: FeedAlarm | None
    stale_mark: str | None = None

    @property
    def level(self) -> Level:
        """The highest level any item holds, or ``NOTHING`` for none."""
        return self.items[0].level if self.items else Level.NOTHING

    def top(self, level: Level) -> tuple[ActionItem, ...]:
        """Return the items at exactly *level*, in rank order."""
        return tuple(item for item in self.items if item.level is level)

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
        by = "" if top.by is None else f" by {top.by.isoformat()}"
        more = len(self.items) - 1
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

    @property
    def level(self) -> Level:
        """An unbuilt queue holds nothing, and says so as not built."""
        return Level.NOTHING

    def top(self, level: Level) -> tuple[ActionItem, ...]:
        """Return the items at *level*: none, as there are none."""
        return tuple(item for item in self.items if item.level is level)

    def headline(self) -> str:
        """Say the queue could not be built, with the alarm if it stands."""
        prefix = (
            "" if self.feed_alarm is None else f"{self.feed_alarm.headline} — "
        )
        return f"{prefix}ACTION QUEUE UNAVAILABLE: {self.reason}"


#: What a surface gets back: the queue, or why there is none.
QueueOutcome = ActionQueue | QueueUnavailable
