"""Plotly scenario-curve chart for the Dash monitor page.

This module never imports matplotlib. The matplotlib generation of these
charts, which it was once kept separate from, was retired in #312.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import plotly.graph_objects as go

from deltadewa.colours import DEFAULT_PALETTE
from deltadewa.formatters.chart_text import (
    hover_template,
    money_ticks,
    multiple_ticks,
)
from deltadewa.formatters.values import (
    format_index,
    format_money,
    format_multiple,
    format_pct,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from deltadewa.analysis.monitor_scenario import ScenarioCurvePoint

_EMPTY_TEXT = "No scenario data"

# net is an emphasis/ink color, not a categorical identity hue -- its sign
# varies point to point, so tying it to a directional hue (green/red) would
# mislead half the time. The three hued series below were run through the
# dataviz skill's CVD validator (all-pairs, light mode): call/negative/orange
# pass lightness, chroma, and CVD-separation; orange WARNs on raw contrast
# (2.63:1), which is legal here because the mitigation the skill requires --
# a visible legend and Plotly's hover tooltips -- is already present. The
# marker reuses hedge_value's blue rather than a fourth hue: a green marker
# against the red underlying_loss line fails CVD (deuteranopia ΔE 3.7), so
# shape (diamond) + size distinguishes the marker instead of a new color.
_NET_COLOR = "#333333"
_HEDGE_VALUE_COLOR = DEFAULT_PALETTE.call
_UNDERLYING_LOSS_COLOR = DEFAULT_PALETTE.negative
_OFFSET_RATIO_COLOR = DEFAULT_PALETTE.orange

# ~6-7 labeled x-axis ticks regardless of how many points the curve has --
# 25 curve points do not need 25 labels.
_MAX_X_TICKS = 6


def _empty_figure() -> go.Figure:
    """Build the informative empty-state figure (5 empty traces)."""
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=[], y=[], mode="lines", name="Net"))
    fig.add_trace(go.Scatter(x=[], y=[], mode="lines", name="Hedge value"))
    fig.add_trace(go.Scatter(x=[], y=[], mode="lines", name="Underlying loss"))
    fig.add_trace(
        go.Scatter(x=[], y=[], mode="lines", name="Offset ratio", yaxis="y2"),
    )
    fig.add_trace(go.Scatter(x=[], y=[], mode="markers", name="Scenario"))
    fig.update_layout(
        title="Crash Scenario Curve",
        annotations=[
            {
                "text": _EMPTY_TEXT,
                "xref": "paper",
                "yref": "paper",
                "x": 0.5,
                "y": 0.5,
                "showarrow": False,
            },
        ],
    )
    return fig


def _x_ticks(
    curve: list[ScenarioCurvePoint],
) -> tuple[list[float], list[str]]:
    """Pick a readable subset of points for the double-height x-axis labels.

    Subsamples the already-engine-returned ``shock_pct``/``shocked_spot_price``
    pairs — this is presentation subsetting, not a new computed number, so it
    belongs here rather than in the engine or the callback.

    Args:
        curve: The full curve, ascending by ``shock_pct``.

    Returns:
        ``(tickvals, ticktext)`` where each ``ticktext`` entry is
        ``"<+/-pct>%<br><spot>"``.

    """
    step = max(1, len(curve) // _MAX_X_TICKS)
    indices = list(range(0, len(curve), step))
    if indices[-1] != len(curve) - 1:
        indices.append(len(curve) - 1)

    tickvals = [curve[i].shock_pct for i in indices]
    ticktext = [
        f"{_move_text(curve[i])}"
        f"<br>SPX {format_index(curve[i].shocked_spot_price)}"
        for i in indices
    ]
    return tickvals, ticktext


def _move_text(point: ScenarioCurvePoint) -> str:
    """Say the shock as a signed percentage: ``-25%``."""
    return format_pct(point.shock_pct, of=None, places=0, signed=True)


def _hover_rows(
    curve: list[ScenarioCurvePoint],
    money: Callable[[ScenarioCurvePoint], float | None],
    *,
    as_multiple: bool = False,
) -> list[list[str]]:
    """Return each point's ``[move, SPX level, value]`` as words.

    A point with no value (an undefined offset ratio) gets an empty
    string; Plotly draws no hover on the gap, so it is never shown.
    """
    rows = []
    for point in curve:
        value = money(point)
        if value is None:
            said = ""
        elif as_multiple:
            said = format_multiple(value, places=1)
        else:
            said = format_money(value)
        rows.append(
            [_move_text(point), format_index(point.shocked_spot_price), said],
        )
    return rows


def _line_hover(label: str) -> str:
    """Return the hover template of one line: its value at a move and level."""
    return hover_template(("SPX move", 0), ("SPX", 1), (label, 2))


def plot_scenario_curve(
    curve: list[ScenarioCurvePoint],
    *,
    marker_pct: float,
    marker_hedge_value: float,
    ips_crash_pct: float,
) -> go.Figure:
    """Four-series scenario curve vs. spot shock, with the scenario marker.

    Consumes :func:`~deltadewa.analysis.monitor_scenario.build_scenario_curve`'s
    output only — no portfolio or engine access here, purely a chart builder
    over already-computed numbers.

    Five traces, in this fixed order (load-bearing: the ``/monitor`` page's
    callbacks patch these traces by index):

    - ``data[0]``: net P&L (``hedge_gain + underlying_loss``) -- the most
      prominent series: heaviest weight, solid, ink-colored.
    - ``data[1]``: hedge value (a level, not a change) -- lighter, dashed.
    - ``data[2]``: underlying loss (signed P&L; negative = a loss) --
      lighter, dashed.
    - ``data[3]``: offset ratio, on the secondary right-hand y-axis (a
      ratio, not dollars) -- dotted; breaks at points near a 0% shock where
      the ratio is undefined (see
      :data:`~deltadewa.analysis.monitor_scenario._OFFSET_RATIO_MATERIAL_SHOCK_PCT`).
    - ``data[4]``: a single-point marker at ``(marker_pct,
      marker_hedge_value)`` -- the current scenario position on the hedge
      value line.

    Sign convention: ``underlying_loss`` and ``net`` are negative when the
    scenario loses money, positive when it gains -- labeled explicitly in
    the legend and axis title so a reader can tell direction at a glance.

    Also draws a vertical dotted reference line at *ips_crash_pct* (the
    policy anchor), matching the previous single-series version's style.

    Args:
        curve: Points from ``build_scenario_curve``. An empty list renders
            an informative empty-state figure rather than raising.
        marker_pct: Spot shock % of the current scenario position.
        marker_hedge_value: Repriced hedge value at *marker_pct*.
        ips_crash_pct: The IPS policy's crash scenario %, drawn as a
            vertical reference line.

    Returns:
        A Plotly ``Figure`` with the five traces described above.

    """
    if not curve:
        return _empty_figure()

    shock_pcts = [point.shock_pct for point in curve]

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=shock_pcts,
            y=[point.net for point in curve],
            mode="lines",
            name="Net P&L (+ = protected)",
            line={"color": _NET_COLOR, "width": 3},
            customdata=_hover_rows(curve, lambda point: point.net),
            hovertemplate=_line_hover("Net P&L"),
        ),
    )
    fig.add_trace(
        go.Scatter(
            x=shock_pcts,
            y=[point.hedge_value for point in curve],
            mode="lines",
            name="Hedge value",
            line={"color": _HEDGE_VALUE_COLOR, "width": 1.5, "dash": "dash"},
            customdata=_hover_rows(curve, lambda point: point.hedge_value),
            hovertemplate=_line_hover("Hedge value"),
        ),
    )
    fig.add_trace(
        go.Scatter(
            x=shock_pcts,
            y=[point.underlying_loss for point in curve],
            mode="lines",
            name="Underlying loss (P&L)",
            line={
                "color": _UNDERLYING_LOSS_COLOR,
                "width": 1.5,
                "dash": "dash",
            },
            customdata=_hover_rows(curve, lambda point: point.underlying_loss),
            hovertemplate=_line_hover("Underlying loss"),
        ),
    )
    fig.add_trace(
        go.Scatter(
            x=shock_pcts,
            y=[point.offset_ratio for point in curve],
            mode="lines",
            name="Offset ratio (hedge $ / loss $)",
            line={"color": _OFFSET_RATIO_COLOR, "width": 1.5, "dash": "dot"},
            yaxis="y2",
            connectgaps=False,
            customdata=_hover_rows(
                curve,
                lambda point: point.offset_ratio,
                as_multiple=True,
            ),
            hovertemplate=_line_hover("Offset ratio"),
        ),
    )
    fig.add_trace(
        go.Scatter(
            x=[marker_pct],
            y=[marker_hedge_value],
            mode="markers",
            name="Scenario",
            marker={
                "color": _HEDGE_VALUE_COLOR,
                "size": 14,
                "symbol": "diamond",
                "line": {"color": _NET_COLOR, "width": 1.5},
            },
            customdata=[
                [
                    format_pct(marker_pct, of=None, places=0, signed=True),
                    "",
                    format_money(marker_hedge_value),
                ],
            ],
            hovertemplate=hover_template(
                ("SPX move", 0),
                ("Hedge value", 2),
            ),
        ),
    )
    fig.add_vline(
        x=ips_crash_pct,
        line_dash="dot",
        line_color="grey",
        annotation_text="IPS anchor",
    )

    tickvals, ticktext = _x_ticks(curve)
    money_vals, money_text = money_ticks(
        [
            value
            for point in curve
            for value in (point.net, point.hedge_value, point.underlying_loss)
        ]
        + [marker_hedge_value],
    )
    ratio_vals, ratio_text = multiple_ticks(
        point.offset_ratio for point in curve
    )
    fig.update_layout(
        title="Crash Scenario Curve",
        xaxis_title="SPX move (%) and level",
        xaxis_tickmode="array",
        xaxis_tickvals=tickvals,
        xaxis_ticktext=ticktext,
        yaxis_title="P&L / value ($)",
        # Words, not a d3 spec: d3's SI prefix reads a billion as "G".
        yaxis_tickmode="array",
        yaxis_tickvals=money_vals,
        yaxis_ticktext=money_text,
        yaxis2={
            "title": "Offset ratio (x)",
            "overlaying": "y",
            "side": "right",
            "tickmode": "array",
            "tickvals": ratio_vals,
            "ticktext": ratio_text,
        },
        # Below the plot: on the right it covered the offset-ratio axis
        # (#552).
        legend={
            "orientation": "h",
            "x": 0,
            "xanchor": "left",
            "y": -0.3,
            "yanchor": "top",
        },
    )
    return fig
