"""The position history's health for one program: the one route (9d.3).

``/health``, the action queue (so ``/monitor``, ``/design`` and the digest's
subject) and ``history_cli check`` (which the backup job runs) each grade the
history through :func:`assess_program_history`, so they cannot disagree.
The grading itself is :mod:`deltadewa.analysis.history_health`'s; this
module only gathers its inputs from a loaded program: the files, the saved
book's lots, and the record counts the newest weekly snapshot kept.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from deltadewa.analysis.history_health import HistoryHealth, assess_history
from deltadewa.reporting.weekly_snapshot import WeeklySnapshot

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date

    from deltadewa.analysis.runs import SnapshotRecord
    from deltadewa.history_store import HistoryRecords
    from deltadewa.ips_config import IpsConfig
    from deltadewa.state import ProgramState

__all__ = ["assess_program_history", "recorded_counts"]


def recorded_counts(
    snapshots: Sequence[SnapshotRecord],
) -> HistoryRecords | None:
    """Return the newest snapshot's record counts, or ``None``.

    Only a written snapshot counts: the digest's own reading for this week
    is not one yet. A snapshot from before counts were kept has none, and an
    older one's would understate what the files have gained since.
    """
    written = [snap for snap in snapshots if isinstance(snap, WeeklySnapshot)]
    if not written:
        return None
    return max(written, key=lambda snap: snap.as_of).history_records


def assess_program_history(
    state: ProgramState,
    ips_config: IpsConfig,
    *,
    today: date,
    snapshots: Sequence[SnapshotRecord],
) -> HistoryHealth | None:
    """Grade the program's position history.

    Args:
        state: The loaded program state.
        ips_config: The program's policy, for the late-mark limit.
        today: The program's day.
        snapshots: Every weekly snapshot written so far.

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
        today=today,
        mark_late_after_days=ips_config.history.mark_late_after_days,
    )
