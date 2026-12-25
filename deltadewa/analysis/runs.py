"""How long a condition has stood: runs of consecutive weekly snapshots.

A breach or a leg at ROLL NOW is a *state*, not an event, so the reader needs
to know for how many weeks it has stood. The weekly digest keeps one snapshot
per run (``reporting/weekly_snapshot.py``); this module counts consecutive
snapshots in which one condition held, ending at the live reading. Both the
digest and the pages call it, so they cannot count differently (9c.4).

Pure and over snapshot-shaped records (:class:`SnapshotRecord`), so
``analysis/`` imports nothing from ``reporting/``.

**One run per item key.** A run is keyed by what the action queue keys its
item by (``breach:<metric>``, ``roll:<structure or position>``), so two legs
never share a count. Before 9c.4 a roll run was keyed by a leg's label (its
type and strike), which two expiries at one strike share: the later one
inherited the earlier one's weeks.

**A missing week is bridged and named** (9d.3, #548). Snapshots under a
week apart are one week. When the run continues across a gap of more than a
week (a digest that did not run, or a snapshot that could not be read), the
weeks no snapshot recorded are counted, because the snapshots on both sides
held the condition, and :attr:`Run.unrecorded_weeks` says how many there
were: "5th week, 1 not recorded". An unknown week is not a break: a count
that restarted there would read low on a headline. ``since`` stays the first
snapshot's day, so the count is weeks since then. A gap is in whole weeks,
rounded, so a digest a few days late is no unrecorded week.

**A roll run follows the lots, not the name** (#571). Each week records an
item's key and its lots' own keys, so grouping, ungrouping or retagging does
not restart a count. A structure's tag alone counts for a week only if one of
the item's lots was already held then: a recorded roll keeps the tag, and the
new lots start their own count.

**Where the live reading sits.** The digest writes one snapshot per week and
a page may be read any day. The live reading is dated at the reader's day and
a snapshot under :data:`WEEK_DAYS` before it is the same digest week, so it
is not counted again: a page read on a Wednesday says what the Monday digest
said, not one week more. The anchor is the reader's day and nothing else, so
a history written on irregular days (a digest run by hand, or with
``--as-of``) is read the same way by a page and by the digest, which adds its
own snapshot before it counts (#581).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol

from deltadewa.formatters.values import (
    format_count,
    format_ordinal,
    plural_phrase,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date

__all__ = [
    "BREACH_MAY_BE_LONGER_NOTE",
    "MAY_BE_LONGER_NOTE",
    "WEEK_DAYS",
    "RollMembers",
    "Run",
    "RunStart",
    "SkippedSnapshot",
    "SnapshotRecord",
    "breach_key",
    "breach_runs",
    "current_week",
    "describe_skipped",
    "describe_weeks",
    "roll_key",
    "roll_runs",
]

#: A snapshot younger than this is the live reading's own week.
WEEK_DAYS: Final = 7

#: What a roll run says when :attr:`Run.may_be_longer` (shown beside it).
MAY_BE_LONGER_NOTE: Final = (
    "The ROLL NOW count may be longer than shown: it stops at an earlier "
    "week that could not show every leg at ROLL NOW, because a lot was not "
    "priced then, or its worst leg was at REVIEW in a snapshot written "
    "before roll actions were stored, or a lot has been regrouped since and "
    "that week may have recorded it under its old tag."
)

#: A compliance row a past snapshot did not carry at all.
_ABSENT: Final = object()

#: Worst roll verdicts at which a week with no recorded keys may have had a
#: leg at ROLL NOW (a REVIEW one hides a rally-driven ROLL NOW, #468).
_UNRECORDED_ROLLS: Final = frozenset({"ROLL", "REVIEW"})

#: What a breach run says when :attr:`Run.may_be_longer`.
BREACH_MAY_BE_LONGER_NOTE: Final = (
    "The count may be longer than shown: it stops at an earlier week in "
    "which this row was unmeasured, or was not tracked."
)


class SnapshotRecord(Protocol):
    """What a run reads of one week's snapshot (``WeeklySnapshot`` is one)."""

    @property
    def as_of(self) -> date:
        """The report date the snapshot was taken for."""

    @property
    def ips_compliance_rows(self) -> tuple[tuple[str, bool | None], ...]:
        """``(metric, passes)`` per compliance row; ``None`` is unmeasured."""

    @property
    def roll_now_keys(self) -> tuple[str, ...] | None:
        """Item keys of every roll at ROLL NOW; ``None`` if not recorded."""

    @property
    def worst_roll_verdict(self) -> str:
        """The worst roll verdict that week, as a word."""

    @property
    def unpriced_lots(self) -> int:
        """How many held lots nothing priced that week."""

    @property
    def breach_readings(self) -> tuple[tuple[str, str, float], ...]:
        """``(metric, side, reading)`` per row breached with a side."""


