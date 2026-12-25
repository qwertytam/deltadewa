"""PLANNING zone: the Roll Plan panel.

Deliberately a separate panel from the Roll Status by Tranche table
(``roll_status.py``), and deliberately not a second opinion on the same
question. The table grades each tranche's three triggers; this turns
those grades into one action per long put, applying the handbook's
gamma/theta nuance the table's verdicts have no vocabulary for — and
says what to roll *to* and what that would cost.

``basis_crash_skew`` is a parameter, not a module constant: every
PLANNING panel that prices the IPS crash shares this basis chip text,
so the string lives in ``page.py`` and is passed down.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from dash import Input, Output, html

from deltadewa.analysis.convexity_band import NOT_MEASURED
from deltadewa.analysis.priced_book import lots_not_priced
from deltadewa.analysis.queue_items import convexity_waits_on
from deltadewa.analysis.roll_planner import (
    RollAction,
    action_lines,
    build_roll_plan,
)
from deltadewa.analysis.roll_status import RollVerdict, convexity_unchecked
from deltadewa.analysis.roll_target import target_detail, target_line
from deltadewa.analysis.sentences import Context, sentence
from deltadewa.analysis.vocabulary import NO_WORD, PARTLY_UNMEASURED, say
from deltadewa.app.basis_chip import basis_chip
from deltadewa.app.panel_guard import safe_render as _safe_render
from deltadewa.app.panel_head import question_line
from deltadewa.app.queue_block import build_queue
from deltadewa.app.section_nav import SectionSpec
from deltadewa.app.unpriced import with_unpriced_note
from deltadewa.formatters.values import (
    GAMMA_UNIT,
    PER_DAY,
    format_count,
    format_date,
    format_index,
    format_money,
    format_number,
    format_strike,
)
from deltadewa.reporting.queue_render import on_breach_sentence

from ..book import BOOK_VERSION_STORE

if TYPE_CHECKING:
    from collections.abc import Callable

    from dash.development.base_component import Component

    from deltadewa.analysis.queue_items import QueueOutcome
    from deltadewa.analysis.roll_planner import RollPlanRecord
    from deltadewa.analysis.roll_target import RollTarget
    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio

#: #357: this panel's TOC entry and heading id, from one source.
SECTION: Final[SectionSpec] = SectionSpec(
    anchor_id="section-roll-plan",
    title="Roll plan",
)


#: Why a re-strike keeps its expiry (#556, #585).
_KEEPS_EXPIRY: Final = (
    "The expiry is kept: the time trigger does not ask for a later one."
)


def _roll_cost(cost: float | None, gap: str | None) -> str:
    """Show a roll's cost, why it is unmeasured, or that none applies."""
    if cost is not None:
        return format_money(cost, signed=True)
    if gap is not None:
        return f"{NOT_MEASURED}: {gap}"
    return NO_WORD


def _held(record: RollPlanRecord) -> str:
    """Name the expiry and contract count a leg's figures assume."""
    position = record.position
    held_to = format_date(position.option.maturity_date)
    return f"{held_to} x {format_number(position.quantity, signed=True)}"


def _restruck(record: RollPlanRecord) -> str:
    """Name one leg of a netted cost: what is held and its new strike."""
    leg = _plan_leg_text(record, show_structure_suffix=False)
    if record.verdict is RollVerdict.EXPIRED:
        return f"{leg}, {_held(record)} (expired, not in the netted cost)"
    if record.leg_target_strike is None:
        return f"{leg}, {_held(record)}"
    target = format_index(record.leg_target_strike)
    return f"{leg}, {_held(record)} to {target}"


def _assumes(record: RollPlanRecord) -> str:
    """Say what a standalone leg's target and cost assume (#556)."""
    return (
        "Re-strike at the held expiry, same contracts: "
        f"{_held(record)}. {_KEEPS_EXPIRY}"
    )


def _detail(target: RollTarget) -> str:
    """Add to the target's carry what the held lots are valued at."""
    if not target.close_origins:
        return target_detail(target)
    sources = ", ".join(say(origin).lower() for origin in target.close_origins)
    return (
        f"{target_detail(target)} Held lots are valued at their priced "
        f"value: {sources}."
    )


def _cost_cell(
    record: RollPlanRecord, *, grouped: bool
) -> list[str | html.Div]:
    """Say what the roll costs, and what that figure assumes.

    A grouped row's header says the whole structure's figures, so the leg
    rows under it do not repeat them.
    """
    target = record.time_target
    if target is not None:
        # Only the leg the target is built around carries it in the table.
        if record.action is None:
            return [NO_WORD]
        cost = _roll_cost(target.net_cost, target.gap)
        if target.net_cost is not None:
            cost = f"As held: {cost}"
        if grouped:
            return [cost]
        return [
            cost,
            html.Div(target_line(target), className="field-hint"),
            html.Div(_detail(target), className="field-hint"),
        ]
    cost = _roll_cost(
        record.roll_up_cost,
        record.roll_cost_gap,
    )
    if grouped:
        return [cost]
    notes = [
        html.Div(text, className="field-hint")
        for text in (
            None if record.target_strike is None else _assumes(record),
            record.structure_note,
        )
        if text is not None
    ]
    return [cost, *notes]


