"""Pure string-formatting helpers for the Dash app.

No engine calls, no arithmetic beyond string formatting — this module
turns already-computed numbers into display strings, and interprets
already-computed decision fields into plain language. It never derives
a new number; that stays in ``analysis/``.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from deltadewa.analysis.convexity_band import (
    NOT_MEASURED,
    UNMEASURED_NOT_BREACHING,
)
from deltadewa.analysis.vocabulary import NO_WORD
from deltadewa.clock import describe_stamp
from deltadewa.formatters.values import format_signed_dollars

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime


def currency(value: float, *, decimals: int = 0) -> str:
    """Format *value* as currency, e.g. ``"$1,234,567"``.

    Args:
        value: A dollar amount.
        decimals: Number of decimal places to show. Defaults to ``0``
            (whole dollars) — the right default for large notional
            figures; pass ``decimals=2`` where cent-level precision
            matters (e.g. reproducing an engine value exactly).

    Returns:
        The formatted string, rounded to *decimals* places. A negative
        amount leads with its sign (``"-$5"``), and one that rounds to
        nothing has none (#473).

    """
    rounded = round(value, decimals)
    sign = "-" if rounded < 0 else ""
    return f"{sign}${abs(rounded):,.{decimals}f}"


def signed_currency(value: float) -> str:
    """Format *value* as signed whole-dollar currency.

    Args:
        value: A dollar amount. Zero renders with a leading ``+``.

    Returns:
        E.g. ``"+$45,000"`` or ``"-$12,300"``.

    """
    return format_signed_dollars(value)


def percent(value: float, *, decimals: int = 1) -> str:
    """Format *value* (already a percentage number) as a percent string.

    Args:
        value: A percentage number, e.g. ``12.3`` for 12.3%, not ``0.123``.
        decimals: Number of decimal places to show.

    Returns:
        E.g. ``"12.3%"``.

    """
    return f"{value:.{decimals}f}%"


def signed_percent(value: float, *, decimals: int = 1) -> str:
    """Format *value* as a signed percent string.

    Args:
        value: A percentage number, e.g. ``12.3`` for 12.3%. Zero renders
            with a leading ``+``.
        decimals: Number of decimal places to show.

    Returns:
        E.g. ``"+12.3%"`` or ``"-4.5%"``.

    """
    return f"{value:+.{decimals}f}%"


def unmeasured_candidate(reason: str) -> str:
    """Return what every candidate surface says of an unmeasured one (#521).

    One sentence, so the strike candidates, the sizing workbench and the
    ladder composer cannot word it differently.

    Args:
        reason: Why it cannot be priced
            (``str(UnmeasuredVolError)``).

    Returns:
        "Not measured", the reason, and that it is not a breach.

    """
    return f"{NOT_MEASURED.capitalize()}: {reason}. {UNMEASURED_NOT_BREACHING}"


def action_lines(label: str) -> str:
    """Return a roll action's *label* as a badge shows it.

    The words are the plan's own and unchanged. The one two-part form, for a
    roll window that opens on a closed day (#522), is put on two lines: the
    action styles keep line breaks and add none, so a date is never split.

    Args:
        label: From ``roll_planner.action_label``.

    Returns:
        *label*, with a line break between its two parts when it has two.

    """
    return label.replace("; ", ";\n")


def as_of_local(value: datetime) -> str:
    """Format an observation's ``as_of`` or any stored instant for a reader.

    The same rule ``chrome.py``'s market-readings stamp applies
    (:func:`~deltadewa.clock.describe_stamp`): a market reading's date
    stays a date (#506), and a real instant is shown in the program's
    timezone with the zone named (#182).

    Args:
        value: A reading's observation date, or a timezone-aware instant.

    Returns:
        E.g. ``"2026-08-21"`` or ``"2026-08-22 09:14 EDT"``.

    """
    return describe_stamp(value)


def _round_sig_figs(value: float, sig_figs: int = 3) -> float:
    """Round *value* to *sig_figs* significant figures."""
    if value == 0:
        return 0.0
    exponent = math.floor(math.log10(abs(value)))
    factor: float = 10 ** (sig_figs - 1 - exponent)
    return round(value * factor) / factor


_COMPACT_UNITS: tuple[tuple[float, str], ...] = (
    (1_000_000_000, "B"),
    (1_000_000, "M"),
    (1_000, "K"),
)


def _compact_parts(value: float) -> tuple[float, str, int]:
    """Split *value* into a compact (scaled, suffix, decimals) triple.

    Rounds to 3 significant figures first, then picks the K/M/B unit
    from the *rounded* magnitude, not the pre-round magnitude — a value
    like 999,500 rounds to 1,000,000 and must present as ``"1.00M"``,
    not ``"1000K"``.
    """
    rounded = _round_sig_figs(value)
    magnitude = abs(rounded)
    divisor, suffix = next(
        ((d, s) for d, s in _COMPACT_UNITS if magnitude >= d),
        (1, ""),
    )
    scaled = rounded / divisor
    decimals = 0 if abs(scaled) >= 100 else (1 if abs(scaled) >= 10 else 2)
    return scaled, suffix, decimals


def compact_currency(value: float) -> str:
    """Format *value* as currency to 3 significant figures.

    Args:
        value: A dollar amount.

    Returns:
        E.g. ``"$5.23M"``, ``"$823K"``, ``"$942"``. Exact values belong
        in a ``title`` tooltip or a detail table — this is for headline
        numbers a reader should absorb at a glance, not reproduce to
        the cent.

    """
    scaled, suffix, decimals = _compact_parts(abs(value))
    sign = "-" if value < 0 and round(scaled, decimals) else ""
    return f"{sign}${scaled:,.{decimals}f}{suffix}"


def signed_compact_currency(value: float) -> str:
    """Format *value* as signed currency to 3 significant figures.

    Args:
        value: A dollar amount. Zero renders with a leading ``+``.

    Returns:
        E.g. ``"+$5.23M"`` or ``"-$823K"``.

    """
    scaled, suffix, decimals = _compact_parts(abs(value))
    sign = "-" if value < 0 and round(scaled, decimals) else "+"
    return f"{sign}${scaled:,.{decimals}f}{suffix}"


def roll_cost(
    cost: float | None,
    gap: str | None,
    *,
    show: Callable[[float], str],
) -> str:
    """Show a roll's cost, why it is unmeasured, or that none applies.

    Args:
        cost: The estimate, or ``None``.
        gap: Why a wanted estimate is unmeasured, or ``None``.
        show: Formats an estimate.

    """
    if cost is not None:
        return show(cost)
    if gap is not None:
        return f"{NOT_MEASURED}: {gap}"
    return NO_WORD
