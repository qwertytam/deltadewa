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

from deltadewa.analysis.breach_text import CARRY_BUDGET_KEY
from deltadewa.analysis.hedge_triggers import (
    THETA_LABEL,
    HedgeTriggerThresholds,
    TriggerStatus,
    evaluate_hedge_trigger_set,
)
from deltadewa.analysis.queue_items import keys_reading
from deltadewa.analysis.roll_status import RollVerdict, evaluate_roll_status
from deltadewa.analysis.runs import roll_key
from deltadewa.analysis.vocabulary import PARTLY_UNMEASURED, say
from deltadewa.app.basis_chip import basis_chip
from deltadewa.app.panel_guard import safe_render as _safe_render
from deltadewa.app.panel_head import question_line
from deltadewa.app.queue_block import build_queue, queue_pointer
from deltadewa.app.section_nav import SectionSpec
from deltadewa.formatters.values import (
    PER_YEAR,
    format_pct,
)

from ..book import BOOK_VERSION_STORE

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from dash.development.base_component import Component

    from deltadewa.analysis.hedge_triggers import (
        HedgeTriggerReason,
        HedgeTriggerSet,
    )
    from deltadewa.analysis.queue_items import QueueOutcome
    from deltadewa.analysis.roll_status import RollStatusRecord
    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio

#: #357: this panel's TOC entry and heading id, from one source.
SECTION: Final[SectionSpec] = SectionSpec(
    anchor_id="section-hedge-triggers",
    title="Hedge rebalance triggers",
)


def _banded(trigger: HedgeTriggerReason) -> str:
    """Say where a reading sits in its band, then the reading and its lines."""
    return f"{say(trigger.status).capitalize()}: {trigger.reason}"


def _theta_text(triggers: HedgeTriggerSet) -> str:
    """Say the theta reading, and where its one check is made.

    Annual theta is checked once, against the carry budget, so this row
    shows no band of its own (#583).
    """
    pct = triggers.metrics.theta_cost_pct
    if triggers.theta_unmeasured is not None or pct is None:
        return (
            f"{say(TriggerStatus.UNAVAILABLE).capitalize()}: "
            f"{triggers.theta_unmeasured}"
        )
    return (
        f"{format_pct(pct, of='the book', places=2)} {PER_YEAR}. It is checked "
        "once, against the carry budget: the Annual carry cost row under "
        "Compliance."
    )


def _rally_keys(records: list[RollStatusRecord]) -> list[str]:
    """Return the roll items of the legs whose rally trigger has fired."""
    return [
        roll_key(r.position.structure_id, r.position.position_id)
        for r in records
        if r.rally_trigger.verdict in {RollVerdict.REVIEW, RollVerdict.ROLL}
    ]


def _hedge_triggers_panel_view(
    triggers: HedgeTriggerSet,
    records: list[RollStatusRecord],
    outcome: QueueOutcome,
) -> Component:
    """Render each trigger's reading, its band and what the queue holds.

    Deliberately **not** merged into the roll panels above: those ask
    "should this tranche be replaced" per position, while these ask "is the
    book still hedged the way policy says" for the book as a whole. They
    are different questions with different thresholds.

    The table says no urgency of its own: its last column is the queue's
    item for that reading, when there is one (#583).
    """
    rows: list[tuple[str, str, Sequence[str]]] = [
        (triggers.delta.label, _banded(triggers.delta), ("trigger:delta",)),
        (
            THETA_LABEL,
            _theta_text(triggers),
            keys_reading(outcome, CARRY_BUDGET_KEY),
        ),
        (triggers.gamma.label, _banded(triggers.gamma), ("trigger:gamma",)),
        (
            triggers.rally.label,
            _banded(triggers.rally),
            _rally_keys(records),
        ),
    ]
    header = html.Tr(
        [html.Th("Trigger"), html.Th("Reading and band"), html.Th("Queue")],
    )
    body = [
        html.Tr(
            [
                html.Td(label),
                html.Td(reading),
                html.Td(queue_pointer(outcome, keys)),
            ],
        )
        for label, reading, keys in rows
    ]
    return html.Div(
        [
            question_line(
                "Is the book still hedged the way policy says?",
                _triggers_answer(triggers),
            ),
            html.P(
                "Book-level rebalance triggers — distinct from the roll "
                "panels above, which judge each tranche separately. These "
                "ask whether the book as a whole is still hedged the way "
                "the IPS says. Past an outer line is worth reviewing a "
                "rebalance; it is not a policy limit. The action queue "
                "alone says what to do and how soon; days to expiry are "
                "the roll panels'.",
                className="plain-language",
            ),
            html.Table(
                [html.Thead(header), html.Tbody(body)],
                className="planning-table",
            ),
        ],
    )


def _triggers_answer(triggers: HedgeTriggerSet) -> str:
    """Count the readings past a line, from the rows the table shows.

    Theta is left out: its check is the carry budget's. Expiry is the roll
    panels'.
    """
    readings = (triggers.delta, triggers.gamma, triggers.rally)
    past = sum(t.status is TriggerStatus.ACTION for t in readings)
    if past:
        what = (
            "reading is past its outer line"
            if past == 1
            else "readings are past their outer lines"
        )
        return f"{past} {what}; the queue says what is asked."
    if any(t.status is TriggerStatus.UNAVAILABLE for t in readings):
        return f"{PARTLY_UNMEASURED.capitalize()}: a trigger could not be read."
    return "No delta, gamma or rally reading is past an outer line."


def _render_hedge_triggers_panel_logic(
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    queue: Callable[[], QueueOutcome],
) -> Component:
    """Render the hedge rebalance triggers for the current book."""
    return _safe_render(
        lambda: _hedge_triggers_panel_view(
            evaluate_hedge_trigger_set(
                portfolio,
                HedgeTriggerThresholds.from_ips(ips_config.triggers),
            ),
            evaluate_roll_status(portfolio, ips_config),
            queue(),
        ),
    )


def layout(
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    basis_book_greeks: str,
    queue: Callable[[], QueueOutcome],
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
                    queue=queue,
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
        return _safe_render(
            lambda: _render_hedge_triggers_panel_logic(
                portfolio=app.program_state.portfolio,
                ips_config=ips_config,
                queue=lambda: build_queue(app, ips_config),
            ),
        )
