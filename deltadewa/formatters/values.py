"""Reader-facing dates and figures: the one module that words them (#594).

Every date and figure a person reads goes through here, so one day and one
amount read the same on `/monitor`, `/design` and the digest. Stored values,
form inputs, filenames, keys and log lines keep ISO and are not this
module's: ``tests/test_reader_formats.py`` holds that line.

Rules the functions apply:

- A date reads ``6 Dec 2026``. Names come from fixed tables, never from
  ``strftime``, which follows the server's locale.
- A percentage is given as a percent number, never a fraction, and its caller
  says what it is a percentage of (``of=None`` only where the sentence or the
  column header already says).
- A sign leads the currency mark, and what rounds to nothing is unsigned.
- "days" are calendar days and "sessions" are trading sessions.

Pure: no clock, no Dash, no pandas.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import date

_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)
_WEEKDAYS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)

#: What a money figure is per, passed as ``per=``.
PER_DAY = "a day"
PER_YEAR = "a year"
PER_VOL_POINT = "per vol point"
#: The unit of the book's gamma.
GAMMA_UNIT = "delta per SPX point"

_COMPACT_UNITS: tuple[tuple[float, str], ...] = (
    (1_000_000_000, "B"),
    (1_000_000, "M"),
    (1_000, "K"),
)


def format_date(day: date | None) -> str:
    """Return *day* as a reader sees it: ``6 Dec 2026``.

    No date reads as ``—``, the program's word for nothing to show.
    """
    if day is None:
        return "\u2014"
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


def format_day(day: date) -> str:
    """Return *day* with its weekday: ``Monday 8 Mar 2027``."""
    return f"{_WEEKDAYS[day.weekday()]} {format_date(day)}"


def _split_sign(
    value: float, places: int, *, signed: bool
) -> tuple[str, float]:
    """Return the sign to print and the rounded magnitude."""
    rounded = round(value, places)
    if rounded < 0:
        return "-", -rounded
    return ("+" if signed and rounded > 0 else ""), abs(rounded)


def format_number(
    value: float,
    *,
    places: int = 0,
    signed: bool = False,
) -> str:
    """Return a bare number, for a place whose header states the unit.

    Args:
        value: The number.
        places: Decimal places.
        signed: Lead a positive value with ``+``.

    """
    sign, magnitude = _split_sign(value, places, signed=signed)
    return f"{sign}{magnitude:,.{places}f}"


def format_pct(
    value: float,
    *,
    of: str | None,
    places: int = 1,
    signed: bool = False,
) -> str:
    """Return a percentage: ``2.8% of notional``.

    Args:
        value: A percent number (``12.3`` for 12.3%), never a fraction.
        of: What it is a percentage of. ``None`` only where the sentence or
            the column header already says.
        places: Decimal places.
        signed: Lead a positive value with ``+``.

    """
    text = f"{format_number(value, places=places, signed=signed)}%"
    return text if of is None else f"{text} of {of}"


def format_pp(
    value: float,
    *,
    of: str | None = None,
    places: int = 1,
    signed: bool = True,
) -> str:
    """Return a difference between percentages: ``+1.2 pp of OTM``."""
    text = f"{format_number(value, places=places, signed=signed)} pp"
    return text if of is None else f"{text} of {of}"


def _compact_parts(value: float) -> tuple[float, str, int]:
    """Split a magnitude into (scaled, suffix, places) at 3 sig figs.

    The unit is picked from the *rounded* magnitude: 999,500 rounds to
    1,000,000 and reads ``1.00M``, not ``1000K``.
    """
    rounded = value
    if value:
        factor: float = 10 ** (2 - math.floor(math.log10(abs(value))))
        rounded = round(value * factor) / factor
    divisor, suffix = next(
        ((d, s) for d, s in _COMPACT_UNITS if abs(rounded) >= d),
        (1, ""),
    )
    scaled = rounded / divisor
    places = 0 if abs(scaled) >= 100 else (1 if abs(scaled) >= 10 else 2)
    return scaled, suffix, places


def format_money(
    value: float,
    *,
    per: str | None = None,
    signed: bool = False,
    compact: bool = False,
    places: int = 0,
) -> str:
    """Return a dollar amount: ``-$1,234 a year``.

    Args:
        value: Dollars.
        per: What the amount is per (:data:`PER_YEAR` and so on).
        signed: Lead a positive amount with ``+``.
        compact: Three significant figures with K, M or B, for a headline.
            *places* is then ignored.
        places: Decimal places.

    """
    suffix = ""
    if compact:
        scaled, suffix, places = _compact_parts(abs(value))
        value = math.copysign(scaled, value)
    sign, magnitude = _split_sign(value, places, signed=signed)
    text = f"{sign}${magnitude:,.{places}f}{suffix}"
    return text if per is None else f"{text} {per}"


def format_carry_cost(theta_annual: float, *, compact: bool = False) -> str:
    """Return a year's theta as what holding costs, or what it earns.

    Theta is negative when holding costs money, so every surface that shows
    the year's figure says it one way: ``$1,234 a year``, or
    ``$1,234 a year earned``.

    Args:
        theta_annual: The book's theta over a year, signed.
        compact: As :func:`format_money`.

    """
    earned = round(theta_annual) > 0
    text = format_money(abs(theta_annual), per=PER_YEAR, compact=compact)
    return f"{text} earned" if earned else text


def format_price(value: float, *, signed: bool = False) -> str:
    """Return an option price or premium per unit: ``$12.34``."""
    return format_money(value, places=2, signed=signed)


def format_index(value: float, *, places: int = 0) -> str:
    """Return an SPX level or strike: ``4,000``.

    Said beside "strike" or "SPX", which is its unit.
    """
    return format_number(value, places=places)


def format_strike(value: float) -> str:
    """Return a contract's strike exactly: ``4,150``, ``450.50``."""
    return format_number(value, places=0 if float(value).is_integer() else 2)


