"""The `/monitor` page: crash-led headline, decisions, position detail.

Read-mostly book review for the non-technical partner (see
``docs/implementation-plan.md`` M2.4). Layout is built once per request
in :func:`render`, at the default dial values; the scenario explorer's
three dials only *update* it afterward, via :func:`register_callbacks`.
No arithmetic happens in this module — every number comes from
``analysis/`` (``monitor_scenario.build_scenario``,
``monitor_scenario.build_scenario_curve``,
``roll_status.evaluate_roll_status``,
``monetization.build_monetization_plan``) and ``reporting.program_report``
(``build_ips_compliance``), and is only formatted here (``app.format``)
or handed to a chart builder (``visualization.crash_charts_plotly``). The
IPS compliance strip itself — section computation and rendering — now
lives in ``app.compliance``, shared with ``/design`` (Batch 8a.4): #298's
single compliance definition, applied to the *page*, not just the digest,
once a second page needed to show it.

Each panel in :func:`render` is built by its own
:func:`~deltadewa.app.panel_guard.safe_render`-wrapped function (#363): a
raise from any panel's analysis calls degrades that one panel to a
visible notice instead of taking the whole page to HTTP 500, which is
what a single expired leg's crash-skew wing solve did before (#362).
"""

from __future__ import annotations

import math
from functools import cache, partial
from typing import TYPE_CHECKING, Any, Final

from dash import Input, Output, Patch, dcc, html, no_update
from dash.development.base_component import Component
from dash.exceptions import PreventUpdate

from deltadewa import __version__
from deltadewa.analysis.convexity_band import NOT_MEASURED
from deltadewa.analysis.crash_repricing import (
    gross_quantity,
    hedge_value,
)
from deltadewa.analysis.monitor_scenario import (
    build_scenario,
    build_scenario_curve,
    ips_anchor_dials,
)
from deltadewa.analysis.priced_book import lots_not_priced
from deltadewa.analysis.pricing_resolution import InputOrigin
from deltadewa.analysis.provenance import build_provenance_ledger
from deltadewa.analysis.roll_planner import (
    RollAction,
    leg_action,
    leg_reason,
    unplanned_note,
)
from deltadewa.analysis.roll_status import (
    RollVerdict,
    convexity_unchecked,
)
from deltadewa.analysis.runs import roll_key
from deltadewa.analysis.sentences import Context, Edged, sentence
from deltadewa.analysis.vocabulary import NO_WORD
from deltadewa.app.bands import band_bar
from deltadewa.app.basis_chip import basis_chip
from deltadewa.app.compliance import verdict_stale_mark
from deltadewa.app.cost_block import cost_block
from deltadewa.app.ips_notice import build_no_ips_layout
from deltadewa.app.leg_badge import leg_badge
from deltadewa.app.legend import word_key_block
from deltadewa.app.market_data import (
    PRICED_ON_QUESTION,
    build_market_data,
    heading_answer,
)
from deltadewa.app.panel_guard import safe_render, safe_value
from deltadewa.app.panel_head import (
    MODEL_VALUE_NOTE,
    collapsed_section,
    question_line,
)
from deltadewa.app.queue_block import (
    QUEUE_SECTION,
    accepted_marks,
    build_queue,
    page_readings,
    queue_block,
    roll_answer,
)
from deltadewa.app.reading_cards import market_line, reading_cards
from deltadewa.app.section_nav import (
    TOP_ANCHOR_ID,
    SectionGroup,
    SectionSpec,
    build_section_nav,
    section_wrapper,
)
from deltadewa.app.shape_notice import shape_notice_text
from deltadewa.app.unpriced import (
    book_figures_not_measured,
    build_unpriced_layout,
    name_with_days,
)
from deltadewa.formatters.values import (
    format_band_edge,
    format_count,
    format_date,
    format_index,
    format_money,
    format_multiple,
    format_number,
    format_pct,
    format_strike,
    format_vol_points,
)
from deltadewa.reporting.headline_numbers import (
    build_headline_numbers,
    valuation_day_line,
)
from deltadewa.reporting.program_report import expired_legs_caveat
from deltadewa.reporting.readings import (
    standing_answer,
    tier_one,
    tier_two,
)
from deltadewa.visualization.crash_charts_plotly import plot_scenario_curve

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from deltadewa.analysis.hedge_efficiency import HedgeEfficiency
    from deltadewa.analysis.monetization import MonetizationPlan
    from deltadewa.analysis.monitor_scenario import ScenarioResult
    from deltadewa.analysis.pricing_resolution import ResolvedInputs
    from deltadewa.analysis.provenance import ProvenanceLedger
    from deltadewa.analysis.queue_items import QueueOutcome
    from deltadewa.analysis.roll_status import RollStatusRecord
    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.ips_config import IpsTriggers
    from deltadewa.portfolio.book_record import LegRecord
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.reporting.headline_numbers import HeadlineNumber
    from deltadewa.reporting.page_readings import PageReadings
    from deltadewa.state import ProgramState

_SPOT_SLIDER_MIN = -50.0
_SPOT_SLIDER_MAX = 10.0
_VOL_SLIDER_MIN = 0.0
_VOL_SLIDER_MAX = 0.30