@dataclass(frozen=True)
class RollMembers:
    """The lots behind a roll item, to follow them across weeks (#571).

    Attributes:
        lot_keys: Each lot's own key (``roll_key(None, position_id)``).
        held_since: The earliest day any of them was entered, or ``None``
            when one's day is unknown, which counts as held all along.
        regrouped: The latest day one of them was tagged or untagged.

    """

    lot_keys: tuple[str, ...]
    held_since: date | None = None
    regrouped: date | None = None

    def held_before(self, day: date) -> bool:
        """Whether any of these lots was already held before *day*."""
        return self.held_since is None or self.held_since < day


class RunStart(StrEnum):
    """Where a run's first counted week sits against the weekly digests.

    The value is for the code: what a reader sees is worded by
    :func:`describe_weeks` and ``queue_render``.
    """

    COUNTED = "counted"
    AFTER_DIGEST = "after the latest weekly digest"
    NO_DIGEST_YET = "no weekly digest has gone out"
    FIRST_DIGEST = "the run reaches the first weekly digest"


@dataclass(frozen=True)
class Run:
    """How long one condition has stood, counted in snapshots.

    Attributes:
        key: The item key the run belongs to.
        weeks: Consecutive snapshots in the run, the live reading included.
        since: The day of the first snapshot in the run (or the live
            reading's, when it is the first).
        may_be_longer: ``True`` when the run stopped on a snapshot that could
            not show the condition: one with a lot unpriced, one where the
            row was unmeasured or not tracked, or, for a roll, one that
            recorded no roll keys (written before they were kept) whose worst
            leg was at ROLL or REVIEW. The run may be longer than counted,
            which is said rather than guessed at: a count is never stretched
            across a week that cannot be attributed to this item.
        unrecorded_weeks: How many of :attr:`weeks` no snapshot recorded:
            weeks bridged because the snapshots on both sides held the
            condition.
        start: Where the run's first week sits against the weekly digests:
            after the latest (it did not show the condition), before any
            has gone out, or at the first one (the count cannot reach back
            further, so it starts there whenever the condition did).

    """

    key: str
    weeks: int
    since: date
    may_be_longer: bool = False
    unrecorded_weeks: int = 0
    start: RunStart = RunStart.COUNTED


@dataclass(frozen=True)
class SkippedSnapshot:
    """A weekly snapshot file that could not be read, and so counts no week.

    Attributes:
        file: The file's name (never its contents).
        why: What was wrong with it, the error's type and message.

    """

    file: str
    why: str


def describe_skipped(skipped: Sequence[SkippedSnapshot]) -> str:
    """Say which snapshots could not be read, and what that does to counts.

    A week whose snapshot is unreadable is counted as not recorded, so the
    reader of "5th week, 1 not recorded" can tell an unreadable file from a
    digest that never ran (9d.3, #548). Empty when none was skipped.
    """
    if not skipped:
        return ""
    names = ", ".join(item.file for item in skipped)
    count = len(skipped)
    return (
        f"{format_count(count, 'weekly snapshot')} could not be read "
        f"({names}), so "
        f"{plural_phrase(count, 'that week is', 'those weeks are')} counted as "
        "not recorded in every week count and the comparison with last "
        "week. Restore from the backup (RUNBOOK section 7)."
    )


def describe_weeks(
    weeks: int,
    unrecorded: int,
    *,
    start: RunStart = RunStart.COUNTED,
) -> str:
    """Say a run's length: ``"new this week"``, then ``"3rd week"``.

    A first week says where it began: ``"new since the last weekly digest"``
    when that digest did not show it, ``"new, no weekly digest yet"`` before
    any has gone out, else ``"new this week"``. A run with weeks no snapshot
    recorded says how many: ``"5th week, 1 not recorded"``.
    """
    if weeks != 1:
        said = f"{format_ordinal(weeks)} week"
    elif start is RunStart.AFTER_DIGEST:
        said = "new since the last weekly digest"
    elif start is RunStart.NO_DIGEST_YET:
        said = "new, no weekly digest yet"
    else:
        said = "new this week"
    return f"{said}, {unrecorded} not recorded" if unrecorded else said


