"""The position history's health for one program: the one route (9d.3).

``/health``, the action queue (so ``/monitor``, ``/design`` and the digest's
subject) and ``history_cli check`` (which the backup job runs) each grade the
history through :func:`assess_program_history`, so they cannot disagree.
The grading itself is :mod:`deltadewa.analysis.history_health`'s; this
module only gathers its inputs from a loaded program: the files, the saved
book's lots, and the record counts the newest weekly snapshot kept.

``/health`` must stay O(1) per request (``app/health_checks.py``), so it
reads through :class:`HistoryHealthCache`, which keeps one assessment until
a history file, the snapshot directory, the saved book or the day changes:
a ``stat`` per file, and a fresh assessment only when one of them moved.
"""

from __future__ import annotations

import threading
from datetime import date
from typing import TYPE_CHECKING

from deltadewa.analysis.history_health import (
    HistoryHealth,
    assess_history,
    unchecked_loss,
)
from deltadewa.reporting.weekly_snapshot import (
    WeeklySnapshot,
    read_snapshot_history,
    snapshot_dir,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from deltadewa.analysis.runs import SkippedSnapshot, SnapshotRecord
    from deltadewa.history_store import HistoryRecords
    from deltadewa.ips_config import IpsConfig
    from deltadewa.state import ProgramState

__all__ = [
    "HistoryHealthCache",
    "assess_program_history",
    "recorded_counts",
    "unchecked_loss_note",
]


def recorded_counts(
    snapshots: Sequence[SnapshotRecord],
) -> HistoryRecords | None:
    """Return the newest snapshot's record counts, or ``None``.

    Only a written snapshot counts: the digest's own reading for this week
    is not one yet. A snapshot from before counts were kept has none, and an
    older one's would understate what the files have gained since.
    """
    written = _written(snapshots)
    if not written:
        return None
    return max(written, key=lambda snap: snap.as_of).history_records


def _written(snapshots: Sequence[SnapshotRecord]) -> list[WeeklySnapshot]:
    return [snap for snap in snapshots if isinstance(snap, WeeklySnapshot)]


def unchecked_loss_note(snapshots: Sequence[SnapshotRecord]) -> str | None:
    """Say, for beside the queue, that lost records cannot be looked for."""
    why = unchecked_loss(
        recorded_counts(snapshots),
        snapshot_read=bool(_written(snapshots)),
    )
    return None if why is None else f"{why[0].upper()}{why[1:]}."


def assess_program_history(
    state: ProgramState,
    ips_config: IpsConfig | None,
    *,
    today: date,
    snapshots: Sequence[SnapshotRecord],
    skipped_snapshots: Sequence[SkippedSnapshot] = (),
) -> HistoryHealth | None:
    """Grade the program's position history.

    Args:
        state: The loaded program state.
        ips_config: The program's policy, for the late-mark limit; without
            one, a late mark is not graded and every other condition is.
        today: The program's day.
        snapshots: Every weekly snapshot written so far.
        skipped_snapshots: The snapshot files that could not be read.

    Returns:
        The findings, or ``None`` when this program keeps no history.

    """
    store = state.history
    if store is None:
        return None
    return assess_history(
        store.inspect(),
        positions=state.record.legs,
        recorded=recorded_counts(snapshots),
        snapshot_read=bool(_written(snapshots)),
        today=today,
        skipped_snapshots=skipped_snapshots,
        mark_late_after_days=(
            None
            if ips_config is None
            else ips_config.history.mark_late_after_days
        ),
    )


def _stat(path: Path) -> tuple[int, int, int] | None:
    """Return a file's change time, modification time and size, or ``None``.

    The change time moves with a ``chmod`` or a rename, which leave the
    other two alone, so a file made unreadable is seen on the next request.
    """
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_ctime_ns, stat.st_mtime_ns, stat.st_size


def _snapshot_stats(
    export_dir: Path,
) -> tuple[tuple[str, tuple[int, int, int] | None], ...]:
    """Return each weekly snapshot file's name, modification time and size."""
    return tuple(
        (path.name, _stat(path))
        for path in sorted(snapshot_dir(export_dir).glob("snapshot-*.json"))
    )


class HistoryHealthCache:
    """One assessment of the history, kept until something it read changes.

    Keyed on each history file's modification time and size, each weekly
    snapshot file's (a snapshot damaged in place leaves its directory's time
    alone), the saved book (compared by its contents) and the day, so a
    write by any process, or midnight, is seen on the next request. A year
    of snapshots is about fifty ``stat`` calls.
    """

    def __init__(self) -> None:
        """Start empty: the first read assesses."""
        self._lock = threading.Lock()
        self._key: tuple[object, ...] | None = None
        self._value: HistoryHealth | None = None

    def read(
        self,
        state: ProgramState,
        ips_config: IpsConfig,
        *,
        today: date,
    ) -> HistoryHealth | None:
        """Return the assessment, re-assessing only when its inputs moved.

        Raises:
            Exception: Whatever the assessment raises; the caller guards.

        """
        store = state.history
        if store is None:
            return None
        export_dir = state.state_path.parent
        key = (
            _stat(store.events_path),
            _stat(store.marks_path),
            _stat(store.decisions_path),
            _snapshot_stats(export_dir),
            state.record,
            today,
        )
        with self._lock:
            if key == self._key:
                return self._value
        read = read_snapshot_history(export_dir, before=date.max)
        value = assess_program_history(
            state,
            ips_config,
            today=today,
            snapshots=read.snapshots,
            skipped_snapshots=read.skipped,
        )
        with self._lock:
            self._key, self._value = key, value
        return value
