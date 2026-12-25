"""The digest names the close it used, and says why on a holiday (#520).

The digest runs Monday 15:30 UTC. Every instant here is pinned; the dates
are public market holidays and ordinary weeks.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from deltadewa.analysis.pricing_resolution import FeedAlarm
from deltadewa.reporting.program_report import _priced_close_line

_NEW_YORK = ZoneInfo("America/New_York")
_AUCKLAND = ZoneInfo("Pacific/Auckland")


def _digest_run(day: date) -> datetime:
    """The digest's cron time on *day*."""
    return datetime(day.year, day.month, day.day, 15, 30, tzinfo=UTC)


class TestTheMondayDigest:
    def test_an_ordinary_monday_names_friday_and_adds_nothing(self) -> None:
        line = _priced_close_line(
            date(2027, 2, 5), _digest_run(date(2027, 2, 8)), _NEW_YORK
        )

        assert line == (
            "Priced on the Friday 5 Feb 2027 close from the pricing feed."
        )

    def test_a_monday_holiday_says_it_priced_on_thursday_and_why(
        self,
    ) -> None:
        line = _priced_close_line(
            date(2027, 1, 14), _digest_run(date(2027, 1, 18)), _NEW_YORK
        )

        assert line == (
            "Monday 18 Jan 2027 is a market holiday, so Friday 15 Jan 2027's "
            "close is not yet released. Priced on the Thursday 14 Jan 2027 "
            "close from the pricing feed, the newest released."
        )

    def test_the_tuesday_after_names_friday_plainly(self) -> None:
        line = _priced_close_line(
            date(2027, 1, 15), _digest_run(date(2027, 1, 19)), _NEW_YORK
        )

        assert line == (
            "Priced on the Friday 15 Jan 2027 close from the pricing feed."
        )

    def test_a_source_that_published_sooner_needs_no_explanation(
        self,
    ) -> None:
        """The index close can hold Friday's on the Monday holiday."""
        line = _priced_close_line(
            date(2027, 1, 15), _digest_run(date(2027, 1, 18)), _NEW_YORK
        )

        assert "holiday" not in line

    def test_a_weekend_run_is_not_called_a_holiday(self) -> None:
        line = _priced_close_line(
            date(2027, 2, 4), _digest_run(date(2027, 2, 7)), _NEW_YORK
        )

        assert line.startswith("Sunday 7 Feb 2027 is a weekend day, so")


class TestALateOrFailedRefresh:
    def test_an_ordinary_monday_on_thursday_is_behind_not_a_holiday(
        self,
    ) -> None:
        line = _priced_close_line(
            date(2027, 2, 4), _digest_run(date(2027, 2, 8)), _NEW_YORK
        )

        assert line == (
            "Priced on the Thursday 4 Feb 2027 close from the pricing feed. "
            "That close is 1 session old, behind the newest close the source "
            "had released: check the refresh log."
        )

    def test_behind_on_a_holiday_is_reported_as_behind(self) -> None:
        line = _priced_close_line(
            date(2027, 1, 12), _digest_run(date(2027, 1, 18)), _NEW_YORK
        )

        assert "2 sessions old" in line
        assert "holiday" not in line


class TestTheProgramsOwnZone:
    """The day a run is on is the program's day, not New York's."""

    def test_the_same_instant_is_a_holiday_in_one_zone_and_not_another(
        self,
    ) -> None:
        run = _digest_run(date(2027, 1, 18))
        session = date(2027, 1, 14)

        in_new_york = _priced_close_line(session, run, _NEW_YORK)
        in_auckland = _priced_close_line(session, run, _AUCKLAND)

        assert "is a market holiday" in in_new_york
        assert in_auckland == (
            "Priced on the Thursday 14 Jan 2027 close from the pricing feed."
        )


class TestTheDigestAndTheAlarmNameTheirOwnAge:
    """#657: the close's age and the feed's age are never one "N old".

    The alarm counts the older of the chain and the rate
    (``FeedAlarm.sessions``); this line counts the close, so it says "that
    close". When the chain is the older input the two ages are one number.
    """

    CLOSE = date(2027, 2, 4)
    RUN = date(2027, 2, 8)

    def test_a_lagging_rate_is_the_alarms_age_and_not_the_closes(self) -> None:
        line = _priced_close_line(self.CLOSE, _digest_run(self.RUN), _NEW_YORK)
        alarm = FeedAlarm(
            priced=True,
            sessions=4,
            session=self.CLOSE,
            rate_session=date(2027, 2, 2),
            limit=3,
        )

        assert "That close is 1 session old" in line
        assert "the rate, observed" in alarm.sentence
        assert "4 sessions old" in alarm.sentence
        assert "4 sessions" not in line

    def test_when_the_chain_is_older_the_two_ages_are_one_number(self) -> None:
        line = _priced_close_line(self.CLOSE, _digest_run(self.RUN), _NEW_YORK)
        alarm = FeedAlarm(priced=True, sessions=1, session=self.CLOSE, limit=0)

        assert "That close is 1 session old" in line
        assert "1 session old" in alarm.sentence
