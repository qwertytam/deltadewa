"""Scalar Value Formatters for Options Dashboard.

This module provides consistent formatting functions for scalar values:
- Currency formatting (format_currency, format_currency_for_axis)
- Percentage formatting (format_percentage, format_percentage_for_axis)
- Number formatting (format_number, format_number_auto_precision)
- Greek value formatting (format_greek_value)
- Spot price with percentage change (format_spot_with_pct)

All formatters in this module are self-contained with no dependencies
on other formatter submodules.
"""

from __future__ import annotations

import math
from typing import Any, cast

import pandas as pd


def format_currency(
    value: int | float,
    compact: bool = False,
    precision: int = 2,
    show_sign: bool = False,
) -> str:
    """Unified currency formatting - SINGLE SOURCE OF TRUTH.

    Args:
        value: Numeric value to format
        compact: Use K/M/B notation for large values
        precision: Decimal places (ignored if compact and value >= 1000)
        show_sign: Include + for positive values

    Returns:
        Formatted currency string

    Compact thresholds (standardized):
        - < 1,000: $X.XX
        - < 1,000,000: $X.XXK
        - < 1,000,000,000: $X.XXM
        - >= 1,000,000,000: $X.XXB

    Examples:
        >>> format_currency(1234.56)
        '$1,234.56'
        >>> format_currency(1234567.89, compact=True)
        '$1.23M'
        >>> format_currency(1234.56, show_sign=True)
        '+$1,234.56'

    """
    if not compact:
        sign = "+" if show_sign and value > 0 else ""
        return f"{sign}${value:,.{precision}f}"

    abs_val = abs(value)
    sign = "-" if value < 0 else ("+" if show_sign and value > 0 else "")

    if abs_val < 10_000:
        return f"{sign}${abs_val:,.{precision}f}"
    if abs_val < 1_000_000:
        return f"{sign}${abs_val / 1_000:.{precision}f}K"
    if abs_val < 1_000_000_000:
        return f"{sign}${abs_val / 1_000_000:.{precision}f}M"
    return f"{sign}${abs_val / 1_000_000_000:.{precision}f}B"


def format_signed_dollars(value: float) -> str:
    """Format *value* as signed whole dollars: ``+$45,000``, ``-$12,300``.

    The sign leads the currency mark, and an amount that rounds to nothing
    reads ``+$0``.
    """
    rounded = round(value)
    return f"{'+' if rounded >= 0 else '-'}${abs(rounded):,.0f}"


def format_currency_for_axis(x: float, pos: int | None = None) -> str:
    """Format a currency tick label (``FuncFormatter`` call signature).

    .. note::

       **No product caller since #312.** This was a matplotlib
       ``FuncFormatter`` callback for the retired matplotlib charts;
       the Plotly charts format their own ticks. Kept, with its test,
       as a plain ``(value, pos) -> str`` formatter rather than
       deleted: nothing in it depends on matplotlib.

    Args:
        x: Value to format
        pos: Position (for FuncFormatter compatibility, unused)

    Returns:
        Formatted currency string

    Formatting rules:
        - Values < $10k: $X,XXX
        - Values < $10M: $XXXk
        - Values >= $10M: $X.XM

    """
    _ = pos  # Unused parameter
    if abs(x) < 10_000:
        return f"${x:,.0f}"
    if abs(x) < 10_000_000:
        return f"${x / 1_000:,.0f}k"
    return f"${x / 1_000_000:,.1f}M"