# #315: hover definitions for the five scenario-numbers headline figures,
# for an operator/partner returning weekly-to-monthly who needs to
# re-load context without re-reading the source. Native title= tooltips,
# matching the one precedent already on this page (Offset ratio's own
# label, below) — no new UI idiom. Each names the exact field it reads
# (see monitor_scenario.ScenarioResult's own docstring) rather than a
# looser paraphrase, so the tooltip and the engine can't drift apart.
_HEDGE_VALUE_SHOCKED_HELP: Final = (
    "What the option legs, long and short (not the underlying), would be "
    "worth if this scenario played out."
)
_HEDGE_GAIN_HELP: Final = (
    "How much the hedge's own value changed under this scenario, from "
    "where it stands today. Away from the IPS crash scenario, a loss is "
    "normal decay and rally erosion for a tail hedge. The roll plan, not "
    "this number, decides whether to act."
)
_UNDERLYING_LOSS_HELP: Final = (
    "How much the underlying shares alone would lose under this "
    "scenario's spot move — the exposure the hedge exists to offset."
)
#: Said where the net would be, for a scenario holding no underlying (#591).
_NO_UNDERLYING_NET: Final = (
    "There is no underlying to net the hedge against, so the net is "
    f"{NOT_MEASURED}. The hedge's gain alone is not hedge and underlying "
    "together."
)

_NET_HELP: Final = (
    "Hedge gain plus underlying loss combined — the bottom line for "
    "hedge and underlying together under this scenario."
)

# #357: this page's TOC entries and each zone's anchor id, in render order
# (12b.1: five zones). /monitor has no zone tier above them (unlike
# /design's BOOK/PLANNING/EXPLORATION), so build_section_nav gets one flat
# SectionGroup below. The shape notice is a footnote inside zone 2, not a
# section of its own: it renders empty on a conforming book.
_SECTION_STANDING: Final = SectionSpec(
    anchor_id="section-standing",
    title="Where the program stands",
)
_SECTION_CRASH_SCENARIO: Final = SectionSpec(
    anchor_id="section-crash-scenario",
    title="Crash scenario",
)
_SECTION_POSITIONS: Final = SectionSpec(
    anchor_id="section-positions",
    title="Positions and rolls",
)
_SECTION_DATA: Final = SectionSpec(
    anchor_id="section-market-data",
    title="Data and health",
)
_SECTIONS: Final = (
    QUEUE_SECTION,
    _SECTION_STANDING,
    _SECTION_CRASH_SCENARIO,
    _SECTION_POSITIONS,
    _SECTION_DATA,
)


def _no_ips_layout(state: ProgramState) -> html.Div:
    """Build the single "no IPS policy loaded" state for the /monitor page."""
    return build_no_ips_layout(
        state,
        title="Monitor",
        lead=(
            "No IPS policy is loaded, so there is no crash anchor to "
            "render this page around."
        ),
        page_class="page-monitor",
    )


def _spot_line(resolution: ResolvedInputs, symbol: str) -> html.P:
    """Say the one spot every number on the page is priced on (A2).

    One spot everywhere: the feed's chain index level, or the operator's
    override of it. The index-close cross-check is on ``/health``, never
    here.

    Args:
        resolution: What priced the book.
        symbol: The program's instrument (``program.instrument``).

    Returns:
        The line above the scenario dials.

    """
    spot = resolution.spot
    if spot is None or spot.value is None:
        return html.P("There is no spot.", className="plain-language")
    source = (
        "your override of the feed's"
        if spot.origin is InputOrigin.OVERRIDE
        else f"the index level at the {format_date(spot.session)} close"
    )
    return html.P(
        f"Book {symbol} spot: {format_index(spot.value, places=2)}, "
        f"{source}. The shocks below move from it.",
        className="plain-language",
    )


def _scenario_numbers(result: ScenarioResult) -> list[Component]:
    """Build the scenario-numbers children.

    Shows hedge value (shocked), hedge gain, underlying loss, net, and
    the offset ratio. #315: every label carries a hover definition (the
    value spans keep their own, separate title= — the exact-precision
    figure, unchanged), so a returning reader can re-orient without
    leaving the page.
    """
    offset_text = (
        format_multiple(result.offset_ratio, places=2)
        if result.offset_ratio is not None
        else NO_WORD
    )
    return [
        html.Div(
            [
                html.Span(
                    "Hedge value (shocked)",
                    className="big-number-label",
                    title=_HEDGE_VALUE_SHOCKED_HELP,
                ),
                html.Span(
                    format_money(result.hedge_value_shocked, compact=True),
                    id="hedge-value-shocked",
                    title=format_money(result.hedge_value_shocked, places=2),
                    className="big-number",
                ),
            ],
            className="scenario-figure",
        ),
        html.Div(
            [
                html.Span(
                    "Hedge gain",
                    className="big-number-label",
                    title=_HEDGE_GAIN_HELP,
                ),
                html.Span(
                    format_money(result.hedge_gain, compact=True, signed=True),
                    title=format_money(result.hedge_gain, signed=True),
                    className="big-number",
                ),
            ],
            className="scenario-figure",
        ),
        html.Div(
            [
                html.Span(
                    "Underlying loss",
                    className="big-number-label",
                    title=_UNDERLYING_LOSS_HELP,
                ),
                html.Span(
                    format_money(
                        result.underlying_loss, compact=True, signed=True
                    ),
                    title=format_money(result.underlying_loss, signed=True),
                    className="big-number",
                ),
            ],
            className="scenario-figure",
        ),
        html.Div(
            [
                html.Span(
                    "Net",
                    className="big-number-label",
                    title=_NET_HELP,
                ),
                html.Span(
                    NOT_MEASURED
                    if result.net is None
                    else format_money(result.net, compact=True, signed=True),
                    title=(
                        _NO_UNDERLYING_NET
                        if result.net is None
                        else format_money(result.net, signed=True)
                    ),
                    className="big-number",
                ),
            ],
            className="scenario-figure",
        ),
        html.Div(
            [
                html.Span(
                    "Offset ratio",
                    className="big-number-label",
                    title=(
                        "Hedge dollars gained per dollar of underlying "
                        "loss offset — the handbook's Crash Payoff Ratio "
                        "(offset ratio is a blessed synonym). Distinct "
                        "from the Payoff-vs-Premium Multiple shown "
                        "elsewhere (payoff per dollar of premium paid, "
                        "not per dollar of loss). See the handbook's "
                        "Ratio Disambiguation page, part-6."
                    ),
                ),
                html.Span(offset_text, className="big-number"),
            ],
            className="scenario-figure",
        ),
    ]


