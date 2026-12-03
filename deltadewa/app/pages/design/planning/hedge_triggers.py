"""PLANNING zone: the Hedge Rebalance Triggers panel.

Deliberately **not** merged into the roll panels: the roll plan and its
status table ask "should this tranche be replaced" per position, while
these four ask "is the book still hedged the way policy says" for the
book as a whole. They are different questions with different
thresholds, and a combined table would imply one verdict where there
are two.

``basis_book_greeks`` is a parameter, not a module constant: this panel
shares its basis chip text with ``position_aging`` and (in the
EXPLORATION zone) ``vega_term``, so the string lives in ``page.py`` and
is passed down to whichever panel needs it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from dash import Input, Output, html

from deltadewa.analysis.convexity_band import NOT_MEASURED
from deltadewa.analysis.hedge_triggers import (
    HedgeTriggerThresholds,
    TriggerStatus,
    evaluate_hedge_trigger_set,
)
from deltadewa.analysis.vocabulary import say
from deltadewa.app.basis_chip import basis_chip
from deltadewa.app.panel_guard import safe_render as _safe_render
from deltadewa.app.panel_head import question_line
from deltadewa.app.section_nav import SectionSpec

from ..book import BOOK_VERSION_STORE

if TYPE_CHECKING:
    from dash.development.base_component import Component

    from deltadewa.analysis.hedge_triggers import (
        HedgeTriggerReason,
        HedgeTriggerSet,
    )
    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio

#: #357: this panel's TOC entry and heading id, from one source.
SECTION: Final[SectionSpec] = SectionSpec(
    anchor_id="section-hedge-triggers",
    title="Hedge rebalance triggers",
)


def _hedge_trigger_row(trigger: HedgeTriggerReason) -> html.Tr:
    """One rebalance trigger: status badge, name, and the reason for it.

    Reuses the ``verdict-badge`` styling the roll table already uses, so
    the two tables read alike — but see :func:`_hedge_triggers_panel_view`
    for why they are not the same set.
    """
    return html.Tr(
        [
            html.Td(
                html.Span(
                    say(trigger.status),
                    className=(
                        "verdict-badge verdict-badge--"
                        f"{trigger.status.value.lower()}"
                    ),
                ),
            ),
            html.Td(trigger.label),
            html.Td(trigger.reason),
        ],
    )


def _hedge_triggers_panel_view(triggers: HedgeTriggerSet) -> Component:
    """Render the book-level rebalance triggers, each with its reasoning.

    Deliberately **not** merged into the roll panels above, despite the
    shared vocabulary: the roll plan and its status table ask "should
    this tranche be replaced" per position, while these four ask "is the
    book still hedged the way policy says" for the book as a whole. They
    are different questions with different thresholds, and a combined
    table would imply one verdict where there are two.
    """
    header = html.Tr(
        [html.Th("Status"), html.Th("Trigger"), html.Th("Reading vs policy")],
    )
    children: list[Component] = [
        html.P(
            "Book-level rebalance triggers — distinct from the roll panels "
            "above, which judge each tranche separately. These ask whether "
            "the book as a whole is still hedged the way the IPS says.",
            className="plain-language",
        ),
        html.Table(
            [
                html.Thead(header),
                html.Tbody([_hedge_trigger_row(t) for t in triggers]),
            ],
            className="planning-table",
        ),
    ]
    if triggers.actions:
        children.append(
            # In priority order. The priority tags themselves are not
            # printed: "URGENT" and "REVIEW" mean other things (9c.5, B3).
            html.Ul(
                [
                    html.Li(description)
                    for _priority, description in triggers.actions
                ],
                className="trigger-actions",
            ),
        )
        children.append(
            html.P(
                "Triggers only: the queue above says what the program needs.",
                className="plain-language",
            ),
        )
    elif any(t.status is TriggerStatus.UNAVAILABLE for t in triggers):
        children.append(
            html.P(
                "Triggers only: none of those that could be read asks for "
                f"anything, and the ones marked {NOT_MEASURED} were not "
                "checked. The queue above says what the program needs.",
                className="plain-language",
            ),
        )
    else:
        children.append(
            html.P(
                "Triggers only: each is inside its band. The queue above "
                "says what the program needs.",
                className="plain-language",
            ),
        )
    question = question_line(
        "Is the book still hedged the way policy says?",
        _triggers_answer(triggers),
    )
    return html.Div([question, *children])


def _triggers_answer(triggers: HedgeTriggerSet) -> str:
    """Answer from the same readings the table below shows."""
    asking = sum(t.status is TriggerStatus.ACTION for t in triggers)
    if asking:
        past = (
            "trigger is past its band"
            if asking == 1
            else "triggers are past their bands"
        )
        return f"Worth a look: {asking} {past}."
    if any(t.status is TriggerStatus.UNAVAILABLE for t in triggers):
        return "Not fully checked: a trigger could not be read."
    return "It is, on these triggers."


def _render_hedge_triggers_panel_logic(
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
) -> Component:
    """Render the hedge rebalance triggers for the current book."""
    return _safe_render(
        lambda: _hedge_triggers_panel_view(
            evaluate_hedge_trigger_set(
                portfolio,
                HedgeTriggerThresholds.from_ips(ips_config.triggers),
            ),
        ),
    )


def layout(
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    basis_book_greeks: str,
) -> html.Div:
    """Build the Hedge Rebalance Triggers panel."""
    return html.Div(
        [
            html.H3(
                [
                    SECTION.title,
                    basis_chip(basis_book_greeks),
                ],
                id=SECTION.anchor_id,
            ),
            html.Div(
                _render_hedge_triggers_panel_logic(
                    portfolio=portfolio,
                    ips_config=ips_config,
                ),
                id="plan-hedge-triggers-panel",
            ),
        ],
        className="panel",
    )


def register(app: ProgramDashApp, *, ips_config: IpsConfig) -> None:
    """Wire the Hedge Rebalance Triggers panel's re-render callback."""

    @app.callback(
        Output("plan-hedge-triggers-panel", "children"),
        Input(BOOK_VERSION_STORE, "data"),
    )
    def _render_hedge_triggers_panel(_version: int) -> Component:
        return _render_hedge_triggers_panel_logic(
            portfolio=app.program_state.portfolio,
            ips_config=ips_config,
        )