def _forecast(record: RollPlanRecord) -> list[Component]:
    """Name the date a held leg is forecast to be rolled by (#656).

    The headline's countdown, the queue's "at the next roll" and the digest
    already date a leg whose action is HOLD at its forecast window. The plan
    says the same date, labelled as a forecast, so every surface names one.
    """
    if record.forecast_by is None:
        return []
    return [
        html.Div(
            sentence(
                "roll.forecast_by",
                context=Context.CARD,
                date=record.forecast_by,
            ),
            className="field-hint",
        ),
    ]


def _roll_plan_row(record: RollPlanRecord, *, grouped: bool = False) -> html.Tr:
    """One long put's recommended action, proposal, and reasoning.

    The reasoning cell is not decoration. ``DELAY`` is a recommendation
    to *not* act on a trigger that has fired, so it has to arrive with
    its justification attached or it reads as the tool losing the
    signal.

    Args:
        record: The leg to render.
        grouped: Whether this row sits under a
            :func:`_plan_group_header_row` — when it does, the header
            already names the structure, so the leg text drops the
            redundant ``(structure_id)`` suffix (#333).

    """
    # A long leg's own new strike, not the one its structure is built
    # around: two long puts in one tag each move to their own (#570).
    own = (
        record.leg_target_strike
        if record.leg_target_strike is not None
        else record.target_strike
    )
    strike_text = (
        format_index(own)
        if own is not None and record.target_strike is not None
        else NO_WORD
    )
    excluded = record.action is None
    # The label carries the date for a dated action (#461), from the one
    # function every surface uses.
    action_text = (
        action_lines(record.action_label)
        if record.action_label is not None
        # HOLD is nothing to do, and no page prints it (9c.5, B3).
        and record.action is not RollAction.HOLD
        else NO_WORD
    )
    action_class = (
        "verdict-badge verdict-badge--excluded"
        if record.action is None
        else f"verdict-badge verdict-badge--{record.action.value.lower()}"
    )
    row_classes = " ".join(
        cls
        for cls in (
            "plan-row--excluded" if excluded else None,
            "plan-row--grouped" if grouped else None,
        )
        if cls is not None
    )
    return html.Tr(
        [
            html.Td(
                [
                    html.Span(action_text, className=action_class),
                    *_forecast(record),
                ],
            ),
            html.Td(_plan_leg_text(record, show_structure_suffix=not grouped)),
            html.Td(strike_text),
            html.Td(_cost_cell(record, grouped=grouped)),
            html.Td(
                f"{format_number(record.gamma, places=4)} / "
                f"{format_money(record.theta, places=2)}",
            ),
            html.Td(record.rationale, className="plan-rationale"),
        ],
        className=row_classes or None,
    )


def _plan_leg_text(
    record: RollPlanRecord,
    *,
    show_structure_suffix: bool = True,
) -> str:
    """Name the leg, and the structure it rolls with when it has one.

    ``show_structure_suffix=False`` drops the ``(structure_id)`` suffix for
    a row already sitting under that structure's group header (#333) — the
    tag would otherwise be said twice.
    """
    position = record.position
    leg = (
        f"{position.option.option_type.value} "
        f"{format_strike(position.option.strike_price)}"
    )
    if record.structure_id is None or not show_structure_suffix:
        return leg
    return f"{leg} ({record.structure_id})"


def _group_plan_records(
    records: list[RollPlanRecord],
) -> list[tuple[str | None, list[RollPlanRecord]]]:
    """Cluster *records* by ``structure_id`` for display only (#333).

    Pure rendering grouping — the underlying records are unchanged, one
    per leg, in whatever order ``build_roll_plan`` returned them. This
    only decides how they're clustered on screen: legs sharing a tag move
    together, in the order their tag was first seen; a leg with no tag is
    always its own singleton group. Mirrors
    :func:`~deltadewa.analysis.roll_planner.group_into_structures`'s own
    tag-or-singleton grouping, but over :class:`RollPlanRecord` rather
    than ``OptionPosition``.
    """
    grouped: dict[object, list[RollPlanRecord]] = {}
    for record in records:
        tag = record.structure_id
        key: object = tag if tag is not None else object()
        grouped.setdefault(key, []).append(record)
    return [(legs[0].structure_id, legs) for legs in grouped.values()]


