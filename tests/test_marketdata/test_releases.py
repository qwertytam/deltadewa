"""Sessions behind the newest releasable observation (#519).

Every instant here is pinned. The dates are public market holidays and
ordinary weeks, chosen for their calendars.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from deltadewa.marketdata.releases import (
    chain_sessions_behind,
    describe_sessions_behind,
    is_rate_day,
    latest_released_rate_date,
    rate_sessions_behind,
)

_NY = ZoneInfo("America/New_York")


def _ny(
    year: int, month: int, day: int, hour: int, minute: int = 0
) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=_NY)


def _refresh_time(day: date) -> datetime:
    """The morning refresh: 15:00 UTC."""
    return datetime(day.year, day.month, day.day, 15, tzinfo=UTC)


class TestChainMondayAroundTheRelease:
    """An ordinary Monday, 2027-02-08; Friday is released at 09:30."""

    def test_before_the_release_thursday_is_the_newest(self) -> None:
        assert (
            chain_sessions_behind(date(2027, 2, 4), now=_ny(2027, 2, 8, 9, 29))
            == 0
        )

    def test_from_the_release_thursday_is_one_behind(self) -> None:
        assert (
            chain_sessions_behind(date(2027, 2, 4), now=_ny(2027, 2, 8, 9, 30))
            == 1
        )

    def test_friday_is_current_from_the_release(self) -> None:
        assert (
            chain_sessions_behind(date(2027, 2, 5), now=_ny(2027, 2, 8, 9, 30))
            == 0
        )

    def test_a_weekend_adds_nothing(self) -> None:
        for day in (6, 7):
            assert (
                chain_sessions_behind(
                    date(2027, 2, 4),
                    now=_ny(2027, 2, day, 12),
                )
                == 0
            )

    def test_data_newer_than_the_rule_expects_reads_zero(self) -> None:
        """A source that publishes sooner is not "behind" by a negative."""
        assert (
            chain_sessions_behind(date(2027, 2, 5), now=_ny(2027, 2, 6, 12))
            == 0
        )


class TestChainHolidays:
    """A healthy feed reads 0 on every day it is refreshed."""

    @pytest.mark.parametrize(
        ("refreshed_on", "session"),
        [
            # Thanksgiving week, 2026.
            (date(2026, 11, 25), date(2026, 11, 24)),
            (date(2026, 11, 26), date(2026, 11, 24)),
            (date(2026, 11, 27), date(2026, 11, 25)),
            (date(2026, 11, 28), date(2026, 11, 25)),
            (date(2026, 11, 29), date(2026, 11, 25)),
            (date(2026, 11, 30), date(2026, 11, 27)),
            # 24-28 December, 2026.
            (date(2026, 12, 24), date(2026, 12, 23)),
            (date(2026, 12, 25), date(2026, 12, 23)),
            (date(2026, 12, 26), date(2026, 12, 23)),
            (date(2026, 12, 27), date(2026, 12, 23)),
            (date(2026, 12, 28), date(2026, 12, 24)),
            # A Monday holiday, 2027-01-18.
            (date(2027, 1, 17), date(2027, 1, 14)),
            (date(2027, 1, 18), date(2027, 1, 14)),
            (date(2027, 1, 19), date(2027, 1, 15)),
        ],
    )
    def test_the_newest_released_session_is_zero_behind(
        self,
        refreshed_on: date,
        session: date,
    ) -> None:
        now = _refresh_time(refreshed_on)

        assert chain_sessions_behind(session, now=now) == 0

    def test_one_missed_session_over_a_holiday_adds_one(self) -> None:
        """Monday 2026-12-28: Wednesday's close is one behind Thursday's."""
        assert (
            chain_sessions_behind(
                date(2026, 12, 23),
                now=_refresh_time(date(2026, 12, 28)),
            )
            == 1
        )

    def test_a_long_outage_counts_sessions_not_days(self) -> None:
        """21 December to 4 January is 14 days and 8 sessions."""
        assert (
            chain_sessions_behind(
                date(2026, 12, 21),
                now=_refresh_time(date(2027, 1, 5)),
            )
            == 8
        )

    def test_the_release_is_new_york_time_in_summer_too(self) -> None:
        """09:30 in New York is 13:30 UTC in summer, not 14:30."""
        monday = date(2027, 7, 12)
        thursday = date(2027, 7, 8)
        before = datetime(
            monday.year, monday.month, monday.day, 13, 29, tzinfo=UTC
        )
        after = datetime(
            monday.year, monday.month, monday.day, 13, 30, tzinfo=UTC
        )

        assert chain_sessions_behind(thursday, now=before) == 0
        assert chain_sessions_behind(thursday, now=after) == 1

    def test_a_naive_instant_is_refused(self) -> None:
        with pytest.raises(ValueError, match="timezone-aware"):
            chain_sessions_behind(date(2027, 2, 5), now=datetime(2027, 2, 8))


class TestRateRelease:
    """A day's yield counts as released at 17:00 the next publication day."""

    def test_before_five_the_previous_publication_stands(self) -> None:
        assert latest_released_rate_date(_ny(2027, 2, 9, 16, 59)) == date(
            2027,
            2,
            5,
        )

    def test_from_five_yesterday_is_out(self) -> None:
        assert latest_released_rate_date(_ny(2027, 2, 9, 17, 0)) == date(
            2027,
            2,
            8,
        )

    @pytest.mark.parametrize(
        ("refreshed_on", "observed"),
        [
            # Monday morning: Friday's yield is posted Monday afternoon.
            (date(2027, 2, 8), date(2027, 2, 4)),
            (date(2027, 2, 9), date(2027, 2, 5)),
            # Thanksgiving week.
            (date(2026, 11, 26), date(2026, 11, 24)),
            (date(2026, 11, 27), date(2026, 11, 24)),
            (date(2026, 11, 30), date(2026, 11, 25)),
            # 24-28 December.
            (date(2026, 12, 24), date(2026, 12, 22)),
            (date(2026, 12, 25), date(2026, 12, 23)),
            (date(2026, 12, 28), date(2026, 12, 23)),
            # A Monday holiday.
            (date(2027, 1, 18), date(2027, 1, 14)),
            (date(2027, 1, 19), date(2027, 1, 14)),
        ],
    )
    def test_the_morning_refresh_reads_zero_behind(
        self,
        refreshed_on: date,
        observed: date,
    ) -> None:
        now = _refresh_time(refreshed_on)

        assert latest_released_rate_date(now) == observed
        assert rate_sessions_behind(observed, now=now) == 0

    def test_one_missed_observation_adds_one(self) -> None:
        assert (
            rate_sessions_behind(
                date(2027, 2, 3),
                now=_refresh_time(date(2027, 2, 8)),
            )
            == 1
        )


