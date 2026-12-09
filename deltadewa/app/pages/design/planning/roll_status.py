"""PLANNING zone: the Roll Status by Tranche panel.

The evidence layer under the Roll Plan panel above it: every position
(not just long puts) and each of its own trigger readings. It says no
urgency of its own: a leg's one word is the plan's action, and the queue
says how soon (#583). See
``roll_plan.py`` for why the two are deliberately separate panels
rather than a second opinion on the same question.

``basis_crash_skew`` is a parameter, not a module constant: every
PLANNING panel that prices the IPS crash shares this basis chip text,
so the string lives in ``page.py`` and is passed down.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from dash import Input, Output, html

from deltadewa.analysis.breach_text import CONVEXITY_FLOOR_KEY
from deltadewa.analysis.convexity_band import format_band_edge
from deltadewa.analysis.queue_items import convexity_waits_on, keys_reading
from deltadewa.analysis.roll_planner import (
    RollAction,
    leg_action,
    unplanned_note,
)
from deltadewa.analysis.roll_status import (
    RollVerdict,
    convexity_unchecked,
    evaluate_roll_status,
)
from deltadewa.analysis.runs import roll_key
from deltadewa.analysis.vocabulary import NO_WORD
from deltadewa.app.basis_chip import basis_chip
from deltadewa.app.leg_badge import leg_badge
from deltadewa.app.panel_guard import safe_render as _safe_render
from deltadewa.app.panel_head import question_line
from deltadewa.app.queue_block import build_queue, queue_pointer
from deltadewa.app.section_nav import SectionSpec
from deltadewa.app.unpriced import with_unpriced_note
from deltadewa.formatters.values import (
    format_date,
    format_days,
    format_pct,
    format_pp,
    format_strike,
)
from deltadewa.reporting.queue_render import on_breach_sentence

from ..book import BOOK_VERSION_STORE

if TYPE_CHECKING:
    from collections.abc import Callable

    from dash.development.base_component import Component

    from deltadewa.analysis.queue_items import QueueOutcome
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
        format_pct(moneyness.entry_otm_pct, of=None, signed=True)
        if moneyness.entry_otm_pct is not None
        else NO_WORD
    )
    now = format_pct(moneyness.current_otm_pct, of=None, signed=True)
    return f"{entry} / {now}"


def _dte_text(record: RollStatusRecord) -> str:
    """Days-to-maturity cell — or the expiry date for a leg already gone.

    ``-435d / 180d`` is technically the day count but reads as an extreme
    roll urgency; the sign is the only signal and it is easy to miss (#373).
    """
    if record.verdict is RollVerdict.EXPIRED:
        return f"expired {format_date(record.position.option.maturity_date)}"
    window = format_band_edge(record.roll_window_days)
    return f"{format_days(record.days_to_maturity)} / {window} days"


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
    return format_pp(contribution, places=2)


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


def _action_cell(
    record: RollStatusRecord,
    ips_triggers: IpsTriggers,
    unplanned: str | None,
) -> html.Td:
    """Say the plan's action for a leg, or that it is expired.

    The same call the roll plan above makes (#461), and the only word the
    row says of what to do: a trigger's grade is not an urgency (#583).
    """
    note = (
        []
        if unplanned is None
        else [html.Div(unplanned, className="roll-unplanned")]
    )
    return html.Td([leg_badge(record, ips_triggers), *note])


def _item_keys(
    record: RollStatusRecord,
    ips_triggers: IpsTriggers,
    outcome: QueueOutcome,
) -> list[str]:
    """Return the queue items that would act on this leg.

    A leg that rolls only on adding convexity has no roll item of its own:
    what it waits on is the item carrying that breach (#592).
    """
    if record.verdict is RollVerdict.EXPIRED:
        expiry = record.position.option.maturity_date.date()
        return [f"expiry:{expiry.isoformat()}"]
    own = roll_key(record.position.structure_id, record.position.position_id)
    decided = leg_action(record, ips_triggers=ips_triggers)
    if decided is None or decided.action is not RollAction.ON_BREACH:
        return [own]
    return [own, *keys_reading(outcome, CONVEXITY_FLOOR_KEY)]


def _roll_record_row(
    record: RollStatusRecord,
    ips_triggers: IpsTriggers,
    *,
    unplanned: str | None = None,
    queued: Component | str = NO_WORD,
) -> html.Tr:
    """One position: its action, its queue item and its own readings."""
    position = record.position
    decided = leg_action(record, ips_triggers=ips_triggers)
    return html.Tr(
        [
            _action_cell(record, ips_triggers, unplanned),
            html.Td(queued),
            html.Td(
                f"{position.option.option_type.value} "
                f"{format_strike(position.option.strike_price)}",
            ),
            html.Td(_otm_pair_text(record.moneyness)),
            html.Td(_dte_text(record)),
            html.Td(_leg_convexity_text(record)),
            html.Td(record.time_trigger.reason),
            html.Td(
                f"{record.rally_trigger.reason}"
                f"{_decided_elsewhere(record, decided)}",
            ),
        ],
    )


def _roll_answer(
    records: list[RollStatusRecord],
    ips_triggers: IpsTriggers,
    outcome: QueueOutcome,
) -> str:
    """Count the legs the plan asks something of, from the rows below."""
    actions = [
        leg_action(record, ips_triggers=ips_triggers) for record in records
    ]
    asking = {RollAction.ROLL_NOW, RollAction.ROLL_BY, RollAction.DELAY}
    flagged = sum(
        record.verdict is RollVerdict.EXPIRED
        or (decided is not None and decided.action in asking)
        or unplanned_note(record, records) is not None
        for record, decided in zip(records, actions, strict=True)
    )
    waiting = sum(
        decided is not None and decided.action is RollAction.ON_BREACH
        for decided in actions
    )
    answer = (
        f"{flagged} of {len(records)} priced legs."
        if flagged
        else f"None of the {len(records)} priced legs."
    )
    if waiting:
        waits_on = convexity_waits_on(outcome)
        answer = f"{answer} {on_breach_sentence(waiting, waits_on=waits_on)}"
    # An unread trigger grades HOLD, which is not a "none" (#577). A lot
    # nothing prices is named above the table.
    unchecked = convexity_unchecked(
        (record.convexity for record in records),
        unpriced=0,
    )
    return f"{answer} Not checked: {unchecked}." if unchecked else answer


def _roll_panel_view(
    records: list[RollStatusRecord],
    ips_triggers: IpsTriggers,
    outcome: QueueOutcome,
) -> Component:
    """Render the per-position roll table.

    The evidence layer under the roll plan above: every position (not
    just long puts), its time and rally readings, and its queue item.
    """
    intro = html.P(
        "The evidence behind the roll plan above — every position in the "
        "book, with its own time and rally readings. Each row's word is the "
        "plan's action; the action queue says how soon. Crash convexity is "
        "the whole book's reading, checked once, under Compliance; what a "
        "roll would cost is in the plan.",
        className="plain-language",
    )
    question = question_line(
        "Which legs have a trigger asking for attention?",
        _roll_answer(records, ips_triggers, outcome),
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
            html.Th("Plan's action"),
            html.Th("Queue"),
            html.Th("Position"),
            # The basis travels with the header (#412): the book's legs may
            # share one entry_spot, which makes every row's rally read
            # identically — indistinguishable from a book-level figure
            # broadcast down the column unless the header says which it is.
            html.Th("OTM entry / now (this leg)"),
            html.Th("DTE / window"),
            html.Th("This leg's convexity"),
            html.Th("Time trigger"),
            html.Th("Rally trigger (this leg)"),
        ],
    )
    rows = [
        _roll_record_row(
            record,
            ips_triggers,
            unplanned=unplanned_note(record, records),
            queued=queue_pointer(
                outcome,
                _item_keys(record, ips_triggers, outcome),
            ),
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
    queue: Callable[[], QueueOutcome],
) -> Component:
    """Render the roll status table for every position in the book."""
    return _safe_render(
        lambda: with_unpriced_note(
            portfolio,
            "No roll action for",
            lambda: _roll_panel_view(
                evaluate_roll_status(portfolio, ips_config),
                ips_config.triggers,
                queue(),
            ),
        ),
    )


def layout(
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    basis_crash_skew: str,
    queue: Callable[[], QueueOutcome],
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
                    queue=queue,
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
        return _safe_render(
            lambda: _render_roll_panel_logic(
                portfolio=app.program_state.portfolio,
                ips_config=ips_config,
                queue=lambda: build_queue(app, ips_config),
            ),
        )