def _header_count(legs: list[RollPlanRecord], note: str | None) -> int:
    """Count the legs a group header names (#635).

    The legs that roll together, priced or not, which is the set the plan's
    "N other legs" reasoning counts. With a leg to settle first the header
    does not say they roll together, and names the tag's own rows.
    """
    return len(legs) if note else legs[0].structure_legs


def _plan_group_header_row(
    structure_id: str,
    legs: list[RollPlanRecord],
) -> html.Tr:
    """One header row naming a multi-leg structure's grouped rows (#333).

    Target strike and roll-up cost are already identical across every leg
    in the group — netted once in ``roll_planner`` — so they are stated
    here rather than repeated silently on each leg row below.
    """
    note = next((r.structure_note for r in legs if r.structure_note), None)
    # With a leg to settle first, not every leg of the tag rolls.
    together = "" if note else ", which roll together"
    target = next(
        (r.time_target for r in legs if r.time_target is not None),
        None,
    )
    if target is not None:
        return html.Tr(
            html.Td(
                [
                    (
                        f"{structure_id} — "
                        f"{format_count(_header_count(legs, note), 'leg')}"
                        f"{together}. "
                        f"{target_line(target)}"
                    ),
                    html.Div(_detail(target), className="field-hint"),
                ],
                colSpan=6,
                className="plan-group-header",
            ),
        )
    priced = next((r for r in legs if r.target_strike is not None), None)
    left_out = "" if note is None else f" {note}"
    if priced is None or priced.target_strike is None:
        # Nothing anchors a roll: no claim that the legs move together.
        text = (
            f"{structure_id} — {format_count(len(legs), 'leg')}: "
            f"no roll target.{left_out}"
        )
    else:
        cost_text = _roll_cost(
            priced.roll_up_cost,
            priced.roll_cost_gap,
        )
        assumed = "; ".join(_restruck(r) for r in legs)
        strike = format_index(priced.target_strike)
        text = (
            f"{structure_id} — "
            f"{format_count(_header_count(legs, note), 'leg')}{together} "
            f"(if rolled today: target {strike}; the "
            f"structure, netted: {cost_text}). Each leg re-struck at its held "
            f"expiry with the same contracts: {assumed}. "
            f"{_KEEPS_EXPIRY}{left_out}"
        )
    return html.Tr(
        html.Td(text, colSpan=6, className="plan-group-header"),
    )


def _plan_answer(
    records: list[RollPlanRecord],
    *,
    unpriced: int,
    unchecked: str | None = None,
    waits_on: str | None = None,
) -> str:
    """Count what the plan's own rows below say.

    "No" is never said with a lot unpriced: the time trigger needs only the
    contract's terms, and the plan has no row for that lot. Nor with a
    trigger *unchecked*: see ``roll_status.convexity_unchecked``.
    """
    expired = sum(r.verdict is RollVerdict.EXPIRED for r in records)
    now = sum(r.action is RollAction.ROLL_NOW for r in records)
    dated = sum(r.action is RollAction.ROLL_BY for r in records)
    deferred = sum(r.action is RollAction.DELAY for r in records)
    on_breach = sum(r.action is RollAction.ON_BREACH for r in records)
    acting = (
        f" {on_breach_sentence(on_breach, more=True, waits_on=waits_on)}"
        if on_breach
        else ""
    )
    asks = [
        f"{format_count(count, 'leg')} {phrase}"
        for count, phrase in (
            (now, "at ROLL NOW"),
            (dated, "to roll by a date"),
            (expired, "expired and not settled"),
        )
        if count
    ]
    unread = f" {lots_not_priced(unpriced)}: not checked." if unpriced else ""
    if unchecked:
        unread = f" {PARTLY_UNMEASURED.capitalize()}: {unchecked}."
    if asks:
        return f"Yes: {', '.join(asks)}.{acting}{unread}"
    if deferred:
        return (
            f"Not yet, but watch: {format_count(deferred, 'leg')} deferred."
            f"{acting}{unread}"
        )
    if on_breach:
        shortfall = on_breach_sentence(on_breach, waits_on=waits_on)
        # A leg the plan has nothing for can still have fired its own.
        if any(r.action is None and r.own_trigger_fired for r in records):
            return (
                "Not yet, but watch: a leg with its own trigger fired has no "
                f"roll decided, below. {shortfall}{unread}"
            )
        return f"Not on their own triggers. {shortfall}{unread}"
    # A leg graded REVIEW or ROLL with no action, or one still HOLD because
    # its condition could not be checked, is not a "no".
    if any(
        r.action in {None, RollAction.HOLD}
        and r.verdict in {RollVerdict.REVIEW, RollVerdict.ROLL}
        for r in records
    ):
        return (
            "Not yet, but watch: a leg with a trigger fired has no roll "
            f"decided, below.{unread}"
        )
    if unpriced:
        return f"{NOT_MEASURED.capitalize()}: {lots_not_priced(unpriced)}."
    if unchecked:
        return f"{NOT_MEASURED.capitalize()}: {unchecked}."
    return "No."


