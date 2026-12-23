"""Plotly heatmap charts for the Dash /design EXPLORATION zone.

Separate from :mod:`deltadewa.visualization.crash_charts_plotly` only in
subject matter -- both are Dash/Plotly modules, chart builders over
already-computed numbers (a ``pandas.DataFrame`` from
:class:`~deltadewa.analysis.cache.ScenarioGridCache`), no portfolio or
engine access here, matplotlib never imported.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, Final

import numpy as np
import plotly.graph_objects as go

from deltadewa.formatters.chart_text import (
    fraction_text,
    hover_template,
    nice_ticks,
)
from deltadewa.formatters.values import (
    GAMMA_UNIT,
    PER_DAY,
    PER_VOL_POINT,
    format_date,
    format_days,
    format_index,
    format_money,
    format_number,
    format_pct,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    import pandas as pd

# CVD-safe (ColorBrewer) diverging scale -- replaces the matplotlib
# RdYlGn scale `dashboard/stress.py` uses, which is invisible to
# red-green colour blindness. Every heatmap in this module uses this one
# scale, so the choice is made in exactly one place.
_DIVERGING_COLORSCALE = "RdBu"

_EMPTY_TEXT = "No scenario data"

# #331: bottom margin for a 90 deg x-axis so the rotated tick labels
# aren't clipped by the plot area's edge. Time/price's labels are two
# lines (`_time_col_label`'s "Today"/"+n days" plus a date, joined with
# `<br>`), so they need roughly double spot/vol's single-line headroom.
_ROTATED_TICK_BOTTOM_MARGIN = 80
_ROTATED_TWO_LINE_TICK_BOTTOM_MARGIN = 140


@dataclass(frozen=True)
class StressMetricSpec:
    """Presentation metadata for one scenario-grid metric.

    Attributes:
        label: Human-readable axis/colorbar label.
        show: Words one cell's value, in the unit the label states.

    """

    label: str
    show: Callable[[float], str]


_ONE_PLACE: Final = partial(format_number, places=1)


# One shared table for both heatmap builders below and the /design
# metric dropdowns -- a straight port of dashboard/stress.py's
# _METRIC_CONFIG / _METRIC_LABELS, merged into one dataclass per metric
# so the two never drift apart.
STRESS_METRICS: dict[str, StressMetricSpec] = {
    # #329: "pnl"/"value" used to say nothing about composition, unlike
    # the delta pair below -- a reader who'd just learned "options only"
    # vs "incl. underlying" from the delta options had every reason to
    # wonder which convention P&L followed. Both are combined
    # hedge-and-underlying (see _calculate_portfolio_value_at), so both
    # now say so explicitly, in the delta entries' own wording.
    "pnl": StressMetricSpec(
        "Total P&L vs current, incl. underlying ($)",
        format_money,
    ),
    "value": StressMetricSpec(
        "Total portfolio value, incl. underlying ($)",
        format_money,
    ),
    "net_delta": StressMetricSpec(
        "Net delta (shares equiv., incl. underlying)",
        _ONE_PLACE,
    ),
    "delta": StressMetricSpec(
        "Delta (shares equiv., options only)",
        _ONE_PLACE,
    ),
    "gamma": StressMetricSpec(
        f"Gamma ({GAMMA_UNIT})",
        partial(format_number, places=4),
    ),
    "vega": StressMetricSpec(
        f"Vega ($ {PER_VOL_POINT})",
        partial(format_number, places=2),
    ),
    "theta": StressMetricSpec(
        f"Theta ($ {PER_DAY})",
        partial(format_money, places=2),
    ),
    "rho": StressMetricSpec(
        "Rho ($ per rate point)",
        partial(format_number, places=2),
    ),
}


def _metric_spec(metric: str) -> StressMetricSpec:
    """Look up a metric's presentation spec, falling back to P&L."""
    return STRESS_METRICS.get(metric, STRESS_METRICS["pnl"])


# #329: one shared string for both heatmap panels' plain-language note, so
# spot_vol.py and time_price.py can't drift apart in how they word the same
# baseline. This module has no Dash import (chart builder only), so the
# panels render it themselves as an html.P -- this is just the sentence.
STRESS_BASELINE_NOTE = (
    "Every cell is the book's value in that scenario minus its value "
    "today, at today's spot and today's valuation date -- hedge and "
    "underlying combined."
)


def _centered_diverging_kwargs(center: float = 0.0) -> dict[str, Any]:
    """Build shared colour kwargs for a heatmap trace centered at *center*.

    Plotly centers a diverging colourscale around a value natively via
    ``zmid`` -- this replaces the matplotlib
    ``get_matplotlib_norm_and_cmap`` norm/cmap construction with one dict
    literal, on the CVD-safe scale (see :data:`_DIVERGING_COLORSCALE`).

    Args:
        center: The data value the colourscale should be centered on.

    Returns:
        Kwargs to splat into a ``go.Heatmap(...)`` call.

    """
    return {"colorscale": _DIVERGING_COLORSCALE, "zmid": center}


