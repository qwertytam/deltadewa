"""Calendar months in the program clock (#651).

The roll window is counted in calendar months before each leg's own expiry,
so six months before a 31 August expiry is the last day of February, and a
window is not the same number of days for every leg. Every date here is
invented to exercise one rule.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from deltadewa.clock import (
    days_in_months_before,
    months_after,
    months_before,
    months_between,
)
from deltadewa.formatters.values import format_months


class TestMonthsAfter:
    """Whole calendar months forward, clamped to the month's last day."""

    @pytest.mark.parametrize(
        ("start", "months", "expected"),
        [
            (date(2026, 1, 15), 1, date(2026, 2, 15)),
            (date(2026, 1, 31), 1, date(2026, 2, 28)),
            (date(2028, 1, 31), 1, date(2028, 2, 29)),
            (date(2026, 11, 30), 3, date(2027, 2, 28)),
            (date(2026, 12, 15), 12, date(2027, 12, 15)),
        ],
    )
    def test_the_same_day_of_the_month_or_its_last(
        self,
        start: date,
        months: int,
        expected: date,
    ) -> None:
        assert months_after(start, months) == expected


class TestDaysInMonthsBefore:
    """The span a number of calendar months covers, ending on a day."""

    def test_whole_months_are_counted_on_the_calendar(self) -> None:
        # 15 Sep 2026 to 15 Mar 2027.
        assert days_in_months_before(date(2027, 3, 15), 6.0) == pytest.approx(
            181.0
        )

    def test_the_same_months_cover_a_different_span_for_another_expiry(
        self,
    ) -> None:
        # 15 Oct 2026 to 15 Apr 2027.
        assert days_in_months_before(date(2027, 4, 15), 6.0) == pytest.approx(
            182.0
        )

    def test_a_month_end_clamps_to_the_last_day_of_the_earlier_month(
        self,
    ) -> None:
        # Six months before 31 Aug 2027 is 28 Feb 2027, 184 days earlier.
        assert days_in_months_before(date(2027, 8, 31), 6.0) == pytest.approx(
            184.0
        )

    def test_a_fraction_is_that_share_of_the_month_before(self) -> None:
        # 4 months before 15 Sep 2026 is 15 May: 123 days. Half of the
        # 30-day month before that (15 Apr to 15 May) is 15 more.
        assert days_in_months_before(date(2026, 9, 15), 4.5) == pytest.approx(
            138.0
        )

    def test_zero_months_is_no_days(self) -> None:
        assert days_in_months_before(date(2026, 9, 15), 0.0) == pytest.approx(
            0.0
        )

    def test_a_negative_span_is_refused(self) -> None:
        with pytest.raises(ValueError, match="months"):
            days_in_months_before(date(2026, 9, 15), -1.0)


class TestMonthsBefore:
    """The opening day of a window: a whole day, floored."""

    def test_whole_months(self) -> None:
        assert months_before(date(2027, 3, 15), 6.0) == date(2026, 9, 15)

    def test_a_month_end_clamps(self) -> None:
        assert months_before(date(2027, 8, 31), 6.0) == date(2027, 2, 28)

    def test_a_fraction_floors_to_a_whole_day(self) -> None:
        # 4.5 months before 15 Sep 2026 is 138 days: 30 Apr 2026.
        assert months_before(date(2026, 9, 15), 4.5) == date(2026, 4, 30)
        # 4.55 months before 15 Mar 2027: 4 months (15 Nov 2026, 120 days)
        # and 0.55 of the 31-day month before it, 17.05 days; floored.
        span = days_in_months_before(date(2027, 3, 15), 4.55)
        assert months_before(date(2027, 3, 15), 4.55) == date(
            2027,
            3,
            15,
        ) - timedelta(days=int(span))

    def test_a_float_that_is_a_whole_day_does_not_lose_one(self) -> None:
        """4.1 less 4 is 0.0999999999999996: three days, not two."""
        # 4 months before 15 Apr 2027 is 15 Dec 2026 (121 days); the month
        # before that has 30 days.
        assert months_before(date(2027, 4, 15), 4.1) == date(2027, 4, 15) - (
            timedelta(days=124)
        )


class TestMonthsBetween:
    """The inverse: calendar months from one day to a later one."""

    def test_whole_months(self) -> None:
        assert months_between(date(2026, 9, 15), date(2027, 3, 15)) == (
            pytest.approx(6.0)
        )

    def test_a_part_month_is_a_share_of_the_month_before_the_end(self) -> None:
        assert months_between(date(2026, 4, 30), date(2026, 9, 15)) == (
            pytest.approx(4.5)
        )

    @pytest.mark.parametrize(
        ("start", "end"),
        [
            (date(2026, 9, 15), date(2026, 9, 15)),
            (date(2026, 9, 16), date(2026, 9, 15)),
        ],
    )
    def test_no_time_is_no_months(self, start: date, end: date) -> None:
        assert months_between(start, end) == pytest.approx(0.0)

    @pytest.mark.parametrize("months", [1.0, 2.5, 6.0, 9.0, 13.5])
    def test_it_inverts_months_before(self, months: float) -> None:
        end = date(2027, 6, 18)

        assert months_between(months_before(end, months), end) == (
            pytest.approx(months, abs=0.05)
        )


class TestFormatMonths:
    """A span in months, whole or not."""

    def test_a_whole_count(self) -> None:
        assert format_months(6.0) == "6 months"
        assert format_months(1.0) == "1 month"

    def test_a_fraction_keeps_its_decimals(self) -> None:
        assert format_months(4.55) == "4.55 months"