def _gains_or_loses(value: float) -> str:
    """Say a signed dollar change in words: ``gains $5.0K``, ``loses $5.0K``.

    The sign is the verb, so a loss never reads as a negative gain or a
    double negative (``loss of -$5.0K``).
    """
    verb = "loses" if value < 0 else "gains"
    return f"{verb} {format_money(abs(value), compact=True)}"


def _headline_sentence(
    result: ScenarioResult,
    *,
    portfolio_beta: float,
) -> html.P:
    """Build the always-visible headline scenario sentence.

    The net-loss card scales the underlying by the IPS beta and this figure
    does not, so at any beta but 1 it says so (#547). It follows the dials:
    the answer above it stays at the IPS crash.
    """
    beta_note = (
        ""
        if math.isclose(portfolio_beta, 1.0)
        else (
            " The underlying moves one for one with the index here; the "
            "policy's net-loss reading scales it by your beta of "
            f"{format_band_edge(portfolio_beta)} to SPX."
        )
    )
    spot_move = format_pct(result.spot_pct, of=None, signed=True)
    vol_shock = format_vol_points(result.vol_points, places=2, signed=True)
    hedge = _gains_or_loses(result.hedge_gain)
    move = f"A {spot_move} SPX move with a vol shock of {vol_shock}"
    if result.net is None:
        return html.P(
            f"{move}: the hedge {hedge}. {_NO_UNDERLYING_NET}",
            className="plain-language plain-language--headline",
        )
    net = format_money(result.net, compact=True, signed=True)
    underlying = _gains_or_loses(result.underlying_loss)
    return html.P(
        f"{move} nets {net}: the hedge {hedge} against an underlying that "
        f"{underlying} on {format_count(result.quantity, 'share')}."
        f"{beta_note}",
        className="plain-language plain-language--headline",
    )


def _decision_row(
    record: RollStatusRecord,
    ips_triggers: IpsTriggers,
    *,
    unpriced_lots: int = 0,
    unplanned: str | None = None,
) -> html.Div:
    """Build one row of the roll status list: badge, reason, convexity band.

    The badge is the plan's action (#461): ``ROLL BY 2026-10-23`` for a leg
    in Rule 1's review buffer, from the same call ``/design``'s roll plan
    makes, so what is said here and there is one statement. A trigger's
    grade is not said: it is not an urgency (#583).

    An expired leg (#373) gets no band bar. It was excluded from the
    convexity figure before pricing (#362), so rendering the book's band
    against it would imply a reading this leg never contributed to — the
    per-row broadcast #306 is about, at its worst. It gets a short note
    saying so instead. The note deliberately does not restate #375's
    caveat on the cost panel: that one explains why a *number* is smaller,
    this one explains why a *leg* has no recommendation.
    """
    expired = record.verdict is RollVerdict.EXPIRED
    trailing: Component
    if expired:
        trailing = html.Span(
            "excluded from convexity",
            className="decision-note",
        )
    elif record.crash_convexity_pct is None:
        # Unmeasured, not a miss: an unpriced lot leaves the book's figure
        # unread, and with no protected book there is nothing to read.
        cause = (
            lots_not_priced(unpriced_lots)
            if unpriced_lots
            else "no underlying position"
        )
        trailing = html.Span(
            f"convexity {NOT_MEASURED} \u2014 {cause}",
            className="decision-note",
        )
    else:
        # The book's figure, the same on every row: said once above them
        # (#473, style rule 3).
        trailing = html.Div(
            band_bar(
                value=record.crash_convexity_pct,
                low=record.convexity_target_min_pct,
                high=record.convexity_target_max_pct,
                fmt=partial(format_pct, of=None),
                within=record.convexity_target_met,
                value_text=record.convexity.display(of=None),
            ),
            className="decision-band",
        )
    return html.Div(
        [
            leg_badge(record, ips_triggers),
            html.Span(
                f"{record.position.option.option_type.value} "
                f"{format_strike(record.position.option.strike_price)} — "
                f"{leg_reason(record, ips_triggers=ips_triggers)}"
                + ("" if unplanned is None else f" — {unplanned}"),
                className="decision-reason",
            ),
            trailing,
        ],
        className="decision-row",
    )