def _roll_plan_panel_view(
    records: list[RollPlanRecord],
    *,
    unpriced: int = 0,
    waits_on: str | None = None,
) -> Component:
    """Render the per-put roll plan: action, proposal, and reasoning.

    Deliberately a separate panel from the roll status table below it,
    and deliberately not a second opinion on the same question. The
    table grades each tranche's three triggers; this turns those grades
    into one action per long put, applying the handbook's gamma/theta
    nuance that the table's verdicts have no vocabulary for — and says
    what to roll *to* and what that would cost.
    """
    intro = html.P(
        "One recommended action per leg — what to roll it to, and what "
        "that roll would cost. Built on the same trigger results as the "
        "roll status table below. The plan makes no recommendation for "
        "some legs that table shows (a short leg, a call, an expired "
        "lot): each is listed here with why. Two things "
        "can stop a fired trigger from becoming a roll: the handbook's "
        "gamma/theta judgement defers one that is warranted (DELAY), and "
        "a trigger whose own action is conditional — the rally REVIEW "
        "band — can have that condition come back false, in which case no "
        "roll is warranted at all (CHECKED). A convexity shortfall is the "
        "whole book's, so it asks for no roll of a leg on its own: the leg "
        f"reads {say(RollAction.ON_BREACH)}, the shortfall is one decision in "
        "the action queue, and the target here is what acting on it by "
        "rolling would look like. A leg in the review buffer "
        "before the roll window, approaching it but not yet inside it, is "
        "due rather than overdue: it reads ROLL BY the date the window "
        "opens (or the last session before it, when the market is closed "
        "that day), and reads ROLL NOW from that window's first trading "
        "day. "
        "A leg whose time trigger has flagged it is moved out to a later "
        "listed expiry, priced and sized off the fetched chain. "
        "Each says why in the reasoning cell. Legs that get no "
        "recommendation of their own — short legs of a spread, non-puts, "
        "expired legs — are still listed, greyed, with the reason: a leg "
        "the planner skipped must never just be absent.",
        className="plain-language",
    )
    question = question_line(
        "Do any legs need rolling, and to what?",
        _plan_answer(
            records,
            unpriced=unpriced,
            unchecked=convexity_unchecked(
                (r.convexity for r in records),
                unpriced=unpriced,
            ),
            waits_on=waits_on,
        ),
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
            html.Th("Action"),
            html.Th("Position"),
            html.Th("Target strike"),
            html.Th("Roll-up cost (structure, netted; + is paid)"),
            html.Th(f"Gamma ({GAMMA_UNIT}) / theta ($ {PER_DAY})"),
            html.Th("Reasoning"),
        ],
    )
    rows: list[html.Tr] = []
    for structure_id, legs in _group_plan_records(records):
        if structure_id is not None and len(legs) > 1:
            rows.append(_plan_group_header_row(structure_id, legs))
            rows.extend(_roll_plan_row(r, grouped=True) for r in legs)
        else:
            rows.extend(_roll_plan_row(r) for r in legs)
    return html.Div(
        [
            question,
            intro,
            html.Table(
                [
                    html.Thead(header),
                    html.Tbody(rows),
                ],
                className="planning-table",
            ),
        ],
    )


def _render_roll_plan_panel_logic(
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    queue: Callable[[], QueueOutcome],
) -> Component:
    """Render the roll plan for every long put in the book."""
    return _safe_render(
        lambda: with_unpriced_note(
            portfolio,
            "No roll plan for",
            lambda: _roll_plan_panel_view(
                build_roll_plan(portfolio, ips_config),
                unpriced=len(portfolio.unpriced_legs),
                waits_on=convexity_waits_on(queue()),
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
    """Build the Roll Plan panel."""
    return html.Div(
        [
            html.H3(
                [SECTION.title, basis_chip(basis_crash_skew)],
                id=SECTION.anchor_id,
            ),
            html.Div(
                _render_roll_plan_panel_logic(
                    portfolio=portfolio,
                    ips_config=ips_config,
                    queue=queue,
                ),
                id="plan-roll-plan-panel",
            ),
        ],
        className="panel",
    )


def register(app: ProgramDashApp, *, ips_config: IpsConfig) -> None:
    """Wire the Roll Plan panel's re-render callback."""

    @app.callback(
        Output("plan-roll-plan-panel", "children"),
        Input(BOOK_VERSION_STORE, "data"),
    )
    def _render_roll_plan_panel(_version: int) -> Component:
        return _safe_render(
            lambda: _render_roll_plan_panel_logic(
                portfolio=app.program_state.portfolio,
                ips_config=ips_config,
                queue=lambda: build_queue(app, ips_config),
            ),
        )
