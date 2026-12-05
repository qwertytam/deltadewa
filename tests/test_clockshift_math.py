"""The probe's shifted "now" is one instant in every zone (#528)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from tests.clockshift_math import shifted_instant

_NEW_YORK = ZoneInfo("America/New_York")


@pytest.mark.parametrize(
    ("real", "days", "new_york_day"),
    [
        # Standard time today, daylight time on the target day: 23:20 on one
        # New York day, which is 00:20 on the next once shifted.
        (datetime(2026, 11, 28, 4, 20, tzinfo=UTC), 1000, date(2029, 8, 24)),
        # The other way round, across the spring change.
        (datetime(2027, 6, 1, 4, 20, tzinfo=UTC), 183, date(2027, 11, 30)),
    ],
)
def test_a_shift_across_a_dst_change_is_one_instant(
    real: datetime,
    days: int,
    new_york_day: date,
) -> None:
    """New York and UTC agree, on the day the moved instant falls on."""
    shift = timedelta(days=days)

    new_york = shifted_instant(real, shift, _NEW_YORK)
    utc = shifted_instant(real, shift, UTC)

    assert new_york == utc == real + shift
    assert new_york.date() == new_york_day


def test_no_zone_gives_naive_local_time() -> None:
    """As ``datetime.now()`` does, on the host's own clock."""
    real = datetime(2026, 11, 28, 4, 20, tzinfo=UTC)

    local = shifted_instant(real, timedelta(days=1), None)

    assert local.tzinfo is None
    assert local.astimezone() == real + timedelta(days=1)