def _unpriced_decisions_note(portfolio: OptionPortfolio) -> list[Component]:
    """Say which lots have no roll action because nothing prices them."""
    if not portfolio.unpriced_legs:
        return []
    names = name_with_days(portfolio)
    return [
        html.P(
            f"No roll action for {names}: not priced. Check its roll date "
            "by hand; Market data below says why.",
            className="env-verdict env-verdict--warn",
        ),
    ]


def _decisions_section(
    records: list[RollStatusRecord],
    plan: MonetizationPlan,
    ips_triggers: IpsTriggers,
    unpriced_note: list[Component],
    *,
    unpriced_lots: int = 0,
) -> html.Div:
    """Build the DECISIONS section: each leg's roll plus monetization."""
    roll_rows = [
        _decision_row(
            record,
            ips_triggers,
            unpriced_lots=unpriced_lots,
            unplanned=unplanned_note(record, records),
        )
        for record in records
    ]

    if plan.unevaluated_reason is not None:
        monetization_children: list[Component] = [
            html.P(plan.unevaluated_reason),
        ]
    else:
        figures = {
            "sell": plan.recommended_cumulative_sell_pct,
            "harvest": plan.value_to_harvest,
        }
        said = (
            sentence(
                "positions.monetization_unread",
                context=Context.CARD,
                **figures,
            )
            if plan.current_gain_pct is None
            else sentence(
                "positions.monetization",
                context=Context.CARD,
                gain=plan.current_gain_pct,
                **figures,
            )
        )
        monetization_children = [html.P(said)]
    if plan.vol_spike_context is not None:
        monetization_children.append(
            html.P(plan.vol_spike_context, className="vol-spike-context"),
        )

    return html.Div(
        [
            html.P(
                [
                    sentence("positions.rolls_intro", context=Context.CARD),
                    " ",
                    sentence("positions.expired_note", context=Context.CARD),
                    " ",
                    sentence("positions.convexity_bars", context=Context.CARD),
                ],
                className="plain-language",
            ),
            html.Div(roll_rows, className="decision-list"),
            *unpriced_note,
            html.Div(
                monetization_children,
                id="monetization-panel",
                className="monetization-panel",
            ),
        ],
        className="decisions-section",
    )


def _position_row(
    record: RollStatusRecord,
    portfolio: OptionPortfolio,
) -> html.Tr:
    """Build one <tr> of the position-detail table.

    The plain per-leg ledger — "what do I actually hold" — not a second
    copy of the DECISIONS section's risk narrative (verdict/reasons
    already live there).
    """
    position = record.position
    current_value = hedge_value(portfolio, positions=[position])
    return html.Tr(
        [
            html.Td(format_strike(position.option.strike_price)),
            html.Td(position.option.option_type.value),
            html.Td(format_date(position.option.maturity_date)),
            html.Td(format_number(record.days_to_maturity)),
            html.Td(format_number(position.quantity)),
            html.Td(
                format_money(current_value, compact=True, signed=True),
                title=format_money(current_value, signed=True),
            ),
        ],
    )


def _unpriced_position_row(leg: LegRecord) -> html.Tr:
    """Build the row of a held lot nothing prices: terms, and no value."""
    return html.Tr(
        [
            html.Td(format_strike(leg.strike_price)),
            html.Td(leg.option_type.value),
            html.Td(format_date(leg.maturity_date)),
            html.Td("—"),
            html.Td(format_number(leg.quantity)),
            html.Td(NOT_MEASURED),
        ],
    )


def _position_detail_footer(
    records: list[RollStatusRecord],
    portfolio: OptionPortfolio,
) -> html.Tfoot:
    """Build the total row (#337): quantity gross, value from hedge_value().

    Deliberately a ``<tfoot>``, not another leg row in ``<tbody>`` — the
    issue's own acceptance criterion, so the total reads as a total and
    not a phantom extra leg. Quantity is long/short kept apart rather
    than netted (``gross_quantity``, the same #334 shape as
    ``analysis.position_aging.SignedTotals``) — a book that is long 65
    and short 10 should not read as "55," which is indistinguishable
    from an empty book. Current value comes from ``hedge_value(portfolio)``
    with no ``positions=`` filter — the same helper each row already
    calls per-leg, so the total reconciles leg-for-leg (both exclude an
    expired leg from pricing, per ``hedge_value``'s own contract) rather
    than being a second computation that could drift from the rows above
    it.
    """
    # A contract count needs no price, so unpriced lots are in it.
    long_contracts, short_contracts = gross_quantity(
        [
            *(record.position for record in records),
            *portfolio.unpriced_legs,
        ],
    )
    if long_contracts and short_contracts:
        quantity_text = (
            f"Long {format_number(long_contracts)} · "
            f"short {format_number(abs(short_contracts))}"
        )
    else:
        quantity_text = format_number(long_contracts + short_contracts)

    if portfolio.unpriced_legs:
        value_cell = html.Td(NOT_MEASURED)
    else:
        total_value = hedge_value(portfolio)
        value_cell = html.Td(
            format_money(total_value, compact=True, signed=True),
            title=format_money(total_value, signed=True),
        )
    return html.Tfoot(
        html.Tr(
            [
                html.Td("Total", colSpan=4),
                html.Td(quantity_text),
                value_cell,
            ],
            className="position-detail-total",
        ),
    )


