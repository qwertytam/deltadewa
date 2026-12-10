"""Whether the position history is whole and kept up (9d.3, #445).

``exports/history/`` is the one directory in ``exports/`` that cannot be
rebuilt: a past fill or boundary mark is not recoverable after the fact
(handbook, Realized Carry Methodology). This module grades what
:meth:`deltadewa.history_store.HistoryStore.inspect` found, one finding per
fault, and every surface reads the same grade: ``/health``, the action
queue (so the digest's subject), and the backup job's check.

**Whole** has one meaning (:attr:`HistoryHealth.whole`, #608): no file is
damaged, the check for lost records ran, and the history explains every lot
held. ``history_cli status`` says the lots reconcile, and the digest says
its clean line, only then. A late mark or a gap is about being up to date,
not whole.

**The rule.** A finding *degrades* only when it is a present fault a person
can mend now:

- ``UNREADABLE``: a file does not parse;
- ``LOST``: a file holds fewer records than the newest weekly snapshot
  counted, so records were deleted, truncated or restored from an older
  copy;
- ``NO_MARK``: trades are recorded and there is no mark at all, so the
  marks file is missing or the history was never started (a different fault
  from ``LOST``, with a different remedy);
- ``DUPLICATE``: one id, or one mark date, recorded twice;
- ``UNEXPLAINED``: the history cannot explain a lot the book holds
  (:func:`~deltadewa.analysis.realized_carry.reconcile_book`);
- ``MARK_LATE``: the newest mark is older than
  ``history.mark_late_after_days``.

``LOSS_UNCHECKED`` (no weekly snapshot gives a record count to compare
with, so a lost record would not be seen; said wherever ``LOST`` would be,
so unknown never reads as nothing lost, #602),
``GAP`` (two consecutive marks further apart than that limit),
``SNAPSHOT_SKIPPED`` (a weekly snapshot could not be read, so its week is
counted as not recorded; the pages and the digest say so beside the queue),
``PERIOD_NOT_RECONCILED`` (a period between two marks cannot be tied to
statements, #603; a Remove does that by design) and ``NOT_STARTED`` (no mark
and no trade; an imported book is an edit, not a trade) are said, never
degraded. A past gap cannot be mended, and a
check that stays degraded for ever is one nobody reads: the false green
arrives from the other side.

Pure: it reads the inspection and the saved book's lots, and touches no
file.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from itertools import pairwise
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.realized_carry import (
    BreakKind,
    every_period,
    reconcile_book,
)
from deltadewa.formatters.values import format_count, format_date, format_days

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date

    from deltadewa.analysis.runs import SkippedSnapshot
    from deltadewa.history_store import HistoryLoad, HistoryRecords
    from deltadewa.portfolio.book_record import LegRecord
    from deltadewa.portfolio.history import PositionHistory

__all__ = [
    "DAMAGING",
    "DEGRADING",
    "HistoryCondition",
    "HistoryFinding",
    "HistoryHealth",
    "assess_history",
    "unchecked_loss",
]


class HistoryCondition(StrEnum):
    """One way the position history can be wrong or behind."""

    UNREADABLE = "UNREADABLE"
    LOST = "LOST"
    NO_MARK = "NO MARK"
    LOSS_UNCHECKED = "LOSS UNCHECKED"
    DUPLICATE = "DUPLICATE"
    UNEXPLAINED = "UNEXPLAINED"
    PERIOD_NOT_RECONCILED = "PERIOD NOT RECONCILED"
    MARK_LATE = "MARK LATE"
    GAP = "GAP"
    SNAPSHOT_SKIPPED = "SNAPSHOT SKIPPED"
    NOT_STARTED = "NOT STARTED"


#: The conditions that degrade ``/health`` and queue a "do this" item.
DEGRADING: Final = frozenset(
    {
        HistoryCondition.UNREADABLE,
        HistoryCondition.LOST,
        HistoryCondition.NO_MARK,
        HistoryCondition.DUPLICATE,
        HistoryCondition.UNEXPLAINED,
        HistoryCondition.MARK_LATE,
    },
)

#: The conditions under which the files themselves are not whole, so a
#: backup taken now would replace the last good copy with a damaged one.
DAMAGING: Final = frozenset(
    {
        HistoryCondition.UNREADABLE,
        HistoryCondition.LOST,
        HistoryCondition.NO_MARK,
        HistoryCondition.DUPLICATE,
    },
)


#: What stops the history being called whole (see the module rule).
_NOT_WHOLE: Final = DAMAGING | {
    HistoryCondition.LOSS_UNCHECKED,
    HistoryCondition.UNEXPLAINED,
}


#: How many broken periods the finding names; the rest are counted.
_NAMED_PERIODS: Final = 3


@dataclass(frozen=True)
class HistoryFinding:
    """One fault, in the words a reader needs.

    Attributes:
        condition: What kind of fault it is.
        detail: What was found, one sentence.
        file: The history file it is in, when it is in one.

    """

    condition: HistoryCondition
    detail: str
    file: str | None = None

    @property
    def degrades(self) -> bool:
        """Whether this finding degrades ``/health`` (see the module rule)."""
        return self.condition in DEGRADING


@dataclass(frozen=True)
class HistoryHealth:
    """Every finding about the position history, in the order found.

    Attributes:
        findings: One per fault; empty when the history is whole and up to
            date.

    """

    findings: tuple[HistoryFinding, ...]

    @property
    def degraded(self) -> bool:
        """Whether any finding degrades ``/health``."""
        return any(finding.degrades for finding in self.findings)

    @property
    def degrading(self) -> tuple[HistoryFinding, ...]:
        """The findings that degrade, in order."""
        return tuple(f for f in self.findings if f.degrades)

    @property
    def damaged(self) -> bool:
        """Whether a history file is not whole (see :data:`DAMAGING`)."""
        return any(f.condition in DAMAGING for f in self.findings)

    @property
    def whole(self) -> bool:
        """Whether the history may be called whole (see the module rule)."""
        return not any(f.condition in _NOT_WHOLE for f in self.findings)


def unchecked_loss(
    recorded: HistoryRecords | None,
    *,
    snapshot_read: bool,
) -> str | None:
    """Say why lost records cannot be looked for, or ``None`` if they can.

    Args:
        recorded: The newest weekly snapshot's record counts.
        snapshot_read: Whether any weekly snapshot could be read at all.

    """
    if recorded is not None:
        return None
    why = (
        "the newest weekly snapshot holds no record counts"
        if snapshot_read
        else "no readable snapshot"
    )
    return f"cannot check for lost records: {why}"


def assess_history(  # pylint: disable=too-many-arguments  # one grade over every input the surfaces read
    loaded: HistoryLoad,
    *,
    positions: Sequence[LegRecord],
    recorded: HistoryRecords | None,
    snapshot_read: bool = False,
    today: date,
    mark_late_after_days: int | None,
    skipped_snapshots: Sequence[SkippedSnapshot] = (),
) -> HistoryHealth:
    """Grade what reading the history found.

    Args:
        loaded: What :meth:`HistoryStore.inspect` found.
        positions: The saved book's lots, for the lot reconciliation.
        recorded: The record counts the newest weekly snapshot kept, or
            ``None`` when there is none (no snapshot yet, or one written
            before counts were kept): records lost before then cannot be
            seen, and that is said.
        snapshot_read: Whether any weekly snapshot could be read, which
            words why there is no count.
        today: The program date of the reading.
        skipped_snapshots: The weekly snapshots that could not be read:
            each is said, and none degrades.
        mark_late_after_days: ``history.mark_late_after_days``, or
            ``None`` with no policy loaded: then whether a mark is late, or
            two are too far apart, is not graded (the backup's check runs
            without a policy, because a policy fault must not stop the
            backup).

    Returns:
        Every finding, in the order: unreadable, lost (or lost unchecked),
        duplicate, unexplained, period not reconciled, late, gap, not
        started, snapshot skipped.

    """
    graded = _grade_files(
        loaded,
        positions=positions,
        recorded=recorded,
        snapshot_read=snapshot_read,
        today=today,
        mark_late_after_days=mark_late_after_days,
    )
    skipped = tuple(
        HistoryFinding(
            HistoryCondition.SNAPSHOT_SKIPPED,
            f"{item.file} could not be read ({item.why}); its week is "
            "counted as not recorded",
            item.file,
        )
        for item in skipped_snapshots
    )
    return HistoryHealth((*graded.findings, *skipped))


def _grade_files(
    loaded: HistoryLoad,
    *,
    positions: Sequence[LegRecord],
    recorded: HistoryRecords | None,
    snapshot_read: bool,
    today: date,
    mark_late_after_days: int | None,
) -> HistoryHealth:
    """Grade the history files themselves (see :func:`assess_history`)."""
    findings: list[HistoryFinding] = [
        HistoryFinding(HistoryCondition.UNREADABLE, why, name)
        for name, why in loaded.errors
    ]
    findings.extend(_lost(loaded.records, recorded))
    unchecked = unchecked_loss(recorded, snapshot_read=snapshot_read)
    if unchecked is not None:
        findings.append(
            HistoryFinding(HistoryCondition.LOSS_UNCHECKED, unchecked),
        )
    findings.extend(
        HistoryFinding(
            HistoryCondition.DUPLICATE,
            f"{name} records {ident} more than once",
            name,
        )
        for name, ident in loaded.duplicates
    )
    history = loaded.history
    if history is None:
        return HistoryHealth(tuple(findings))
    findings.extend(
        HistoryFinding(HistoryCondition.UNEXPLAINED, finding)
        for finding in reconcile_book(history, positions)
    )
    findings.extend(_unreconciled(history))
    marks = history.marks
    if not marks:
        if history.recorded_fills:
            findings.append(
                HistoryFinding(
                    HistoryCondition.NO_MARK,
                    "trades are recorded but there is no weekly mark: "
                    "marks.jsonl is missing, or the history was never "
                    "started with history_cli init",
                    "marks.jsonl",
                ),
            )
        else:
            findings.append(
                HistoryFinding(
                    HistoryCondition.NOT_STARTED,
                    "the position history has not been started "
                    "(history_cli init)",
                ),
            )
        return HistoryHealth(tuple(findings))
    if mark_late_after_days is None:
        return HistoryHealth(tuple(findings))
    newest = marks[-1].mark_date
    age = (today - newest).days
    if age > mark_late_after_days:
        findings.append(
            HistoryFinding(
                HistoryCondition.MARK_LATE,
                f"the newest weekly mark is {format_days(age)} old "
                f"({format_date(newest)}); the limit is "
                f"{format_days(mark_late_after_days)}",
                "marks.jsonl",
            ),
        )
    findings.extend(
        HistoryFinding(
            HistoryCondition.GAP,
            f"no mark between {format_date(before.mark_date)} and "
            f"{format_date(after.mark_date)} "
            f"({format_days((after.mark_date - before.mark_date).days)})",
            "marks.jsonl",
        )
        for before, after in pairwise(marks)
        if (after.mark_date - before.mark_date).days > mark_late_after_days
    )
    return HistoryHealth(tuple(findings))


def _unreconciled(history: PositionHistory) -> list[HistoryFinding]:
    """Say how many periods do not reconcile, and name the first few."""
    periods = every_period(history)
    broken = [period for period in periods if not period.reconcilable]
    if not broken:
        return []
    named = [
        f"{format_date(period.start)} to {format_date(period.end)} ("
        + ", ".join(
            kind.value
            for kind in BreakKind
            if any(b.kind is kind for b in period.breaks)
        )
        + ")"
        for period in broken[:_NAMED_PERIODS]
    ]
    if len(broken) > _NAMED_PERIODS:
        named.append(f"and {len(broken) - _NAMED_PERIODS} more")
    return [
        HistoryFinding(
            HistoryCondition.PERIOD_NOT_RECONCILED,
            f"{len(broken)} of {format_count(len(periods), 'period')} between "
            "marks cannot "
            f"be reconciled against statements: {'; '.join(named)}. "
            "history_cli status lists every reason",
        ),
    ]


def _lost(
    now: HistoryRecords,
    recorded: HistoryRecords | None,
) -> list[HistoryFinding]:
    """Name each file holding fewer records than the snapshot counted."""
    if recorded is None:
        return []
    found: list[HistoryFinding] = []
    for name, was, is_now in (
        ("marks.jsonl", recorded.marks, now.marks),
        ("events.jsonl", recorded.events, now.events),
        ("decisions.jsonl", recorded.decisions, now.decisions),
    ):
        if was is None or is_now is None or is_now >= was:
            continue
        found.append(
            HistoryFinding(
                HistoryCondition.LOST,
                f"{name} holds {format_count(is_now, 'record')}; the last "
                f"weekly digest counted {format_count(was, 'record')}. "
                "Restore it from the offsite backup (RUNBOOK §7)",
                name,
            ),
        )
    return found
