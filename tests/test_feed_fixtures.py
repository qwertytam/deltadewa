"""The feed fixtures' own date arithmetic, pinned on the dates it broke on."""

from __future__ import annotations

from datetime import datetime

import pytest

from deltadewa.clock import DEFAULT_PROGRAM_TIMEZONE
from deltadewa.marketdata.releases import chain_sessions_behind
from tests.feed_fixtures import instant_past_the_feed_limit, session_of


@pytest.mark.parametrize(
    "now",
    [
        # Christmas and New Year inside the following ten calendar days.
        datetime(2026, 12, 24, 7, 0, tzinfo=DEFAULT_PROGRAM_TIMEZONE),
        # A Friday before the 09:30 release, with a Monday holiday ahead.
        datetime(2027, 1, 15, 7, 0, tzinfo=DEFAULT_PROGRAM_TIMEZONE),
        # The instant the nightly +1000 day run failed on (#574).
        datetime(2029, 8, 31, 7, 51, tzinfo=DEFAULT_PROGRAM_TIMEZONE),
        # A weekend, when today's chain is already an earlier session's.
        datetime(2027, 3, 6, 23, 0, tzinfo=DEFAULT_PROGRAM_TIMEZONE),
    ],
    ids=["two holidays", "before release", "nightly run", "weekend"],
)
@pytest.mark.parametrize("limit", [1, 3])
def test_the_instant_is_past_the_feed_limit(
    now: datetime,
    limit: int,
) -> None:
    later = instant_past_the_feed_limit(limit=limit, now=now)

    assert chain_sessions_behind(session_of(now), now=later) > limit