def _position_detail_table(
    records: list[RollStatusRecord],
    portfolio: OptionPortfolio,
) -> html.Div:
    """Build the position-detail table: the plain per-leg ledger."""
    header = html.Tr(
        [
            html.Th("Strike"),
            html.Th("Type"),
            html.Th("Expiry"),
            html.Th("Days to expiry"),
            html.Th("Contracts"),
            html.Th("Model value"),
        ],
    )
    rows = [_position_row(record, portfolio) for record in records]
    rows += [_unpriced_position_row(leg) for leg in portfolio.unpriced_legs]
    return html.Div(
        [
            html.Table(
                [
                    html.Thead(header),
                    html.Tbody(rows),
                    _position_detail_footer(records, portfolio),
                ],
                className="position-detail-table",
            ),
            html.P(MODEL_VALUE_NOTE, className="plain-language"),
        ],
    )


def _page_footer() -> html.Div:
    """Build the page's own last element: a muted build-version stamp.

    #359: this used to be a ``.plain-language`` sentence sandwiched
    inside ``scenario_explorer``, between the cost panel and the crash
    headline — styled identically to every other financial sentence on
    the page, so it read as one more dense sentence and got skimmed
    past. A field test confirmed the text was genuinely rendering (it
    was visible in a copy-paste of the page) but a human looking at the
    live page still missed it. Placed here — the true last child of the
    page, after ``_position_detail_table``, with its own class rather
    than reusing ``.plain-language`` — it stays in the same place
    whether ``Position detail`` is expanded or collapsed, and its
    styling marks it as metadata rather than portfolio commentary.
    """
    return html.Div(
        html.P(f"Running v{__version__}"),
        className="page-footer",
    )


def _build_shape_notice_panel(portfolio: OptionPortfolio) -> Component:
    """Build the book-shape footnote; degrades independently (#363)."""

    def _build() -> Component:
        return html.Div(
            shape_notice_text(portfolio),
            id="shape-notice",
            className="shape-notice",
        )

    return safe_render(_build)


def _efficiency(readings: PageReadings) -> HedgeEfficiency | None:
    """Read the efficiency at the IPS anchor, or ``None`` if it cannot be.

    Read apart from the other four cards: a raise in the scenario costs the
    efficiency card and leaves the rest standing.
    """
    value, _notice = safe_value(
        lambda: readings.scenario().efficiency,
        None,
        failed="The hedge efficiency could not be read.",
    )
    return value


def _cards(
    readings: PageReadings,
    queue: Callable[[], QueueOutcome],
) -> Component:
    """Build the five Tier-1 cards; degrades independently (#363)."""

    def _build() -> Component:
        sections = readings.sections()
        cards = reading_cards(
            tier_one(sections, _efficiency(readings)),
            accepted=accepted_marks(queue),
        )
        # #375: a convexity figure that left an expired lot out says so.
        caveat = expired_legs_caveat(sections[1].excluded_expired_legs)
        if caveat is None:
            return cards
        return html.Div([cards, html.P(caveat, className="plain-language")])

    return safe_render(_build)


def _market_read(readings: PageReadings) -> Component:
    """Build the Tier-2 line from the one assessed environment."""

    def _build() -> Component:
        return market_line(
            tier_two(
                readings.environment(),
                readings.ips_config.market_environment,
                readings.decision(),
            ),
        )

    return safe_render(_build)


def _standing_answer(readings: PageReadings, mark: str | None) -> str:
    """Answer "where does the program stand?" from the five cards."""
    cards = tier_one(readings.sections(), _efficiency(readings))
    return _with_price_age(standing_answer(cards), mark, how="read")


