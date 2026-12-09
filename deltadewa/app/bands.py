"""A horizontal "is this in range" band-bar display component.

Presentation-only, same category as ``visualization.crash_charts_plotly``:
maps already-computed numbers to display/layout, no engine calls. The
"band" (``low``/``high``) is never computed here — it's handed in from
values that already exist on ``ScenarioResult``/``RollStatusRecord``.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Final

from dash import html

from deltadewa.formatters.values import format_number

_DOMAIN_PAD_FRACTION = 0.25
#: Closer than this (percent of the track) the two edge labels would collide.
_EDGE_LABEL_MIN_GAP_PCT: Final = 20.0
#: A band bar's labels where the caller states no unit of its own.
_ONE_PLACE: Final = partial(format_number, places=1)


def _edge_labels(
    low: float,
    high: float,
    fmt: Callable[[float], str],
    *,
    at: Callable[[float], float],
) -> list[html.Span]:
    """Label the band's two edges, and nothing else on the track (#473).

    The track's own extremes are not labelled: they are padding, not policy,
    and on a short track they ran into the edges' labels. When a reading far
    outside the band squeezes the two edges together, they share one label.
    """
    if at(high) - at(low) < _EDGE_LABEL_MIN_GAP_PCT:
        return [
            html.Span(
                f"{fmt(low)} to {fmt(high)}",
                className="band-label band-label--mid",
                style={"left": f"{(at(low) + at(high)) / 2}%"},
            ),
        ]
    return [
        html.Span(
            fmt(edge),
            className="band-label band-label--mid",
            style={"left": f"{at(edge)}%"},
        )
        for edge in (low, high)
    ]


def band_bar(
    *,
    value: float,
    low: float,
    high: float,
    fmt: Callable[[float], str] = _ONE_PLACE,
    within: bool | None = None,
    value_text: str | None = None,
) -> html.Div:
    """Build a horizontal "is this in range" bar, edges and value labelled.

    A shaded good-zone ``[low, high]`` and a marker at *value*,
    colour-coded by whether *value* falls inside the zone. ``low``,
    ``high`` and *value* itself are labelled, so a reader isn't left
    inferring the scale from the prose above the bar.

    Domain is padded 25% beyond ``[low, high]`` on each side, and
    further extended to include *value* itself if *value* falls outside
    that padding — so the marker is always on the track, never clipped,
    and a wildly out-of-range value still reads as "far outside" rather
    than pinned to the edge.

    Args:
        value: The value to mark on the bar.
        low: The lower bound of the good zone.
        high: The upper bound of the good zone.
        fmt: Formats each label in the caller's own units
            — a percentage panel passes
            ``format_pct``, a dollar panel
            ``format_money``. Defaults to one
            decimal place, unitless.
        within: The caller's own verdict on whether *value* is in the zone.
            ``None`` (carry, vega, dollar bars) means the bar compares the
            numbers itself, inclusive at both ends. A band with a referee
            (crash convexity, #434) passes the referee's answer instead so
            the marker's colour is its grade, never a second comparison.
        value_text: Overrides the marker's own label. Convexity passes the
            referee's display text so the figure never prints on the wrong
            side of the band from the colour beside it.

    Returns:
        An ``html.Div`` (class ``band-bar``) containing a ``.band-track``
        (``.band-good-zone``, ``.band-marker`` and the *value* label) and
        a ``.band-scale-labels`` row naming ``low`` and ``high``.

    Raises:
        ValueError: If ``low >= high``.

    """
    if low >= high:
        msg = f"low ({low}) must be < high ({high})"
        raise ValueError(msg)

    span = high - low
    pad = span * _DOMAIN_PAD_FRACTION
    domain_low = min(low - pad, value)
    domain_high = max(high + pad, value)
    domain_span = domain_high - domain_low

    def _pct(point: float) -> float:
        return (point - domain_low) / domain_span * 100

    in_zone = low <= value <= high if within is None else within
    marker_modifier = "within" if in_zone else "outside"

    return html.Div(
        [
            html.Div(
                [
                    html.Div(
                        className="band-good-zone",
                        style={
                            "left": f"{_pct(low)}%",
                            "width": f"{_pct(high) - _pct(low)}%",
                        },
                    ),
                    html.Div(
                        className=(
                            f"band-marker band-marker--{marker_modifier}"
                        ),
                        style={"left": f"{_pct(value)}%"},
                    ),
                    html.Span(
                        fmt(value) if value_text is None else value_text,
                        className=(
                            "band-value-label "
                            f"band-value-label--{marker_modifier}"
                        ),
                        style={"left": f"{_pct(value)}%"},
                    ),
                ],
                className="band-track",
            ),
            html.Div(
                _edge_labels(low, high, fmt, at=_pct),
                className="band-scale-labels",
            ),
        ],
        className="band-bar",
    )
