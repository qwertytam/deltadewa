"""How many sessions behind a fed value is (#519).

A value's age is **not** counted in calendar days: a weekend, a holiday and
the hours before a source publishes add days on which no newer value could
exist. It is counted as the observations *after* the value's own date that
the source could already have released. A healthy feed reads 0, and a
missed session adds 1.

Each source has its own rule for which observations it could have released
at an instant:

- **The option chain** (and the index close, the backup source for spot):
  NYSE sessions, each released at 09:30 New York on the next trading day
  (:func:`~deltadewa.marketdata.marketdata_chain.latest_closed_session`).
  A source that publishes sooner has data newer than the rule expects,
  which reads 0.
- **A FRED Treasury yield**: bond-market days. The observation for day ``D``
  counts as released at 17:00 New York on the first Federal Reserve
  business day after ``D``. FRED appears to post it in mid-afternoon; the
  rule is deliberately later, because a late release time costs nothing (a
  value already published reads 0) while an early one would make a healthy
  feed read 1 behind.

The two use different calendars on purpose: the NYSE trades on days the bond
market is closed (Columbus Day, Veterans Day), and the Federal Reserve is
open on some days the bond market is not.

Pure: every function takes the instant it is asked about. Nothing here reads
a clock.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Final
from zoneinfo import ZoneInfo

import QuantLib as QtLib

from deltadewa.formatters.values import format_count
from deltadewa.marketdata.chain import is_trading_day
from deltadewa.marketdata.marketdata_chain import latest_closed_session

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = [
    "chain_sessions_behind",
    "describe_sessions_behind",
    "is_rate_day",
    "latest_released_rate_date",
    "previous_trading_day",
    "rate_sessions_behind",
]

_NEW_YORK: Final[ZoneInfo] = ZoneInfo("America/New_York")
_BOND_MARKET: Final[QtLib.Calendar] = QtLib.UnitedStates(
    QtLib.UnitedStates.GovernmentBond,
)
_FEDERAL_RESERVE: Final[QtLib.Calendar] = QtLib.UnitedStates(
    QtLib.UnitedStates.FederalReserve,
)

#: New York time from which a day's FRED publication counts as out.
_RATE_RELEASE: Final[time] = time(17, 0)


def _ql_date(day: date) -> QtLib.Date:
    return QtLib.Date(day.day, day.month, day.year)


def is_rate_day(day: date) -> bool:
    """Whether the US bond market has a Treasury yield for *day*."""
    return bool(_BOND_MARKET.isBusinessDay(_ql_date(day)))


def _is_publication_day(day: date) -> bool:
    return bool(_FEDERAL_RESERVE.isBusinessDay(_ql_date(day)))


def _previous(day: date, matches: Callable[[date], bool]) -> date:
    """Return the last day before *day* that *matches*."""
    day -= timedelta(days=1)
    while not matches(day):
        day -= timedelta(days=1)
    return day


def previous_trading_day(day: date) -> date:
    """Return the last NYSE session before *day*."""
    return _previous(day, is_trading_day)


def latest_released_rate_date(now: datetime) -> date:
    """Return the newest rate observation that could be released at *now*.

    The latest publication that has gone out is today's from 17:00 New York
    on a Federal Reserve business day, else the previous one. It carries
    every bond-market day before its own date.

    Raises:
        ValueError: If *now* is naive.

    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    local = now.astimezone(_NEW_YORK)
    published_on = local.date()
    if not _is_publication_day(published_on) or local.time() < _RATE_RELEASE:
        published_on = _previous(published_on, _is_publication_day)
    return _previous(published_on, is_rate_day)


def _count_after(
    observed: date,
    newest: date,
    matches: Callable[[date], bool],
) -> int:
    """Count the matching days after *observed* up to *newest* inclusive."""
    count = 0
    day = newest
    while day > observed:
        if matches(day):
            count += 1
        day -= timedelta(days=1)
    return count


def chain_sessions_behind(observed: date, *, now: datetime) -> int:
    """Return how many releasable NYSE sessions are newer than *observed*.

    The rule for the option chain and the index close.

    Args:
        observed: The session the value is from.
        now: The instant it is graded at (aware).

    Returns:
        0 for the newest releasable session or anything newer.

    Raises:
        ValueError: If *now* is naive.

    """
    return _count_after(observed, latest_closed_session(now), is_trading_day)


def rate_sessions_behind(observed: date, *, now: datetime) -> int:
    """Return how many releasable rate observations are newer than *observed*.

    Args:
        observed: The observation date of the yield.
        now: The instant it is graded at (aware).

    Returns:
        0 for the newest releasable observation or anything newer.

    Raises:
        ValueError: If *now* is naive.

    """
    return _count_after(observed, latest_released_rate_date(now), is_rate_day)


def describe_sessions_behind(behind: int, *, limit: int | None = None) -> str:
    """Return *behind* in words, with its unit and, if given, the limit."""
    text = f"{format_count(behind, 'session')} behind"
    return text if limit is None else f"{text} (limit {limit})"
