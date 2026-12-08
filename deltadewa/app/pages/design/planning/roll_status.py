"""PLANNING zone: the Roll Status by Tranche panel.

The evidence layer under the Roll Plan panel above it: every position
(not just long puts) and every trigger reading behind its verdict. See
``roll_plan.py`` for why the two are deliberately separate panels
rather than a second opinion on the same question.

``basis_crash_skew`` is a parameter, not a module constant: every
PLANNING panel that prices the IPS crash shares this basis chip text,
so the string lives in ``page.py`` and is passed down.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from dash import Input, Output, html

from deltadewa.analysis.roll_planner import (
    leg_action,
    leg_action_label,
    unplanned_note,
)
from deltadewa.analysis.roll_status import RollVerdict, evaluate_roll_status
from deltadewa.analysis.vocabulary import (
    NO_WORD,
    roll_word,
    say,
)
from deltadewa.app import format as fmt
from deltadewa.app.basis_chip import basis_chip
from deltadewa.app.panel_guard import safe_render as _safe_render
from deltadewa.app.panel_head import question_line
from deltadewa.app.section_nav import SectionSpec
from deltadewa.app.unpriced import with_unpriced_note

from ..book import BOOK_VERSION_STORE

if TYPE_CHECKING:
    from dash.development.base_component import Component

    from deltadewa.analysis.roll_planner import LegAction
    from deltadewa.analysis.roll_status import MoneynessDrift, RollStatusRecord
    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.ips_config import IpsConfig, IpsTriggers
    from deltadewa.portfolio.core import OptionPortfolio

#: #357: this panel's TOC entry and heading id, from one source.
SECTION: Final[SectionSpec] = SectionSpec(
    anchor_id="section-roll-status",
    title="Roll status by tranche",
)


def _otm_pair_text(moneyness: MoneynessDrift) -> str:
    """Format "entry OTM% / current OTM%", entry as NO_WORD when unrecorded."""
    entry = (
        fmt.signed_percent(moneyness.entry_otm_pct)
        if moneyness.entry_otm_pct is not None
        else NO_WORD
    )
    return f"{entry} / {fmt.signed_percent(moneyness.current_otm_pct)}"


def _dte_text(record: RollStatusRecord) -> str:
    """Days-to-maturity cell — or the expiry date for a leg already gone.

    ``-435d / 180d`` is technically the day count but reads as an extreme
    roll urgency; the sign is the only signal and it is easy to miss (#373).
    """
    if record.verdict is RollVerdict.EXPIRED:
        return f"expired {record.position.option.maturity_date.date()}"
    return f"{record.days_to_maturity}d / {record.roll_window_days:g}d"


def _leg_convexity_text(record: RollStatusRecord) -> str:
    """Render this leg's own contribution to book crash convexity (#306).

    The neighbouring Convexity cell is a **book-level** gate — the IPS band
    is stated against the whole book, so it cannot be applied per leg. This
    cell is the per-tranche number that gate never carried: contributions
    sum exactly to the book figure, so this is the column that answers
    *which* tranche to roll.

    ``n/a`` for an expired leg, which was never priced — not ``+0.00``,
    which would read as a worthless leg rather than an unpriced one.
    """
    contribution = record.leg_convexity_contribution_pct
    if contribution is None:
        return NO_WORD
    return f"{contribution:+.2f} pp"


def _decided_elsewhere(
    record: RollStatusRecord,
    decided: LegAction | None,
) -> str:
    """Name the deciding trigger beside a rally review that lost (#473).

    A rally in its review band can say the protection target is still met
    in the same row as ``ROLL BY``; the action is another trigger's.
    """
    if (
        decided is None
        or decided.driver in {None, "rally"}
        or record.rally_trigger.verdict is not RollVerdict.REVIEW
    ):
        return ""
    return f" The {decided.driver} trigger decides this leg."


def _roll_record_row(
    record: RollStatusRecord,
    ips_triggers: IpsTriggers,
    *,
    unplanned: str | None = None,
) -> html.Tr:
    """One position's roll status, with all three trigger reasons (G3).

    The verdict cell carries the plan's action under the badge (#461), from
    the same call the roll plan above makes, so a REVIEW leg reads
    ``ROLL BY <date>`` here exactly as it does there.
    """
    position = record.position
    action = leg_action_label(record, ips_triggers=ips_triggers)
    decided = leg_action(record, ips_triggers=ips_triggers)
    cost_text = fmt.roll_cost(
        record.estimated_roll_up_cost,
        record.roll_cost_gap,
        show=lambda cost: fmt.currency(cost, decimals=2),
    )
    return html.Tr(
        [
            html.Td(
                [
                    html.Span(
                        roll_word(record),
                        className=(
                            "verdict-badge verdict-badge--"
                            f"{record.verdict.value.lower()}"
                        ),
                    ),
                    *(
                        [
                            html.Span(
                                fmt.action_lines(action),
                                className="roll-action",
                            ),
                        ]
                        if action is not None
                        else []
                    ),
                    *(
                        [html.Div(unplanned, className="roll-unplanned")]
                        if unplanned is not None
                        else []
                    ),
                ],
            ),
            html.Td(
                f"{position.option.option_type.value} "
                f"{position.option.strike_price:,.0f}",
            ),
            html.Td(_otm_pair_text(record.moneyness)),
            html.Td(_dte_text(record)),
            html.Td(cost_text),
            html.Td(_leg_convexity_text(record)),
            html.Td(
                f"Time: {say(record.time_trigger.verdict)} — "
                f"{record.time_trigger.reason}"
            ),
            html.Td(
                f"Convexity (book): {say(record.convexity_trigger.verdict)}"
                f" — {record.convexity_trigger.reason}",
            ),
            html.Td(
                f"Rally: {say(record.rally_trigger.verdict)} — "
                f"{record.rally_trigger.reason}"
                f"{_decided_elsewhere(record, decided)}",
            ),
        ],
    )


def _roll_panel_view(
    records: list[RollStatusRecord],
    ips_triggers: IpsTriggers,
) -> Component:
    """Render the per-position roll table.

    The evidence layer under the roll plan above: every position (not
    just long puts) and every trigger reading behind its verdict.
    """
    intro = html.P(
        "The evidence behind the roll plan above — every position in "
        "the book, and how each of its three IPS triggers reads. The "
        "plan turns these results into an action; this table is where "
        "you check one. Its roll-up cost is a re-strike of that leg at its "
        "held expiry with the same contracts, which does not answer a time "
        "trigger; for a leg the time trigger has flagged, the roll plan "
        "works out the later expiry.",
        className="plain-language",
    )
    flagged = sum(
        r.verdict in {RollVerdict.REVIEW, RollVerdict.ROLL, RollVerdict.EXPIRED}
        for r in records
    )
    question = question_line(
        "Which legs have a trigger asking for attention?",
        f"{flagged} of {len(records)} priced legs."
        if flagged
        else f"None of the {len(records)} priced legs.",
    )
    if not records:
        return html.Div(
            [
                question,
                intro,
                html.P(
                    "No positions in the book yet.",
                    className="plain-language",
                ),
            ],
        )

    header = html.Tr(
        [
            html.Th("Verdict"),
            html.Th("Position"),
            # The basis travels with the header (#412). "(book)" was
            # already on the convexity column; these two are the per-leg
            # counterparts, and the book's legs currently share one
            # entry_spot, which makes every row's rally read identically —
            # indistinguishable from a book-level figure broadcast down the
            # column unless the header says which it is.
            html.Th("OTM entry / now (this leg)"),
            html.Th("DTE / window"),
            html.Th("Est. roll-up cost (this leg alone)"),
            html.Th("This leg's convexity"),
            html.Th("Time trigger"),
            html.Th("Convexity trigger (book)"),
            html.Th("Rally trigger (this leg)"),
        ],
    )
    rows = [
        _roll_record_row(
            record,
            ips_triggers,
            unplanned=unplanned_note(record, records),
        )
        for record in records
    ]
    return html.Div(
        [
            question,
            intro,
            html.Table(
                [html.Thead(header), html.Tbody(rows)],
                className="planning-table",
            ),
        ],
    )


def _render_roll_panel_logic(
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
) -> Component:
    """Render the roll status table for every position in the book."""
    return _safe_render(
        lambda: with_unpriced_note(
            portfolio,
            "No roll verdict for",
            lambda: _roll_panel_view(
                evaluate_roll_status(portfolio, ips_config),
                ips_config.triggers,
            ),
        ),
    )


def layout(
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    basis_crash_skew: str,
) -> html.Div:
    """Build the Roll Status by Tranche panel."""
    return html.Div(
        [
            html.H3(
                [
                    SECTION.title,
                    basis_chip(basis_crash_skew),
                ],
                id=SECTION.anchor_id,
            ),
            html.Div(
                _render_roll_panel_logic(
                    portfolio=portfolio,
                    ips_config=ips_config,
                ),
                id="plan-roll-panel",
            ),
        ],
        className="panel",
    )


def register(app: ProgramDashApp, *, ips_config: IpsConfig) -> None:
    """Wire the Roll Status by Tranche panel's re-render callback."""

    @app.callback(
        Output("plan-roll-panel", "children"),
        Input(BOOK_VERSION_STORE, "data"),
    )
    def _render_roll_panel(_version: int) -> Component:
        return _render_roll_panel_logic(
            portfolio=app.program_state.portfolio,
            ips_config=ips_config,
        )