def _run_start(
    *,
    has_digest: bool,
    in_latest: bool,
    reached_first: bool,
) -> RunStart:
    """Say where a run's first week sits against the weekly digests."""
    if not has_digest:
        return RunStart.NO_DIGEST_YET
    if reached_first:
        return RunStart.FIRST_DIGEST
    if in_latest:
        return RunStart.COUNTED
    return RunStart.AFTER_DIGEST


def _unrecorded_between(later: date, earlier: date) -> int:
    """Return the whole weeks between two counted weeks that nothing recorded.

    A gap is rounded to whole weeks, so a digest run a few days late is no
    missing week, and two snapshots a fortnight apart have one between.
    """
    return max(0, round((later - earlier).days / WEEK_DAYS) - 1)


def breach_key(metric: str) -> str:
    """Return the item key of a breached compliance row."""
    return f"breach:{metric}"


def roll_key(structure_id: str | None, position_id: str) -> str:
    """Return the item key of a roll: its structure's tag, else the leg's id.

    Legs that share a structure tag roll as one trade, so they are one item
    and one run; a leg standing alone is its own. A run follows the item's
    lots through a change of key (:class:`RollMembers`).
    """
    return f"roll:{structure_id if structure_id is not None else position_id}"


def current_week(
    history: Sequence[SnapshotRecord],
    today: date,
) -> tuple[tuple[SnapshotRecord, ...], date]:
    """Place the live reading among the snapshots.

    The live reading is counted at the reader's own day, always, so a page
    and the digest read the same snapshots whatever days the history was
    written on (#581). A snapshot under a week old is the same digest week
    as the reading and is not counted as a week of its own
    (:func:`_newest_first`); a snapshot dated *today* is the digest's own
    and is the reading itself.

    Args:
        history: Every snapshot written so far, in any order.
        today: The day of the live reading.

    Returns:
        The snapshots before *today*, oldest first, and *today*.

    """
    ordered = tuple(sorted(history, key=lambda snap: snap.as_of))
    return tuple(snap for snap in ordered if snap.as_of < today), today


def _newest_first(
    history: Sequence[SnapshotRecord],
    counted_at: date,
) -> list[SnapshotRecord]:
    """Return one snapshot per week before *counted_at*, newest first.

    Two snapshots under :data:`WEEK_DAYS` apart are one week (a digest run
    again by hand, or with ``--as-of``): the newer is that week's reading and
    the older is not counted as a week of its own. Without this the digest
    and a page read a day later would disagree by a week, and the next
    Monday's digest would inherit the excess.
    """
    kept: list[SnapshotRecord] = []
    edge = counted_at
    for snap in sorted(
        (snap for snap in history if snap.as_of < counted_at),
        key=lambda snap: snap.as_of,
        reverse=True,
    ):
        if (edge - snap.as_of).days >= WEEK_DAYS:
            kept.append(snap)
            edge = snap.as_of
    return kept


def breach_runs(
    history: Sequence[SnapshotRecord],
    rows: Sequence[tuple[str, bool | None]],
    *,
    today: date,
) -> Mapping[str, Run]:
    """Count each currently breached metric's run, by item key.

    Only a breach has a run length: an unmeasured row is not breaching, so it
    neither starts a run nor extends one, and a snapshot where the metric
    passed, was unmeasured or was absent ends it.

    Args:
        history: Every snapshot written so far.
        rows: The live ``(metric, passes)`` rows.
        today: The day of the live reading.

    Returns:
        One run per metric failing now, in row order; empty when none is.

    """
    failing = [metric for metric, passes in rows if passes is False]
    if not failing:
        return {}
    earlier, counted_at = current_week(history, today)
    ordered = _newest_first(earlier, counted_at)
    runs: dict[str, Run] = {}
    for metric in failing:
        in_latest = bool(earlier) and (
            dict(earlier[-1].ips_compliance_rows).get(metric, _ABSENT) is False
        )
        weeks = 1
        since = counted_at
        may_be_longer = False
        unrecorded = 0
        reached_first = True
        for snap in ordered:
            seen = dict(snap.ips_compliance_rows).get(metric, _ABSENT)
            if seen is not False:
                reached_first = False
                # A pass is a real end. Unmeasured, absent (the row was not
                # tracked) or a lot left out cannot say the breach did not
                # stand, so the run may be longer than counted.
                may_be_longer = seen is not True or bool(snap.unpriced_lots)
                break
            gap = _unrecorded_between(since, snap.as_of)
            weeks += 1 + gap
            unrecorded += gap
            since = snap.as_of
        key = breach_key(metric)
        runs[key] = Run(
            key=key,
            weeks=weeks,
            since=since,
            may_be_longer=may_be_longer,
            unrecorded_weeks=unrecorded,
            start=_run_start(
                has_digest=bool(earlier),
                in_latest=in_latest,
                reached_first=reached_first and weeks > 1,
            ),
        )
    return runs