def _colorbar(
    spec: StressMetricSpec, matrix: np.ndarray[Any, Any]
) -> dict[str, Any]:
    """Build a colourbar whose ticks say the metric as its cells do."""
    finite = matrix[np.isfinite(matrix)]
    vals = (
        nice_ticks(float(finite.min()), float(finite.max()))
        if finite.size
        else []
    )
    return {
        "title": spec.label,
        "tickmode": "array",
        "tickvals": vals,
        "ticktext": [spec.show(v) for v in vals],
    }


def _empty_stress_figure(title: str) -> go.Figure:
    """Build an informative empty-state figure for a stress heatmap."""
    fig = go.Figure()
    fig.update_layout(
        title=title,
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


def plot_spot_vol_heatmap(
    result_df: pd.DataFrame,
    *,
    spot_scenarios: np.ndarray[Any, np.dtype[Any]],
    vol_scenarios: np.ndarray[Any, np.dtype[Any]],
    original_spot: float,
    avg_vol: float,
    metric: str,
) -> go.Figure:
    """Build the spot x vol stress heatmap.

    Consumes :meth:`~deltadewa.analysis.cache.ScenarioGridCache
    .get_or_calculate_spot_vol`'s output only -- no portfolio or engine
    access here, purely a chart builder over already-computed numbers.

    Three traces: a ``go.Heatmap`` (the CVD-safe diverging fill), a
    ``go.Contour`` line overlay (no fill, matching the matplotlib
    version's ``ax.contour`` + ``ax.clabel``), and a diamond marker at
    the current ``(original_spot, avg_vol)`` position. Dashed reference
    lines mark both axes at that same point.

    The y-axis is titled as an *absolute level*, never a "bump": the
    axis is ``vol_scenarios``, the target average volatility each
    column is scaled to reach (see
    :func:`~deltadewa.analysis.repricing.proportional_vol`), not an
    additive shock. Conflating the two is the exact unit mismatch that
    hid the M2.1 -25.4% gap; ``/monitor``'s vol dial is an additive
    bump and must never share this label.

    Args:
        result_df: Columns ``spot_price``, ``volatility``, ``value``.
            Empty renders an informative empty-state figure rather than
            raising.
        spot_scenarios: The spot axis, ascending.
        vol_scenarios: The vol axis, ascending -- absolute levels.
        original_spot: Today's spot; drawn as a vertical reference line.
        avg_vol: Today's vega-weighted average vol; drawn as a
            horizontal reference line.
        metric: A key into :data:`STRESS_METRICS`; unrecognised metrics
            fall back to ``"pnl"``.

    Returns:
        A Plotly ``Figure``.

    """
    spec = _metric_spec(metric)
    title = f"Stress heatmap: {spec.label} (proportional vol)"
    if result_df.empty:
        return _empty_stress_figure(title)

    pivot = result_df.pivot(
        index="volatility",
        columns="spot_price",
        values="value",
    ).sort_index(ascending=True)
    matrix = pivot.to_numpy()
    vol_text = dict(
        zip(
            vol_scenarios,
            fraction_text([float(v) for v in vol_scenarios]),
            strict=True,
        ),
    )

    fig = go.Figure()
    fig.add_trace(
        go.Heatmap(
            x=spot_scenarios,
            y=vol_scenarios,
            z=matrix,
            colorbar=_colorbar(spec, matrix),
            hovertext=[
                [
                    f"SPX {format_index(spot)}<br>"
                    f"Average vol {vol_text.get(vol, '')}<br>"
                    f"{spec.label}: {spec.show(value)}"
                    for spot, value in zip(
                        spot_scenarios,
                        row,
                        strict=False,
                    )
                ]
                for vol, row in zip(vol_scenarios, matrix, strict=False)
            ],
            hoverinfo="text",
            **_centered_diverging_kwargs(),
        ),
    )
    fig.add_trace(
        go.Contour(
            x=spot_scenarios,
            y=vol_scenarios,
            z=matrix,
            showscale=False,
            # A contour label is a d3-formatted float; the colourbar and the
            # hover say each level in words instead (#630).
            contours={"coloring": "lines", "showlabels": False},
            line={"width": 0.5, "color": "rgba(0, 0, 0, 0.4)"},
            hoverinfo="skip",
            name="Contours",
        ),
    )
    fig.add_hline(y=avg_vol, line_dash="dash", line_color="grey")
    fig.add_vline(x=original_spot, line_dash="dash", line_color="grey")
    fig.add_trace(
        go.Scatter(
            x=[original_spot],
            y=[avg_vol],
            mode="markers",
            name="Current position",
            marker={
                "symbol": "diamond",
                "size": 12,
                "color": "white",
                "line": {"color": "black", "width": 2},
            },
            customdata=[
                [
                    format_index(original_spot),
                    fraction_text([avg_vol])[0],
                ],
            ],
            hovertemplate=hover_template(
                ("SPX", 0),
                ("Average vol", 1),
            ),
        ),
    )
    fig.update_layout(
        title=title,
        xaxis_title="SPX level",
        yaxis_title="Average implied vol (absolute level)",
        xaxis_tickmode="array",
        xaxis_tickvals=[float(v) for v in spot_scenarios],
        xaxis_ticktext=[format_index(float(v)) for v in spot_scenarios],
        yaxis_tickmode="array",
        yaxis_tickvals=[float(v) for v in vol_scenarios],
        yaxis_ticktext=fraction_text([float(v) for v in vol_scenarios]),
        # #331: 90 deg rather than Plotly's 45 deg default, matching
        # plot_time_price_heatmap so the EXPLORATION zone's two heatmaps
        # read consistently.
        xaxis_tickangle=90,
        margin={"b": _ROTATED_TICK_BOTTOM_MARGIN},
    )
    return fig


def _time_col_label(days: str | float, original_date: datetime) -> str:
    """Format one time-axis column label: 'Today' or '+n days', plus the date.

    *days* is typed loosely (``str | float``) because a pivoted
    DataFrame's column index is generic — the real values are always the
    ints ``build_time_price_grid_spec`` put there.
    """
    offset = int(float(days))
    future_date = original_date + timedelta(days=offset)
    prefix = "Today" if offset == 0 else f"+{format_days(offset)}"
    return f"{prefix}<br>{format_date(future_date)}"


def _spot_row_label(spot: float, original_spot: float) -> str:
    """Format one spot-axis row label with its % move from today."""
    pct = (spot - original_spot) / original_spot
    if abs(pct) < 0.001:
        flat = format_pct(0.0, of=None, places=0)
        return f"{format_index(spot)} (~{flat})"
    move = format_pct(pct * 100, of=None, places=0, signed=True)
    return f"{format_index(spot)} ({move})"


def plot_time_price_heatmap(
    result_df: pd.DataFrame,
    *,
    original_spot: float,
    original_date: datetime,
    metric: str,
) -> go.Figure:
    """Build the time x price stress heatmap, with cell annotations.

    The notebook rendered this as a styled pandas table; this ports it
    as a ``go.Heatmap`` with per-cell ``text`` annotations
    (``texttemplate="%{text}"``) so both readings survive -- the colour
    gradient and the actual number in each cell.

    Consumes :meth:`~deltadewa.analysis.cache.ScenarioGridCache
    .get_or_calculate`'s output only -- no portfolio or engine access.

    Args:
        result_df: Columns ``spot_price``, ``days_forward``, ``value``.
            Empty renders an informative empty-state figure.
        original_spot: Today's spot; row labels show each row's % move
            from this reference.
        original_date: Valuation date the time axis is offset from;
            each column label shows the resulting calendar date.
        metric: A key into :data:`STRESS_METRICS`.

    Returns:
        A Plotly ``Figure``.

    """
    spec = _metric_spec(metric)
    title = f"Time vs price: {spec.label} (proportional vol)"
    if result_df.empty:
        return _empty_stress_figure(title)

    # Ascending, matching plot_spot_vol_heatmap (#330): Plotly draws
    # categorical y-axis entries bottom-to-top, so an ascending index
    # puts the highest spot at the top. matrix/text/y_labels all derive
    # from this same pivot.index, so the sort carries all three together
    # -- no z<->label mispairing is possible.
    pivot = result_df.pivot(
        index="spot_price",
        columns="days_forward",
        values="value",
    ).sort_index(ascending=True)
    matrix = pivot.to_numpy()
    text = [[spec.show(value) for value in row] for row in matrix]
    x_labels = [_time_col_label(days, original_date) for days in pivot.columns]
    y_labels = [_spot_row_label(spot, original_spot) for spot in pivot.index]

    fig = go.Figure(
        go.Heatmap(
            z=matrix,
            x=x_labels,
            y=y_labels,
            text=text,
            texttemplate="%{text}",
            colorbar=_colorbar(spec, matrix),
            hovertext=[
                [
                    f"{y_label}<br>{x_label.replace('<br>', ', ')}<br>"
                    f"{spec.label}: {cell}"
                    for x_label, cell in zip(x_labels, row, strict=True)
                ]
                for y_label, row in zip(y_labels, text, strict=True)
            ],
            hoverinfo="text",
            **_centered_diverging_kwargs(),
        ),
    )
    fig.update_layout(
        title=title,
        xaxis_title="Time forward",
        yaxis_title="SPX level (% from current)",
        # #331: 90 deg rather than Plotly's 45 deg default -- at 45 deg
        # these two-line date labels overlapped and ate a wide diagonal
        # band of the plot area; at 90 deg they stack vertically and take
        # less horizontal room. The taller bottom margin keeps the second
        # line from being clipped.
        xaxis_tickangle=90,
        margin={"b": _ROTATED_TWO_LINE_TICK_BOTTOM_MARGIN},
    )
    return fig