class TestTheTwoCalendarsDiffer:
    """Why a rate is not counted on the stock exchange's calendar."""

    def test_the_bond_market_is_closed_on_veterans_day(self) -> None:
        wednesday = date(2026, 11, 11)

        assert not is_rate_day(wednesday)
        # Tuesday's yield is not a day behind, and the 11th never counts.
        assert (
            rate_sessions_behind(
                date(2026, 11, 10),
                now=_ny(2026, 11, 12, 18),
            )
            == 0
        )
        # The NYSE traded that day, so a chain from the 10th is behind.
        assert (
            chain_sessions_behind(
                date(2026, 11, 10),
                now=_ny(2026, 11, 12, 18),
            )
            == 1
        )

    def test_good_friday_has_no_yield_though_the_fed_is_open(self) -> None:
        good_friday = date(2027, 3, 26)

        assert not is_rate_day(good_friday)
        assert latest_released_rate_date(_ny(2027, 3, 29, 17)) == date(
            2027,
            3,
            25,
        )


class TestWords:
    def test_the_unit_is_always_named(self) -> None:
        assert describe_sessions_behind(0) == "0 sessions behind"
        assert describe_sessions_behind(1) == "1 session behind"
        assert (
            describe_sessions_behind(4, limit=3)
            == "4 sessions behind (limit 3)"
        )
