"""PLANNING zone: the Delta Drift panel (Part X §13 Delta Drift).

Reprices at the handbook's own fixed -5% spot shock, not the IPS crash
anchor — a distinct basis from every other PLANNING panel, so it prices
``_BASIS_MINUS_5PCT`` rather than the zone's usual crash-skew chip.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from dash import Input, Output, html

from deltadewa.analysis.base import PortfolioAnalyzer
from deltadewa.analysis.hedge_triggers import DELTA_TRIGGER_LABEL
from deltadewa.app.basis_chip import basis_chip
from deltadewa.app.panel_guard import safe_render as _safe_render
from deltadewa.app.panel_head import question_line
from deltadewa.app.section_nav import SectionSpec
from deltadewa.app.unpriced import names_unpriced_in_totals
from deltadewa.formatters.values import format_number, format_pct, format_strike

from ..book import BOOK_VERSION_STORE

if TYPE_CHECKING:
    from dash.development.base_component import Component

    from deltadewa.analysis.scenarios import DeltaDrift, DeltaDriftLeg
    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.portfolio.core import OptionPortfolio

# Nor does the delta drift panel: it reprices at the handbook's own fixed
# -5% spot shock (Part X #13 --
# https://qwertytam.github.io/deltadewa-handbook/0.1/part-10/tier-4-tactical-optional-trading-metrics/#13-delta-drift),
# not the IPS crash anchor -- a distinct basis from every other PLANNING
# panel. Pinned to handbook version 0.1 because the -5% in the label below is
# the handbook's figure rather than a choice made here; drop the /0.1/ segment
# for the current page.
_BASIS_MINUS_5PCT = "basis: spot -5%, flat vol (not the IPS crash)"

#: #357: this panel's TOC entry and heading id, from one source.
SECTION: Final[SectionSpec] = SectionSpec(
    anchor_id="section-delta-drift",
    title="Delta drift",
)


def _delta_drift_leg_row(leg: DeltaDriftLeg) -> html.Tr:
    """One option leg's delta today, at -5%, and the drift between them."""
    label = (
        f"{leg.position.option.option_type.value} "
        f"{format_strike(leg.position.option.strike_price)}"
    )
    return html.Tr(
        [
            html.Td(label),
            html.Td(format_number(leg.delta_now, places=1)),
            html.Td(format_number(leg.delta_shocked, places=1)),
            html.Td(format_number(leg.drift, places=1)),
        ],
    )


def _delta_drift_panel_view(drift: DeltaDrift) -> Component:
    """Render Part X §13: hedge delta today vs. at the handbook's -5% shock.

    Sits beside the hedge triggers panel — same "does the book need
    rebalancing" question, asked a different way: not whether a threshold
    has been crossed, but how quickly the hedge itself would start
    offsetting losses in an early-stage decline.
    """
    shock = format_pct(drift.shock_pct, of=None, places=0)
    header = html.Tr(
        [
            html.Th("Leg"),
            html.Th("Delta now, shares"),
            html.Th(f"Delta at SPX {shock}, shares"),
            html.Th("Drift, shares"),
        ],
    )
    return html.Div(
        [
            html.P(
                "Hedge-only delta (options, no underlying) today vs. "
                f"spot {shock} — the handbook's own "
                "worked example, not the IPS crash scenario. This "
                "answers how fast the hedge starts biting in an "
                f'early-stage decline — it is not the "{DELTA_TRIGGER_LABEL}" '
                "trigger in the Hedge triggers panel above, "
                "which instead measures how far net delta has wandered "
                "from the book's target hedge ratio at today's market, "
                "with no shock applied at all.",
                className="plain-language",
            ),
            html.P(
                f"Delta now {format_number(drift.delta_now, places=1)} "
                f"shares, at SPX {shock} "
                f"{format_number(drift.delta_shocked, places=1)} shares — "
                f"drift {format_number(drift.drift, places=1)} shares.",
                className="env-verdict",
            ),
            html.Table(
                [
                    html.Thead(header),
                    html.Tbody(
                        [_delta_drift_leg_row(leg) for leg in drift.legs],
                    ),
                ],
                className="planning-table",
            ),
        ],
    )


@names_unpriced_in_totals
def _render_delta_drift_panel_logic(
    *,
    portfolio: OptionPortfolio,
) -> Component:
    """Render the delta drift panel for the current book."""
    return _safe_render(
        lambda: _delta_drift_panel_view(
            PortfolioAnalyzer(portfolio).calculate_delta_drift(),
        ),
    )


def layout(*, portfolio: OptionPortfolio) -> html.Div:
    """Build the Delta Drift panel."""
    return html.Div(
        [
            html.H3(
                [SECTION.title, basis_chip(_BASIS_MINUS_5PCT)],
                id=SECTION.anchor_id,
            ),
            question_line("How does net delta change in a 5% fall?"),
            html.Div(
                _render_delta_drift_panel_logic(portfolio=portfolio),
                id="plan-delta-drift-panel",
            ),
        ],
        className="panel",
    )


def register(app: ProgramDashApp) -> None:
    """Wire the Delta Drift panel's re-render callback."""

    @app.callback(
        Output("plan-delta-drift-panel", "children"),
        Input(BOOK_VERSION_STORE, "data"),
    )
    def _render_delta_drift_panel(_version: int) -> Component:
        return _render_delta_drift_panel_logic(
            portfolio=app.program_state.portfolio,
        )
