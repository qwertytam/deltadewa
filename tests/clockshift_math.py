"""The clock-shift probe's arithmetic, apart from the plugin that uses it.

Importing ``tests/clockshift_plugin.py`` swaps ``datetime.datetime`` for the
whole process, so the ordinary suite cannot import it. This module swaps
nothing, so the arithmetic can be tested on pinned instants.

The rule (#528): shift the **instant**, then express it in the zone asked
for. Adding a ``timedelta`` to a time that already carries a ``ZoneInfo``
zone keeps its clock reading and changes the date, so where the zone's offset
on the target date differs from today's, "now" in New York and "now" in UTC
came out an hour apart, and sometimes a day apart as dates.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime, timedelta, tzinfo


def shifted_instant(
    now_utc: datetime,
    shift: timedelta,
    tz: tzinfo | None,
) -> datetime:
    """Return *now_utc* moved by *shift*, as ``datetime.now(tz)`` would.

    Args:
        now_utc: The real current instant, aware, in UTC.
        shift: How far to move it.
        tz: The zone asked for; ``None`` for the host's naive local time.

    Returns:
        An aware time in *tz*, or the naive local time when *tz* is ``None``.

    """
    instant = now_utc + shift
    if tz is None:
        return instant.astimezone().replace(tzinfo=None)
    return instant.astimezone(tz)