def _build_scenario_explorer_panel(
    app: ProgramDashApp,
    readings: PageReadings,
) -> Component:
    """Build the crash scenario: dials, curve, numbers and the dials' reading.

    Degrades independently of every other /monitor panel (#363): if a
    raise (e.g. #362's crash-skew wing solve) reaches here, this whole
    panel (dials included) is replaced by a degraded notice, but the cards,
    the roll rows and the position table still render, and
    ``register_callbacks``' dial callbacks simply have no matching component
    to fire against (``suppress_callback_exceptions=True``, ``factory.py``).
    """
    ips_config = readings.ips_config
    portfolio = readings.state.portfolio

    def _build() -> Component:
        if portfolio.unpriced_legs:
            # The scenario is a figure for the whole book.
            return html.Div(
                [book_figures_not_measured(portfolio)],
                className="scenario-explorer",
            )
        convexity = ips_config.convexity
        result = readings.scenario()
        spot_pct, vol_points, quantity = (
            result.spot_pct,
            result.vol_points,
            result.quantity,
        )
        curve = build_scenario_curve(
            portfolio,
            ips_config,
            vol_points=vol_points,
            quantity=quantity,
        )
        figure = plot_scenario_curve(
            curve,
            marker_pct=result.spot_pct,
            marker_hedge_value=result.hedge_value_shocked,
            ips_crash_pct=convexity.crash_scenario_pct,
        )
        return html.Div(
            [
                html.P(basis_chip("basis: crash-skew (IPS anchor)")),
                _spot_line(
                    app.program_state.resolution,
                    ips_config.program.instrument,
                ),
                html.Div(
                    [
                        html.Div(
                            [
                                html.Label(
                                    "Spot shock",
                                    title=(
                                        "How far SPX falls in this scenario"
                                    ),
                                ),
                                dcc.Slider(
                                    id="spot-slider",
                                    min=_SPOT_SLIDER_MIN,
                                    max=_SPOT_SLIDER_MAX,
                                    step=1.0,
                                    value=spot_pct,
                                    marks=None,
                                    tooltip={
                                        "placement": "bottom",
                                        "always_visible": True,
                                    },
                                ),
                            ],
                            className="dial",
                        ),
                        html.Div(
                            [
                                html.Label(
                                    "Vol shock (points)",
                                    title=(
                                        "Implied volatility increase "
                                        "applied in this scenario, in "
                                        "vol points"
                                    ),
                                ),
                                dcc.Slider(
                                    id="vol-slider",
                                    min=_VOL_SLIDER_MIN,
                                    max=_VOL_SLIDER_MAX,
                                    step=0.01,
                                    value=vol_points,
                                    marks=None,
                                    tooltip={
                                        "placement": "bottom",
                                        "always_visible": True,
                                    },
                                ),
                            ],
                            className="dial",
                        ),
                        html.Div(
                            [
                                html.Label("Underlying quantity"),
                                dcc.Input(
                                    id="qty-input",
                                    type="number",
                                    value=quantity,
                                ),
                            ],
                            className="dial",
                        ),
                        html.Button(
                            "Reset",
                            id="reset-button",
                            n_clicks=0,
                        ),
                    ],
                    className="dial-row",
                ),
                dcc.Graph(id="payoff-curve", figure=figure),
                html.Div(
                    _scenario_numbers(result),
                    id="scenario-numbers",
                    className="scenario-numbers",
                ),
                html.Div(
                    _headline_sentence(
                        result,
                        portfolio_beta=ips_config.sizing.portfolio_beta,
                    ),
                    id="scenario-reading",
                ),
                html.P(
                    sentence("crash.dials_footnote", context=Context.CARD),
                    className="plain-language",
                ),
                dcc.Location(id=_RELOAD, refresh=True),
            ],
            className="scenario-explorer",
        )

    return safe_render(_build)


def _build_roll_status_panel(readings: PageReadings) -> Component:
    """Build each lot's roll action and monetization; degrades alone (#363)."""

    def _build() -> Component:
        portfolio = readings.state.portfolio
        return _decisions_section(
            readings.roll_records(),
            readings.monetization(),
            readings.ips_config.triggers,
            _unpriced_decisions_note(portfolio),
            unpriced_lots=len(portfolio.unpriced_legs),
        )

    return safe_render(_build)


def _build_position_detail_panel(readings: PageReadings) -> Component:
    """Build the position-detail table; degrades independently (#363)."""

    def _build() -> Component:
        return _position_detail_table(
            readings.roll_records(),
            readings.state.portfolio,
        )

    return safe_render(_build)


def _build_cost_block(
    readings: PageReadings,
    mark: str | None,
) -> Component:
    """Build the cost block: annual carry and the cost since inception.

    Old prices are said once under the figures, as the digest says them over
    its own (an annual carry read on old prices is not a current one).
    """

    def _build() -> Component:
        wanted = ("annual-carry", "realized-cost")
        numbers = [n for n in _numbers(readings) if n.key in wanted]
        line = valuation_day_line(
            readings.state.resolution.priced_session,
            readings.as_of,
        )
        if mark is not None:
            old = f"These figures are read {mark}."
            line = old if line is None else f"{line} {old}"
        return cost_block(numbers, valuation_line=line)

    return safe_render(_build)


def _market_data_section(
    app: ProgramDashApp,
    readings: PageReadings,
) -> Component:
    """Build zone 5, "Data and health": the prices and the word key.

    Reads the one assessed environment and rebuilds the ledger (#363): its
    raise costs this zone and nothing else. It needs no priced book, so the
    unpriced page shows it too. The heading and its anchor stand outside
    both guards (N8a).
    """
    ips_config = readings.ips_config

    @cache
    def _read() -> tuple[ProvenanceLedger, datetime]:
        state = app.program_state
        environment = readings.environment()
        now = readings.now
        return (
            build_provenance_ledger(
                environment,
                state.record,
                ips_config.review,
                resolution=state.resolution,
                as_of=readings.as_of,
                now=now,
            ),
            now,
        )

    def _body() -> Component:
        ledger, now = _read()
        state = app.program_state
        return html.Div(
            [
                build_market_data(
                    state.record,
                    state.resolution,
                    ledger,
                    ips_config,
                    now=now,
                    heading=False,
                ),
                word_key_block(),
            ],
        )

    return section_wrapper(
        _SECTION_DATA,
        collapsed_section(
            _SECTION_DATA.title,
            PRICED_ON_QUESTION,
            _answer(lambda: heading_answer(_read()[0])),
            safe_render(_body),
            class_name="market-data-details",
        ),
    )


def _answer(read: Callable[[], str]) -> str:
    """Return a panel's answer, or that it could not be checked.

    The question line is built with the page, outside the panel's own guard,
    so it has its own: a raise costs the answer and nothing else (#489).
    """
    value, _notice = safe_value(
        read,
        "Could not be read: see the server log.",
        failed="A panel's answer could not be read.",
    )
    return value


def _on_breach_legs(readings: PageReadings) -> int:
    """Count the legs waiting on the breach, as the Roll plan counts them."""
    decided = (
        leg_action(record, ips_triggers=readings.ips_config.triggers)
        for record in readings.roll_records()
    )
    return sum(
        action is not None and action.action is RollAction.ON_BREACH
        for action in decided
    )


