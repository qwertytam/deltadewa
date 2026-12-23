"""Axis ticks and hover text for charts, worded by ``values.py`` (#630).

Plotly's tick and hover formats are d3 strings, which cannot call a Python
formatter: ``"$.3s"`` reads a billion as ``G`` where
:func:`~deltadewa.formatters.values.format_money` says ``B``, and an unset
hover prints the raw float. So a chart builds its own text here and hands
Plotly the words: ``tickvals`` with ``ticktext``, and ``customdata`` with a
``hovertemplate`` that only names a slot of it.

No Plotly import: these return plain lists and strings, so a chart module
stays a leaf and a test can read the words without drawing anything.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Final

from deltadewa.formatters.values import (
    format_money,
    format_multiple,
    format_pct,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

#: The ticks an axis aims for; the step is rounded to 1, 2, 2.5 or 5 times
#: a power of ten, so the count lands near this, not on it.
TARGET_TICKS: Final = 6
_STEPS: Final = (1.0, 2.0, 2.5, 5.0, 10.0)
#: Tolerance when counting whole steps, so 0.1 + 0.2 does not drop a tick.
_EPSILON: Final = 1e-9
#: Most places a tick label asks for before the axis is too fine to read.
_MAX_TICK_PLACES: Final = 3


def nice_ticks(
    low: float,
    high: float,
    *,
    target: int = TARGET_TICKS,
) -> list[float]:
    """Return round tick positions across ``[low, high]``.

    Args:
        low: The lowest value drawn.
        high: The highest value drawn.
        target: About how many ticks to aim for.

    Returns:
        Ascending, evenly spaced values inside the range; one value when
        the range is a point; none when either end is not finite.

    """
    if not (math.isfinite(low) and math.isfinite(high)):
        return []
    low, high = min(low, high), max(low, high)
    span = high - low
    if span == 0:
        return [low]
    raw = span / max(target - 1, 1)
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(m * magnitude for m in _STEPS if m * magnitude >= raw)
    first = math.ceil(low / step - _EPSILON) * step
    count = math.floor((high - first) / step + _EPSILON)
    # ``+ 0.0`` turns a negative zero into zero, which would print as "-$0".
    return [round(first + i * step, 10) + 0.0 for i in range(count + 1)]


def _range(values: Iterable[float | None]) -> tuple[float, float] | None:
    """Return the lowest and highest finite value, or ``None`` if none."""
    finite = [v for v in values if v is not None and math.isfinite(v)]
    return (min(finite), max(finite)) if finite else None


def _say_money(value: float) -> str:
    """Say a dollar tick; zero reads ``$0``, not ``$0.00``."""
    return (
        format_money(0.0) if value == 0 else format_money(value, compact=True)
    )


def money_ticks(
    values: Iterable[float | None],
) -> tuple[list[float], list[str]]:
    """Return dollar ticks across *values*, said in K, M or B.

    Args:
        values: Every dollar value the axis draws; ``None`` is skipped.

    Returns:
        ``(tickvals, ticktext)``, both empty when nothing is drawn.

    """
    span = _range(values)
    if span is None:
        return [], []
    vals = nice_ticks(*span)
    return vals, [_say_money(v) for v in vals]


def _places_to_tell_apart(
    values: Sequence[float],
    say: Callable[[float, int], str],
) -> int:
    """Return the fewest places that make every tick read differently."""
    for places in range(_MAX_TICK_PLACES + 1):
        if len({say(v, places) for v in values}) == len(values):
            return places
    return _MAX_TICK_PLACES


def _say_pct(value: float, places: int) -> str:
    return format_pct(value * 100, of=None, places=places)


def fraction_text(values: Sequence[float]) -> list[str]:
    """Return fractions (``0.2``) as percentages (``20%``) that differ.

    Used for a probability or a volatility level, drawn as a fraction.
    The places grow only as far as it takes for no two ticks to read the
    same, so a 17.5% and an 18.5% level are never both "18%".
    """
    places = _places_to_tell_apart(values, _say_pct)
    return [_say_pct(v, places) for v in values]


def fraction_ticks(
    values: Iterable[float | None],
) -> tuple[list[float], list[str]]:
    """Return ticks across fractions, said as percentages.

    Args:
        values: Every fraction the axis draws (``0.2`` is 20%).

    Returns:
        ``(tickvals, ticktext)``, both empty when nothing is drawn.

    """
    span = _range(values)
    if span is None:
        return [], []
    vals = nice_ticks(*span)
    return vals, fraction_text(vals)


def multiple_ticks(
    values: Iterable[float | None],
) -> tuple[list[float], list[str]]:
    """Return ticks across ratios, said with the times sign.

    Args:
        values: Every ratio the axis draws; ``None`` is skipped.

    Returns:
        ``(tickvals, ticktext)``, both empty when nothing is drawn.

    """
    span = _range(values)
    if span is None:
        return [], []
    vals = nice_ticks(*span)
    places = _places_to_tell_apart(
        vals,
        lambda v, p: format_multiple(v, places=p),
    )
    return vals, [format_multiple(v, places=places) for v in vals]


def hover_template(*rows: tuple[str, int]) -> str:
    """Return a ``hovertemplate`` that prints slots of ``customdata``.

    Args:
        *rows: ``(label, slot)`` pairs: the label said before the text in
            that slot of the point's ``customdata``.

    Returns:
        A template naming no raw ``x``, ``y`` or ``z``, so Plotly cannot
        print an unformatted float, and with the trace name removed.

    """
    lines = [f"{label}: %{{customdata[{slot}]}}" for label, slot in rows]
    return "<br>".join(lines) + "<extra></extra>"