def format_count(
    count: float,
    noun: str,
    *,
    signed: bool = False,
    plural: str | None = None,
) -> str:
    """Return a count with what it counts: ``3 contracts``, ``1 lot``.

    Args:
        count: A whole number.
        noun: The singular noun.
        signed: Lead a positive count with ``+``.
        plural: The plural, where adding ``s`` is wrong.

    """
    shown = format_number(count, signed=signed)
    word = noun if abs(round(count)) == 1 else (plural or f"{noun}s")
    return f"{shown} {word}"


def format_days(days: int) -> str:
    """Return a count of calendar days: ``42 days``."""
    return format_count(days, "day")


def format_sessions(
    sessions: int,
    *,
    old: bool = False,
    limit: int | None = None,
) -> str:
    """Return a count of trading sessions: ``7 sessions old (limit 5)``.

    Args:
        sessions: The count.
        old: Say it is an age.
        limit: The policy limit it is read against.

    """
    text = format_count(sessions, "session")
    if old:
        text = f"{text} old"
    return text if limit is None else f"{text} (limit {limit})"


def format_multiple(value: float, *, places: int = 1) -> str:
    """Return a ratio of one amount to another: ``8.1`` and a times sign."""
    return f"{format_number(value, places=places)}\u00d7"


def format_ordinal(n: int) -> str:
    """Render a whole number as an English ordinal: ``1st``, ``12th``, ``22nd``.

    The suffix follows the English rule: ``1st``/``2nd``/``3rd``, but
    ``11th``/``12th``/``13th`` and ``21st``/``22nd``. The one implementation,
    for a percentile rank (:func:`format_ordinal_percentile`) and a week count
    ("3rd week") alike.

    Examples:
        >>> format_ordinal(1)
        '1st'
        >>> format_ordinal(12)
        '12th'
        >>> format_ordinal(103)
        '103rd'

    """
    if 11 <= n % 100 <= 13:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def format_ordinal_percentile(fraction: float) -> str:
    """Render a 0-1 percentile rank as an English ordinal, e.g. ``"88th"``.

    Rounds half up to a whole percentile, then picks the suffix by
    :func:`format_ordinal` (8c, N5).

    Args:
        fraction: Percentile rank as a 0-1 fraction (e.g. ``0.877``).

    Returns:
        The ordinal, without the word "percentile".

    """
    return format_ordinal(math.floor(fraction * 100 + 0.5))


def format_number_auto_precision(value: float) -> str:
    """Format a number with precision that adapts to magnitude.

    Automatically selects decimal places based on the absolute value:
    - >= 1,000,000: no decimals, with commas (e.g., "1,234,567")
    - >= 10,000: no decimals, with commas (e.g., "12,345")
    - >= 100: 2 decimals (e.g., "123.45")
    - >= 10: 3 decimals (e.g., "12.345")
    - >= 0.1: 4 decimals (e.g., "0.1234")
    - < 0.1: 6 decimals (e.g., "0.001234")

    Args:
        value: Numeric value to format

    Returns:
        Formatted string with appropriate precision

    """
    abs_val = abs(value)
    if abs_val >= 1_000_000 or abs_val >= 10_000:
        return f"{value:,.0f}"
    if abs_val >= 100:
        return f"{value:,.2f}"
    if abs_val >= 10:
        return f"{value:.3f}"
    if abs_val >= 0.1:
        return f"{value:.4f}"
    return f"{value:.6f}"