def _convexity_unchecked(readings: PageReadings) -> str | None:
    """Say why the rolling answer could not read convexity, if it could not."""
    return convexity_unchecked(
        (r.convexity for r in readings.roll_records()),
        unpriced=len(readings.state.portfolio.unpriced_legs),
    )


def _numbers(readings: PageReadings) -> tuple[HeadlineNumber, ...]:
    """Return the five headline numbers, each read once for the load."""
    return readings.once("numbers", lambda: build_headline_numbers(readings))


def _crash_answer(readings: PageReadings, *, stale_mark: str | None) -> str:
    """Answer the crash question from the scenario the numbers are read from."""
    unpriced = len(readings.state.portfolio.unpriced_legs)
    if unpriced:
        return f"{NOT_MEASURED.capitalize()}: {lots_not_priced(unpriced)}."
    result = readings.scenario()
    figures = {
        "change": _gains_or_loses(result.hedge_gain),
        "shock": result.spot_pct,
    }
    if result.offset_ratio is None:
        said = sentence(
            "crash.answer_no_underlying",
            context=Context.CARD,
            **figures,
        )
    else:
        said = sentence(
            "crash.answer",
            context=Context.CARD,
            # Full cover is 1.0: 0.96 is never shown as 1.0.
            offset=Edged(result.offset_ratio, 1.0),
            **figures,
        )
    return _with_price_age(said, stale_mark, how="read")


def _stale_mark(readings: PageReadings) -> str | None:
    """Return what old prices put beside an answer read on them."""
    return verdict_stale_mark(
        readings.state.resolution,
        now=readings.now,
    )


def _with_price_age(answer: str, mark: str | None, *, how: str) -> str:
    """Add how old the prices are to an answer, when they are old (#554)."""
    if mark is None:
        return answer
    return f"{answer.removesuffix('.')} ({how} {mark})."


def _held_structures(state: ProgramState) -> int:
    """Count the structures the held lots form: a tag, else the lot itself."""
    return len(
        {
            roll_key(leg.structure_id, leg.position_id)
            for leg in state.record.legs
        },
    )


def _next_roll_phrase(readings: PageReadings) -> str:
    """Say the next roll as the zone's answer does: from the cost figures."""
    figure = next(n for n in _numbers(readings) if n.key == "next-roll")
    if figure.value in {"now", "none due", NOT_MEASURED}:
        # "none due" never hides a leg whose trigger fired with no plan.
        unplanned = figure.note is not None and figure.note.startswith("but ")
        if unplanned:
            return f"{figure.value}, {figure.note}"
        return figure.value
    return f"in {figure.value}"


def _positions_answer(readings: PageReadings, mark: str | None) -> str:
    """Answer "what is held, and what rolls next?" with counts and the date."""
    state = readings.state
    unpriced = len(state.portfolio.unpriced_legs)
    said = sentence(
        "positions.answer",
        context=Context.CARD,
        lots=len(state.record.legs),
        structures=_held_structures(state),
        roll=_next_roll_phrase(readings),
    )
    tail = f" {lots_not_priced(unpriced).capitalize()}." if unpriced else ""
    return _with_price_age(f"{said}{tail}", mark, how="valued")


def _positions_section(
    readings: PageReadings,
    queue: Callable[[], QueueOutcome],
    mark: str | None,
) -> Component:
    """Build zone 4, "Positions and rolls": rolls, lots held and the cost."""
    return section_wrapper(
        _SECTION_POSITIONS,
        collapsed_section(
            _SECTION_POSITIONS.title,
            "What is held, and what rolls next?",
            _answer(lambda: _positions_answer(readings, mark)),
            html.Div(
                [
                    html.H3("Roll status"),
                    question_line(
                        "Do any legs need rolling?",
                        _answer(
                            lambda: _with_price_age(
                                roll_answer(
                                    queue(),
                                    unpriced_lots=len(
                                        readings.state.portfolio.unpriced_legs,
                                    ),
                                    on_breach_legs=_on_breach_legs(readings),
                                    unchecked=_convexity_unchecked(readings),
                                ),
                                mark,
                                how="read",
                            ),
                        ),
                    ),
                    _build_roll_status_panel(readings),
                    html.H3("Position detail"),
                    _build_position_detail_panel(readings),
                    html.H3("Cost"),
                    _build_cost_block(readings, mark),
                ],
                className="position-detail",
            ),
            class_name="positions",
        ),
    )