def format_percentage(
    value: float,
    decimals: int = 2,
    from_decimal: bool = True,
    show_sign: bool = False,
) -> str:
    """Unified percentage formatting.

    Args:
        value: Value to format
        decimals: Number of decimal places (default: 2)
        from_decimal: If True, value is decimal (0.1523 = 15.23%)
                     If False, value is already percentage (15.23 = 15.23%)
        show_sign: Include + for positive values

    Returns:
        Formatted percentage string

    Examples:
        >>> format_percentage(0.1523)
        '15.23%'
        >>> format_percentage(0.1523, decimals=1)
        '15.2%'
        >>> format_percentage(15.23, from_decimal=False)
        '15.23%'

    """
    pct_value = value * 100 if from_decimal else value
    sign = "+" if show_sign and pct_value > 0 else ""
    return f"{sign}{pct_value:.{decimals}f}%"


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

    Rounds half up to a whole percentile, then picks the suffix by the
    English rule — ``1st``/``2nd``/``3rd``, but ``11th``/``12th``/``13th``
    and ``21st``/``22nd`` — rather than a bare ``"th"``, which read
    ``"1th"``/``"2th"``/``"21th"`` before this helper existed (8c, N5).

    Args:
        fraction: Percentile rank as a 0-1 fraction (e.g. ``0.877``).

    Returns:
        The ordinal, without the word "percentile".

    Examples:
        >>> format_ordinal_percentile(0.877)
        '88th'
        >>> format_ordinal_percentile(0.21)
        '21st'
        >>> format_ordinal_percentile(0.12)
        '12th'

    """
    return format_ordinal(math.floor(fraction * 100 + 0.5))


def format_percentage_for_axis(x: float, pos: int | None = None) -> str:
    """Format a percentage tick label (``FuncFormatter`` call signature).

    .. note::

       **No product caller since #312.** This was a matplotlib
       ``FuncFormatter`` callback for the retired matplotlib charts;
       the Plotly charts format their own ticks. Kept, with its test,
       as a plain ``(value, pos) -> str`` formatter rather than
       deleted: nothing in it depends on matplotlib.

    Args:
        x: Value to format (in decimal form, e.g., 0.25 = 25%)
        pos: Position (for FuncFormatter compatibility, unused)

    Returns:
        Formatted percentage string

    """
    _ = pos  # Unused parameter
    return f"{x * 100:.0f}%"


def format_number(
    value: int | float,
    decimals: int = 2,
    thousands_sep: bool = True,
    compact: bool = False,
) -> str:
    """Unified number formatting.

    Args:
        value: Numeric value to format
        decimals: Number of decimal places (default: 2)
        thousands_sep: Whether to use thousands separator (default: True)
        compact: Use K/M/B notation for large values (default: False)

    Returns:
        Formatted number string

    Examples:
        >>> format_number(1234.5678)
        '1,234.57'
        >>> format_number(1234.5678, decimals=4)
        '1,234.5678'
        >>> format_number(1234567, compact=True)
        '1.23M'

    """
    if compact:
        # Reuse currency formatting logic but remove the $
        return format_currency(value, compact=True, precision=decimals).replace(
            "$",
            "",
        )

    if thousands_sep:
        return f"{value:,.{decimals}f}"
    return f"{value:.{decimals}f}"


def format_greek_value(
    value: float,
    greek: str = "delta",
    compact: bool = True,
) -> str:
    """Greek-specific formatting with appropriate precision.

    Args:
        value: Greek value to format
        greek: Greek name (delta, gamma, vega, theta, rho)
        compact: Use compact notation for large values

    Returns:
        Formatted Greek value string

    Precision by Greek:
        - Delta: 4 decimals
        - Gamma: 6 decimals
        - Vega: 2 decimals
        - Theta: 2 decimals
        - Rho: 4 decimals

    """
    greek_lower = greek.lower()

    # Define precision by Greek
    precision_map = {
        "delta": 4,
        "gamma": 6,
        "vega": 2,
        "theta": 2,
        "rho": 4,
    }

    decimals = precision_map.get(greek_lower, 2)

    if compact and abs(value) >= 1000:
        return format_number(value, decimals=2, compact=True)
    return format_number(value, decimals=decimals, thousands_sep=True)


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


def format_spot_with_pct(
    x: float,
    current_spot: float,
    pos: int | None = None,
) -> str:
    """Format spot price with percentage change for axis labels.

    .. note::

       **No product caller since #312.** This was a matplotlib
       ``FuncFormatter`` callback for the retired matplotlib charts;
       the Plotly charts format their own ticks. Kept, with its test,
       as a plain ``(value, pos) -> str`` formatter rather than
       deleted: nothing in it depends on matplotlib.

    Note: Parameter order (x, current_spot, pos) is intentional for clarity
          when used with lambda/partial.

    Args:
        x: Spot price value
        current_spot: Current spot price to calculate percentage from
        pos: Position (for FuncFormatter compatibility, unused)

    Returns:
        Two-line formatted string with spot price and percentage change

    Example:
        $420
        +10%

    """
    _ = pos  # Unused parameter

    # Handle None edge case
    if x is None:
        return "$0\n0%"

    # Check for zero division and None values
    if current_spot is None or current_spot == 0:
        pct = 0.0
    else:
        pct = (x / current_spot - 1) * 100.0

    curr = format_currency(x, compact=False, precision=0)
    # Note: {pct:+.0f} always includes sign (+/-), even for 0
    return f"{curr}\n{pct:+.0f}%"


def format_currency_for_df(value: object) -> str:
    """NA-safe currency formatter for DataFrame cells.

    Args:
        value: Value to format (may be numeric, NA, or None)

    Returns:
        Formatted string (e.g., "$1,234.56" or "-" for NA values)

    Note:
        Uses format_currency() which produces "$-X" format for negatives
        (e.g., "$-1,234.56"). This differs from the old closure which used
        "-$X" format (e.g., "-$1,234.56"). This change standardizes on the
        canonical format used throughout the codebase.

    """
    if pd.isna(cast(Any, value)):
        return "-"
    try:
        return format_currency(
            float(cast(Any, value)),
            compact=False,
            precision=2,
        )
    except (TypeError, ValueError):
        return "-" if value is None else str(value)


__all__ = [
    "format_currency",
    "format_currency_for_axis",
    "format_currency_for_df",
    "format_greek_value",
    "format_number",
    "format_number_auto_precision",
    "format_percentage",
    "format_percentage_for_axis",
    "format_spot_with_pct",
]
