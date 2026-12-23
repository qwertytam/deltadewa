"""EXPLORATION zone: the Volatility Profile panel (#260).

Frames the panel as what it is -- the assumption every other
EXPLORATION grid is built on, not a standalone statistic. Every grid
scales each leg's volatility by the same factor (``proportional_vol``)
so the vega-weighted average reaches whatever level the axis asks for;
this panel shows that average and the skew (each leg's ratio to it)
being held constant while it moves — a structural read of today's
book, like the vega term exposure panel, not a stress scenario, so it
carries its own ``_BASIS_BOOK_VOLATILITY`` chip rather than the zone's
default proportional-vol basis.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from dash import Input, Output, html

from deltadewa.analysis.volatility import build_volatility_profile
from deltadewa.app.basis_chip import basis_chip
from deltadewa.app.panel_guard import incomplete_notice as _incomplete
from deltadewa.app.panel_guard import safe_render as _safe_render
from deltadewa.app.panel_head import question_line
from deltadewa.app.section_nav import SectionSpec
from deltadewa.app.unpriced import names_unpriced_in_totals
from deltadewa.formatters.values import (
    format_pct,
    format_pct_band,
    format_pp,
    format_strike,
)

from ..book import BOOK_VERSION_STORE
from ..dials import _EXPLORATION_EMPTY_BOOK_MSG

if TYPE_CHECKING:
    from dash.development.base_component import Component

    from deltadewa.analysis.volatility import (
        PositionVolatilityDetail,
        VolatilityProfile,
    )
    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.portfolio.core import OptionPortfolio

# Nor does the volatility profile panel: it reads each leg's priced IV
# and vega-weights them, but shocks nothing -- a structural read of today's
# book, like the vega term exposure panel, not a stress scenario.
_BASIS_BOOK_VOLATILITY = "basis: each leg's priced IV (nothing shocked)"

#: #357: this panel's TOC entry and heading id, from one source.
SECTION: Final[SectionSpec] = SectionSpec(
    anchor_id="section-volatility-profile",
    title="Volatility profile",
)


def _iv_text(volatility: float) -> str:
    """Say an implied volatility, held as a fraction, as a percentage."""
    return format_pct(volatility * 100, of=None, places=2)


def _iv_band_text(low: float, high: float) -> str:
    """Say a range of implied volatility, held as fractions, as percentages."""
    return format_pct_band(
        round(low * 100, 2), round(high * 100, 2), of=None, min_places=2
    )


def _pp_text(width: float) -> str:
    """Say a range of implied volatility, held as a fraction, in points."""
    return format_pp(width * 100, places=2, signed=False)


def _volatility_profile_row(
    detail: PositionVolatilityDetail,
) -> html.Tr:
    """One position's volatility and its ratio to the book's average."""
    label = f"{detail.option_type.value} {format_strike(detail.strike_price)}"
    return html.Tr(
        [
            html.Td(label),
            html.Td(_iv_text(detail.volatility)),
            html.Td(
                format_pct(
                    detail.relative_to_avg * 100,
                    of="average",
                    places=0,
                ),
            ),
        ],
    )


def _volatility_profile_panel_view(
    profile: VolatilityProfile,
) -> Component:
    """Render #260: the book's volatility profile.

    Frames the panel as what it is -- the assumption every EXPLORATION
    grid below is built on, not a standalone statistic. Every grid scales
    each leg's volatility by the same factor (``proportional_vol``) so the
    vega-weighted average reaches whatever level the axis asks for; this
    panel shows that average and the skew (each leg's ratio to it) being
    held constant while it moves.
    """
    header = html.Tr(
        [html.Th("Leg"), html.Th("IV (annualized)"), html.Th("vs. average")],
    )
    rows = [_volatility_profile_row(detail) for detail in profile.positions]
    band = _iv_band_text(profile.min_volatility, profile.max_volatility)
    return html.Div(
        [
            html.P(
                "Every EXPLORATION grid below scales each leg's "
                "volatility by the same factor so the vega-weighted "
                "average reaches the level on the axis -- this is the "
                "average, and the skew being held constant while it "
                "moves.",
                className="plain-language",
            ),
            html.P(
                "Vega-weighted average IV "
                f"{_iv_text(profile.avg_volatility)}, range {band} "
                f"({_pp_text(profile.volatility_range)} wide).",
                className="env-verdict",
            ),
            html.Table(
                [html.Thead(header), html.Tbody(rows)],
                className="planning-table",
            ),
        ],
    )


@names_unpriced_in_totals
def _render_volatility_profile_panel_logic(
    *,
    portfolio: OptionPortfolio,
) -> Component:
    """Render the volatility profile panel for the current book."""
    if not portfolio.positions:
        return _incomplete(_EXPLORATION_EMPTY_BOOK_MSG)

    def _build() -> Component:
        profile = build_volatility_profile(portfolio)
        if profile is None:  # pragma: no cover - guarded above
            return _incomplete(_EXPLORATION_EMPTY_BOOK_MSG)
        return _volatility_profile_panel_view(profile)

    return _safe_render(_build)


def layout(*, portfolio: OptionPortfolio) -> html.Div:
    """Build the Volatility Profile panel."""
    return html.Div(
        [
            html.H3(
                [
                    SECTION.title,
                    basis_chip(_BASIS_BOOK_VOLATILITY),
                ],
                id=SECTION.anchor_id,
            ),
            question_line("What volatility is each leg priced at?"),
            html.Div(
                _render_volatility_profile_panel_logic(
                    portfolio=portfolio,
                ),
                id="explore-volatility-panel",
            ),
        ],
        className="panel",
    )


def register(app: ProgramDashApp) -> None:
    """Wire the Volatility Profile panel's re-render callback."""

    @app.callback(
        Output("explore-volatility-panel", "children"),
        Input(BOOK_VERSION_STORE, "data"),
    )
    def _render_volatility_profile_panel(_version: int) -> Component:
        return _render_volatility_profile_panel_logic(
            portfolio=app.program_state.portfolio,
        )