def render(app: ProgramDashApp) -> html.Div:
    """Build the /monitor page in five zones: queue, standing, then three more.

    1. **Does anything need doing?** The queue, one line per item.
    2. **Where does the program stand?** Five cards and the market line.
    3. **Crash scenario**, 4. **Positions and rolls** and 5. **Data and
       health** start closed, each with its answer showing.

    Every policy-dependent panel needs ``app.ips_config`` — when it's
    ``None`` there is no crash anchor to render around, so the whole
    page becomes a single "no IPS policy loaded" state rather than
    fabricating one.

    One :class:`~deltadewa.reporting.page_readings.PageReadings` serves the
    whole load (#549): the queue, the cards and every panel read the same
    assessment and the same grades, each taken inside the first guard that
    asks for it. A raise in one part costs the panels that need it
    (:func:`~deltadewa.app.panel_guard.safe_render`, #363), never the page.
    """
    if app.ips_config is None:
        return _no_ips_layout(app.program_state)

    ips_config = app.ips_config
    readings = page_readings(app, ips_config)
    if not app.program_state.priced:
        return build_unpriced_layout(
            app.program_state,
            title="Monitor",
            page_class="page-monitor",
            queue=queue_block(
                app,
                ips_config,
                outcome=lambda: build_queue(
                    app,
                    ips_config,
                    readings=readings,
                ),
            ),
            body=[_market_data_section(app, readings), _page_footer()],
        )
    portfolio = app.program_state.portfolio

    # Read once for the page, inside whichever guard asks first.
    @cache
    def queue() -> QueueOutcome:
        return build_queue(app, ips_config, readings=readings)

    mark = _stale_mark(readings)

    # #357: each anchor wraps the panel's already-built (safe_render'd)
    # output rather than living inside that closure: see section_nav's
    # module docstring's /monitor case. A raise inside one of these still
    # degrades only that panel; the anchor (and the TOC link to it)
    # survives regardless.
    return html.Div(
        [
            html.H1("Monitor", id=TOP_ANCHOR_ID),
            build_section_nav(
                [SectionGroup(label=None, anchor_id=None, sections=_SECTIONS)],
            ),
            queue_block(app, ips_config, outcome=queue),
            section_wrapper(
                _SECTION_STANDING,
                html.Div(
                    [
                        html.H2(_SECTION_STANDING.title),
                        question_line(
                            "Where does the program stand?",
                            _answer(lambda: _standing_answer(readings, mark)),
                        ),
                        _cards(readings, queue),
                        _market_read(readings),
                        _build_shape_notice_panel(portfolio),
                    ],
                    className="standing",
                ),
            ),
            section_wrapper(
                _SECTION_CRASH_SCENARIO,
                collapsed_section(
                    _SECTION_CRASH_SCENARIO.title,
                    "What does the hedge do in the IPS crash?",
                    _answer(
                        lambda: _crash_answer(readings, stale_mark=mark),
                    ),
                    _build_scenario_explorer_panel(app, readings),
                ),
            ),
            _positions_section(readings, queue, mark),
            _market_data_section(app, readings),
            _page_footer(),
        ],
        className="page page-monitor",
    )


#: Loads the page again from a dial, when the open one no longer applies.
_RELOAD: Final = "monitor-reload"
_PAGE_PATH: Final = "/monitor"


def register_callbacks(app: ProgramDashApp) -> None:
    """Wire the scenario explorer's three dials to the curve/numbers/cost panel.

    No ``ProgramState`` mutator is ever called here — every dial value
    is scenario-local. The quantity dial in particular never gets
    written back to ``portfolio.underlying_quantity``.
    """
    ips_config = app.ips_config
    if ips_config is None:
        return

    @app.callback(
        Output("payoff-curve", "figure"),
        Input("vol-slider", "value"),
        Input("qty-input", "value"),
        prevent_initial_call=True,
    )
    def _update_curve(vol_points: float, quantity: float) -> Patch:
        if app.program_state.portfolio.unpriced_legs:
            raise PreventUpdate  # _update_scenario reloads the page
        curve = build_scenario_curve(
            app.program_state.portfolio,
            ips_config,
            vol_points=vol_points,
            quantity=quantity,
        )

        patched = Patch()
        patched["data"][0]["y"] = [point.net for point in curve]
        patched["data"][1]["y"] = [point.hedge_value for point in curve]
        patched["data"][2]["y"] = [point.underlying_loss for point in curve]
        patched["data"][3]["y"] = [point.offset_ratio for point in curve]
        return patched

    @app.callback(
        Output("payoff-curve", "figure", allow_duplicate=True),
        Output("scenario-numbers", "children"),
        Output("scenario-reading", "children"),
        Output(_RELOAD, "href"),
        Input("spot-slider", "value"),
        Input("vol-slider", "value"),
        Input("qty-input", "value"),
        prevent_initial_call=True,
    )
    def _update_scenario(
        spot_pct: float,
        vol_points: float,
        quantity: float,
    ) -> tuple[Any, Any, Any, Any]:
        portfolio = app.program_state.portfolio
        if portfolio.unpriced_legs:
            # The page was opened before a lot stopped pricing. Its dials
            # must not draw a partial figure, and its cards and queue were
            # drawn for the whole book: load it again.
            return no_update, no_update, no_update, _PAGE_PATH
        result = build_scenario(
            portfolio,
            ips_config,
            spot_pct=spot_pct,
            vol_points=vol_points,
            quantity=quantity,
        )
        patched = Patch()
        patched["data"][4]["x"] = [result.spot_pct]
        patched["data"][4]["y"] = [result.hedge_value_shocked]
        return (
            patched,
            _scenario_numbers(result),
            _headline_sentence(
                result,
                portfolio_beta=ips_config.sizing.portfolio_beta,
            ),
            no_update,
        )

    @app.callback(
        Output("spot-slider", "value"),
        Output("vol-slider", "value"),
        Output("qty-input", "value"),
        Input("reset-button", "n_clicks"),
        prevent_initial_call=True,
    )
    def _reset_dials(_n_clicks: int) -> tuple[float, float, float]:
        dials = ips_anchor_dials(app.program_state.portfolio, ips_config)
        return dials.spot_pct, dials.vol_points, dials.quantity