def _was_rolling(
    snapshot: SnapshotRecord,
    key: str,
    members: RollMembers | None,
) -> bool:
    """Whether a past snapshot had *key*'s lots at ROLL NOW.

    Read off the keys it recorded. A snapshot that recorded none
    (``roll_now_keys`` is ``None``: converted from before they were kept, or
    built without the IPS) cannot say which lot was rolling, so it does not
    extend any run; :func:`_hides_roll` says when that leaves the run
    possibly longer. Stretching one lot's run across a week that may have
    been another lot's would date a new item as old.
    """
    recorded = snapshot.roll_now_keys
    if recorded is None:
        return False
    if members is None:
        return key in recorded
    if any(lot in recorded for lot in members.lot_keys):
        return True
    return key in recorded and members.held_before(snapshot.as_of)


def _renamed(snapshot: SnapshotRecord, members: RollMembers | None) -> bool:
    """Whether a week may have recorded these lots under a former tag."""
    return (
        members is not None
        and members.regrouped is not None
        and members.regrouped >= snapshot.as_of
        and members.held_before(snapshot.as_of)
        and bool(snapshot.roll_now_keys)
    )


def _hides_roll(snapshot: SnapshotRecord) -> bool:
    """Whether a snapshot could have hidden a leg at ROLL NOW.

    One with a lot unpriced (no verdict was given for it), or one that
    recorded no roll keys whose worst leg was at ROLL or REVIEW, where a
    leg at ROLL NOW, or a REVIEW-driven one (#468), cannot be ruled out. A
    snapshot that recorded its keys states what it saw, so a REVIEW week in
    one is a real end to the run.
    """
    return bool(snapshot.unpriced_lots) or (
        snapshot.roll_now_keys is None
        and snapshot.worst_roll_verdict in _UNRECORDED_ROLLS
    )


def roll_runs(
    history: Sequence[SnapshotRecord],
    keys: Sequence[str],
    *,
    today: date,
    members: Mapping[str, RollMembers] | None = None,
) -> Mapping[str, Run]:
    """Count each roll item's run of snapshots at ROLL NOW, by item key.

    Triggers on the **action**, not the verdict (#472): ROLL BY is due, not
    overdue; DELAY is a deliberate deferral; CHECKED is a cleared review. None
    of them starts a run, so the caller passes only the keys at ROLL NOW.

    Args:
        history: Every snapshot written so far.
        keys: The item keys at ROLL NOW in the live reading.
        today: The day of the live reading.
        members: Each item's lots, by key, which the count follows across
            grouping and rolling. Without an entry the key alone is read.

    Returns:
        One run per key; empty when *keys* is.

    """
    if not keys:
        return {}
    earlier, counted_at = current_week(history, today)
    ordered = _newest_first(earlier, counted_at)
    runs: dict[str, Run] = {}
    for key in keys:
        weeks = 1
        since = counted_at
        may_be_longer = False
        unrecorded = 0
        lots = (members or {}).get(key)
        in_latest = bool(earlier) and _was_rolling(earlier[-1], key, lots)
        reached_first = True
        for snap in ordered:
            if not _was_rolling(snap, key, lots):
                reached_first = False
                may_be_longer = _hides_roll(snap) or _renamed(snap, lots)
                break
            gap = _unrecorded_between(since, snap.as_of)
            weeks += 1 + gap
            unrecorded += gap
            since = snap.as_of
        runs[key] = Run(
            key=key,
            weeks=weeks,
            since=since,
            may_be_longer=may_be_longer,
            unrecorded_weeks=unrecorded,
            start=_run_start(
                has_digest=bool(earlier),
                in_latest=in_latest,
                reached_first=reached_first and weeks > 1,
            ),
        )
    return runs
