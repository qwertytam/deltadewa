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
from deltadewa.analysis.base import PortfolioAnalyzer
from deltadewa.analysis.carry import CARRY_BASIS, NO_NOTIONAL, display_carry
from deltadewa.analysis.compliance import ComplianceStanding
from deltadewa.analysis.convexity_band import (
    NOT_MEASURED,
    ConvexityGrade,
)
from deltadewa.analysis.crash_payoff import book_convexity_grading
from deltadewa.analysis.crash_repricing import (
    gross_quantity,
    hedge_value,
)
from deltadewa.analysis.hedge_efficiency import EfficiencyVerdict
from deltadewa.analysis.market_environment import assess_market_environment
from deltadewa.analysis.monetization import build_monetization_plan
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
    evaluate_roll_status,
)
from deltadewa.analysis.vocabulary import (
    NO_WORD,
    say,
)
from deltadewa.app.bands import band_bar
from deltadewa.app.basis_chip import basis_chip
from deltadewa.app.compliance import (
    compliance_strip,
    verdict_stale_mark,
)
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
    queue_block,
    roll_answer,
)
from deltadewa.app.section_nav import (
    TOP_ANCHOR_ID,
    SectionGroup,
    SectionSpec,
    build_section_nav,
    section_wrapper,
)
from deltadewa.app.shape_notice import shape_notice_text
from deltadewa.app.standing_block import five_numbers
from deltadewa.app.unpriced import (
    book_figures_not_measured,
    build_unpriced_layout,
    name_with_days,
)
from deltadewa.clock import program_now, program_trading_date
from deltadewa.formatters.values import (
    PER_YEAR,
    format_band_edge,
    format_carry_cost,
    format_count,
    format_date,
    format_index,
    format_money,
    format_multiple,
    format_multiple_band,
    format_number,
    format_pct,
    format_strike,
    format_vol_points,
)
from deltadewa.reporting.compliance_sections import (
    compliance_sections_at_ips_anchor,
)
from deltadewa.reporting.headline_numbers import (
    build_headline_numbers,
    valuation_day_line,
)
from deltadewa.reporting.program_report import build_ips_compliance
from deltadewa.visualization.crash_charts_plotly import plot_scenario_curve

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from deltadewa.analysis.convexity_band import ConvexityGrading
    from deltadewa.analysis.monetization import MonetizationPlan
    from deltadewa.analysis.monitor_scenario import ScenarioResult
    from deltadewa.analysis.pricing_resolution import ResolvedInputs
    from deltadewa.analysis.provenance import ProvenanceLedger
    from deltadewa.analysis.queue_items import QueueOutcome
    from deltadewa.analysis.roll_status import RollStatusRecord
    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.ips_config import IpsConfig, IpsTriggers
    from deltadewa.portfolio.book_record import LegRecord
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.reporting.headline_numbers import HeadlineNumber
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
    "where it stands today. Away from the IPS crash scenario, a hedge "
    "losing value here is normal decay and rally erosion for a tail "
    "hedge, not a signal on its own — the roll plan below, not this "
    "number, decides whether to act."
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

# #357: this page's TOC entries and each panel's anchor id, in render
# order. /monitor has no zone tier (unlike /design's BOOK/PLANNING/
# EXPLORATION), so build_section_nav gets one flat SectionGroup below —
# same component, no group label. The shape notice is deliberately
# excluded: it renders empty on a conforming book, so a TOC entry to it
# would point at nothing most of the time.
_SECTION_COMPLIANCE: Final = SectionSpec(
    anchor_id="section-compliance",
    title="Where the program stands",
)
_SECTION_CRASH_SCENARIO: Final = SectionSpec(
    anchor_id="section-crash-scenario",
    title="Crash scenario",
)
_SECTION_DECISIONS: Final = SectionSpec(
    anchor_id="section-roll-status",
    title="Roll status",
)
_SECTION_POSITION_DETAIL: Final = SectionSpec(
    anchor_id="section-position-detail",
    title="Position detail",
)
_SECTION_MARKET_DATA: Final = SectionSpec(
    anchor_id="section-market-data",
    title="Market data",
)
_SECTIONS: Final = (
    QUEUE_SECTION,
    _SECTION_COMPLIANCE,
    _SECTION_CRASH_SCENARIO,
    _SECTION_DECISIONS,
    _SECTION_POSITION_DETAIL,
    _SECTION_MARKET_DATA,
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


def _efficiency_sentence(
    result: ScenarioResult,
    *,
    convexity: ConvexityGrading | None,
    vega_sufficiency_pct: float | None,
    vega_sufficiency_min_pct: float,
) -> html.P:
    """Build the hedge-efficiency sentence: payoff bought per dollar of carry.

    The bridge between "what does this cost" and "what do we get" — Part X
    #5/#15, the handbook's single "is this hedge worth the money" figure
    (`HER Metric
    <https://qwertytam.github.io/deltadewa-handbook/part-6/hedge-efficiency-ratio/#her-metric>`_
    / `Mathematical Definition of the Ratio
    <https://qwertytam.github.io/deltadewa-handbook/part-6/hedge-efficiency-ratio/#mathematical-definition-of-the-ratio>`_).

    Deliberately one plain-language sentence with no ``big-number`` and no
    ``band_bar``: this page already carries five big numbers and two band
    bars, and M2.4's through-line is that ``/monitor`` reads legibly cold.
    A sixth headline would work against that.

    The wording names *this scenario* because
    :attr:`ScenarioResult.efficiency` is scenario-local — at the IPS default
    dials it is the handbook's ratio, but the spot dial moves it.

    **Wording rule (#304):** the verdict word alone used to read as if the
    ratio sat *inside* the band ("attractive against the IPS 3-6x band" for
    a reading several times its ceiling). The sentence now says
    which side of the band the reading is on: below it (``POOR``), inside
    it (``ACCEPTABLE``), or how far above the ceiling (``ATTRACTIVE``).

    **The "cheap but too small" combination (#304):** an ``ATTRACTIVE``
    reading paired with convexity below its target band, or vega
    sufficiency below its floor, is not a good deal — it is a small book
    whose tiny carry makes the ratio look extreme. ``convexity`` (the
    referee's grading, so "below its band" is the same word the strip and
    the digest use, #434) and ``vega_sufficiency_pct``/
    ``vega_sufficiency_min_pct`` are book-level facts (not scenario-local
    like ``result``), passed in by the caller so this function never reads
    ``ips_config``/``portfolio`` itself.

    Args:
        result: This scenario's numbers.
        convexity: The referee's grading of the book's convexity at the IPS
            crash anchor, or ``None`` when no IPS convexity policy is
            loaded. Only a ``BELOW`` grade is "too small"; an unmeasured
            book is not.
        vega_sufficiency_pct: Book vega sufficiency, portfolio % impact
            per +10 vol points.
        vega_sufficiency_min_pct: IPS vega sufficiency band floor.

    """
    efficiency = result.efficiency
    if result.unpriced_lots:
        return html.P(
            "Hedge efficiency (the payoff bought per dollar of carry) is "
            f"{NOT_MEASURED}: {lots_not_priced(result.unpriced_lots)}, so "
            "both the payoff and the carry leave it out.",
            className="plain-language",
        )
    # ``verdict`` is None exactly when ``ratio`` is (see HedgeEfficiency), but
    # that invariant lives in a docstring, so both are checked here rather
    # than asserted — a renderer should not be the thing that trusts it.
    if efficiency.ratio is None or efficiency.verdict is None:
        return html.P(
            "Hedge efficiency — the payoff bought per dollar of carry — "
            "can't be stated while the book has no carry: the ratio has no "
            "denominator.",
            className="plain-language",
        )

    if efficiency.ratio <= 0:
        # A hedge that loses value in the crash. "Buys $-0.50 of payoff" is
        # not a sentence, and rounding it away would hide the finding.
        return html.P(
            "The hedge *loses* "
            f"{format_money(abs(efficiency.crash_payoff), compact=True)} at "
            f"this {format_pct(result.spot_pct, of=None, signed=True)} SPX "
            "scenario, so annual carry buys no payoff here at all — "
            "efficiency is negative, not merely poor.",
            className="plain-language",
        )

    verdict_word = say(efficiency.verdict).lower()
    edges = format_multiple_band(
        efficiency.band_min_ratio,
        efficiency.band_max_ratio,
        sep="-",
    )
    band = f"{edges} band"
    if efficiency.verdict is EfficiencyVerdict.POOR:
        position_clause = f"{verdict_word}, below the IPS {band}"
    elif efficiency.verdict is EfficiencyVerdict.ACCEPTABLE:
        position_clause = f"{verdict_word}, within the IPS {band}"
    else:  # ATTRACTIVE
        above_by = efficiency.ratio / efficiency.band_max_ratio
        position_clause = (
            f"{verdict_word}, above the IPS {band}, at "
            f"{format_multiple(above_by, places=2)} its ceiling"
        )

    multiple = format_multiple(efficiency.ratio, places=2)
    sentence = (
        f"Hedge efficiency is {multiple}: the crash payoff in this "
        f"{format_pct(result.spot_pct, of=None, signed=True)} SPX scenario, "
        f"as a multiple of a year's carry — {position_clause}."
    )

    convexity_short = (
        convexity is not None and convexity.grade is ConvexityGrade.BELOW
    )
    vega_short = (
        vega_sufficiency_pct is not None
        and vega_sufficiency_pct < vega_sufficiency_min_pct
    )
    if efficiency.verdict is EfficiencyVerdict.ATTRACTIVE and (
        convexity_short or vega_short
    ):
        short_reasons = [
            reason
            for reason, is_short in (
                ("crash convexity is below its target band", convexity_short),
                ("vega sufficiency is below its floor", vega_short),
            )
            if is_short
        ]
        sentence += (
            " The price is low because the book is small, not because it is "
            f"efficient: {' and '.join(short_reasons)}. Low, but too "
            "small."
        )

    return html.P(sentence, className="plain-language")


def _cost_panel(
    result: ScenarioResult,
    ips_config: IpsConfig,
    *,
    convexity: ConvexityGrading | None,
    vega_sufficiency_pct: float | None,
) -> list[Component]:
    """Build the cost-panel children: carry % of notional vs. IPS budget.

    ``convexity``/``vega_sufficiency_pct`` are book-level facts
    (unaffected by the scenario dials) threaded through to
    :func:`_efficiency_sentence` for the "cheap but too small" combination
    check (#304) — see that function's docstring.
    """
    budget_pct = ips_config.budget.annual_carry_pct
    if result.carry.within_budget is None:
        verdict = (
            f"{NOT_MEASURED}: {lots_not_priced(result.unpriced_lots)}"
            if result.unpriced_lots
            else NO_NOTIONAL
        )
        verdict_class = "unmeasured"
    elif result.carry.earns:
        verdict = f"{_would(ComplianceStanding.PASS)}: it spends nothing"
        verdict_class = "within"
    elif result.carry.within_budget:
        verdict, verdict_class = _would(ComplianceStanding.PASS), "within"
    else:
        verdict, verdict_class = _would(ComplianceStanding.FAIL), "over"
    return [
        html.Div(
            [
                html.Span(
                    "Annual carry (theta)"
                    + (", priced lots only" if result.unpriced_lots else ""),
                    className="big-number-label",
                    title=(
                        "Theta: the option book's daily time-decay cost, "
                        "annualized"
                    ),
                ),
                html.Span(
                    format_carry_cost(
                        result.carry.theta_annual,
                        compact=True,
                    ),
                    id="carry-theta-annual",
                    title=format_carry_cost(result.carry.theta_annual),
                    className="big-number",
                ),
            ],
        ),
        html.Div(
            [
                html.Span("Carry", className="big-number-label"),
                html.Span(
                    _carry_figure(result, budget_pct),
                    className="big-number",
                ),
                html.Span(
                    f" of {CARRY_BASIS} vs a budget of "
                    f"{format_pct(budget_pct, of=CARRY_BASIS, places=2)} "
                    f"({verdict})",
                    className=f"cost-verdict cost-verdict--{verdict_class}",
                ),
                *(
                    # A reading that was not taken has no place on a bar.
                    []
                    if result.carry.within_budget is None
                    else [
                        band_bar(
                            value=result.carry.carry_pct_of_notional,
                            low=0.0,
                            high=budget_pct,
                            # The strip's own two decimals, and its text
                            # (#545).
                            fmt=partial(format_pct, of=None, places=2),
                            value_text=display_carry(
                                result.carry.carry_pct_of_notional,
                                budget_pct,
                                of=None,
                            ),
                        ),
                    ]
                ),
            ],
        ),
        html.P(
            "This "
            f"{_theta_a_year(result)} "
            f"{'net theta gain' if result.carry.earns else 'carry cost'}"
            " doesn't change with the quantity dial — "
            "only the percentage of book (and the budget verdict) does, "
            "since a smaller book turns the same dollars into a "
            "bigger share.",
            className="plain-language",
        ),
        _efficiency_sentence(
            result,
            convexity=convexity,
            vega_sufficiency_pct=vega_sufficiency_pct,
            vega_sufficiency_min_pct=ips_config.vega.sufficiency_min_pct,
        ),
    ]


def _carry_figure(result: ScenarioResult, budget_pct: float) -> str:
    """Say the carry share: what is spent, what is earned, or not measured."""
    carry = result.carry
    if carry.within_budget is None:
        return NOT_MEASURED
    if carry.earns:
        earned = format_pct(carry.earned_pct_of_notional, of=None, places=2)
        return f"earns {earned}"
    return display_carry(
        carry.carry_pct_of_notional,
        budget_pct,
        of=None,
    )


def _theta_a_year(result: ScenarioResult) -> str:
    """Say the net theta, unsigned, as a dollar figure a year."""
    return format_money(
        abs(result.carry.theta_annual),
        per=PER_YEAR,
        compact=True,
    )


def _would(standing: ComplianceStanding) -> str:
    """Say a what-if's standing as a conditional: ``would pass``.

    The scenario's carry is the dials' what-if, not the book's own reading,
    so it never wears the compliance row's word (``PASS`` or ``FAIL`` is the
    book's grade, on the strip above).
    """
    return f"would {say(standing).lower()}"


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

    The compliance strip's net-loss row scales the underlying by the IPS
    beta and this figure does not, so at any beta but 1 it says so (#547).
    """
    beta_note = (
        ""
        if math.isclose(portfolio_beta, 1.0)
        else (
            " The underlying moves one for one with the index here; the "
            "policy's net-loss row scales it by your beta of "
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
        # The book's figure, the same on every row: say so (#473).
        trailing = html.Div(
            [
                html.Span(
                    "Book-level crash convexity, % of book at the IPS crash",
                    className="decision-note",
                ),
                band_bar(
                    value=record.crash_convexity_pct,
                    low=record.convexity_target_min_pct,
                    high=record.convexity_target_max_pct,
                    fmt=partial(format_pct, of=None),
                    within=record.convexity_target_met,
                    value_text=record.convexity.display(of=None),
                ),
            ],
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
        gain_text = (
            format_pct(plan.current_gain_pct, of="premium paid")
            if plan.current_gain_pct is not None
            else NO_WORD
        )
        sell_text = format_pct(
            plan.recommended_cumulative_sell_pct,
            of="the long puts",
        )
        monetization_children = [
            html.P(
                f"Current hedge gain (long puts only): {gain_text} — "
                "recommended cumulative "
                "sell: "
                f"{sell_text} "
                f"({format_money(plan.value_to_harvest, compact=True)} to "
                "harvest — the dollar amount recommended to sell at this "
                "gain level).",
            ),
        ]
    if plan.vol_spike_context is not None:
        monetization_children.append(
            html.P(plan.vol_spike_context, className="vol-spike-context"),
        )

    return html.Div(
        [
            html.P(
                "Each position with the roll plan's action for it (ROLL NOW, "
                "ROLL BY the date the roll window opens, or the last session "
                "before it when the market is closed that day, DELAY, "
                f"CHECKED, or {say(RollAction.ON_BREACH)} where only the "
                "book's convexity shortfall asks) or EXPIRED where it is to "
                "be settled, and any monetization already recommended by the "
                "IPS schedule at the current mark. The action queue says how "
                "soon. An expired leg is excluded from the book's convexity.",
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
    """Build the book-shape notice; degrades independently (#363)."""

    def _build() -> Component:
        return html.Div(
            shape_notice_text(portfolio),
            id="shape-notice",
            className="shape-notice",
        )

    return safe_render(_build)


def _build_compliance_panel(
    app: ProgramDashApp,
    ips_config: IpsConfig,
    portfolio: OptionPortfolio,
    queue: Callable[[], QueueOutcome],
) -> Component:
    """Build the IPS compliance strip; degrades independently (#298, #363).

    Computed at the *stored* book and the IPS anchor shock — deliberately
    not from the scenario explorer's dial-driven numbers — and via
    ``app.compliance``'s shared section builders + ``build_ips_compliance``
    the weekly digest's §6 and ``/design``'s own compliance panel call, so
    this line and the digest's Overall verdict read off one definition of
    "compliant".
    """

    def _build() -> Component:
        sections = compliance_sections_at_ips_anchor(portfolio, ips_config)
        compliance = build_ips_compliance(*sections)
        protection_section = sections[1]
        return compliance_strip(
            compliance,
            stale_mark=verdict_stale_mark(
                app.program_state.resolution,
                now=program_now(ips_config.program.timezone),
            ),
            excluded_expired=protection_section.excluded_expired_legs,
            accepted=accepted_marks(queue),
        )

    return safe_render(_build)


def _build_scenario_explorer_panel(
    app: ProgramDashApp,
    ips_config: IpsConfig,
    portfolio: OptionPortfolio,
) -> Component:
    """Build the crash-scenario explorer (dials, curve, numbers, cost panel).

    Degrades independently of every other /monitor panel (#363): if a
    raise (e.g. #362's crash-skew wing solve) reaches here, this whole
    panel — dials included — is replaced by a degraded notice, but the
    compliance strip, decisions, and position table above and below it
    still render, and ``register_callbacks``' dial callbacks simply have
    no matching component to fire against
    (``suppress_callback_exceptions=True``, ``factory.py``).
    """

    def _build() -> Component:
        if portfolio.unpriced_legs:
            # The scenario and its carry are figures for the whole book.
            return html.Div(
                [book_figures_not_measured(portfolio)],
                className="scenario-explorer",
            )
        convexity = ips_config.convexity
        spot_pct, vol_points, quantity = ips_anchor_dials(portfolio, ips_config)

        result = build_scenario(
            portfolio,
            ips_config,
            spot_pct=spot_pct,
            vol_points=vol_points,
            quantity=quantity,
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
        # Book-level facts for the efficiency sentence's "cheap but too
        # small" combination (#304) — this panel's own copy of the same
        # convexity_pct and vega sufficiency the compliance strip grades.
        _cost, protection_section, vega_section, _loss = (
            compliance_sections_at_ips_anchor(portfolio, ips_config)
        )
        vega_sufficiency_pct = vega_section.sufficiency_pct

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
                    _cost_panel(
                        result,
                        ips_config,
                        convexity=protection_section.convexity,
                        vega_sufficiency_pct=vega_sufficiency_pct,
                    ),
                    id="cost-panel",
                    className="cost-panel",
                ),
                _headline_sentence(
                    result,
                    portfolio_beta=ips_config.sizing.portfolio_beta,
                ),
                dcc.Location(id=_RELOAD, refresh=True),
            ],
            className="scenario-explorer",
        )

    return safe_render(_build)


def _build_decisions_panel(
    app: ProgramDashApp,
    ips_config: IpsConfig,
    portfolio: OptionPortfolio,
) -> Component:
    """Build the DECISIONS section; degrades independently (#363).

    Computes its own roll-status records and market environment rather
    than sharing :func:`_build_position_detail_panel`'s or
    :func:`_build_compliance_panel`'s copies — see ``panel_guard``'s
    module docstring on why that's what makes the isolation real.
    """

    def _build() -> Component:
        records = evaluate_roll_status(portfolio, ips_config)
        market_env = assess_market_environment(
            app.market_data,
            ips_config.market_environment,
        )
        plan = build_monetization_plan(
            portfolio,
            ips_config,
            market_env=market_env,
        )
        return _decisions_section(
            records,
            plan,
            ips_config.triggers,
            _unpriced_decisions_note(portfolio),
            unpriced_lots=len(portfolio.unpriced_legs),
        )

    return safe_render(_build)


def _build_position_detail_panel(
    ips_config: IpsConfig,
    portfolio: OptionPortfolio,
) -> Component:
    """Build the position-detail table; degrades independently (#363)."""

    def _build() -> Component:
        records = evaluate_roll_status(portfolio, ips_config)
        return _position_detail_table(records, portfolio)

    return safe_render(_build)


def _market_data_section(
    app: ProgramDashApp,
    ips_config: IpsConfig,
) -> Component:
    """Build the read-only, collapsed Market data section; degrades alone.

    Reassesses the market environment and rebuilds the ledger (#363): it
    shares nothing with the header's, so a raise in either cannot take the
    other down. It needs no priced book, so the unpriced page shows it too.
    The heading and its anchor stand outside both guards (N8a).
    """

    @cache
    def _read() -> tuple[ProvenanceLedger, datetime]:
        state = app.program_state
        environment = assess_market_environment(
            app.market_data,
            ips_config.market_environment,
        )
        now = program_now(ips_config.program.timezone)
        return (
            build_provenance_ledger(
                environment,
                state.record,
                ips_config.review,
                resolution=state.resolution,
                as_of=program_trading_date(ips_config.program.timezone).date(),
                now=now,
            ),
            now,
        )

    def _body() -> Component:
        ledger, now = _read()
        state = app.program_state
        return build_market_data(
            state.record,
            state.resolution,
            ledger,
            ips_config,
            now=now,
            heading=False,
        )

    return section_wrapper(
        _SECTION_MARKET_DATA,
        collapsed_section(
            _SECTION_MARKET_DATA.title,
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


def _on_breach_legs(portfolio: OptionPortfolio, ips_config: IpsConfig) -> int:
    """Count the legs waiting on the breach, as the Roll plan counts them."""
    decided = (
        leg_action(record, ips_triggers=ips_config.triggers)
        for record in evaluate_roll_status(portfolio, ips_config)
    )
    return sum(
        action is not None and action.action is RollAction.ON_BREACH
        for action in decided
    )


def _convexity_unchecked(
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
) -> str | None:
    """Say why the rolling answer could not read convexity, if it could not."""
    records = evaluate_roll_status(portfolio, ips_config)
    return convexity_unchecked(
        (r.convexity for r in records),
        unpriced=len(portfolio.unpriced_legs),
    )


def _numbers_by_key(
    app: ProgramDashApp,
    ips_config: IpsConfig,
) -> dict[str, HeadlineNumber]:
    """Return the five headline numbers, by key."""
    return {
        number.key: number
        for number in build_headline_numbers(
            app.program_state,
            ips_config,
            as_of=program_trading_date(ips_config.program.timezone).date(),
        )
    }


def _crash_answer(
    numbers: dict[str, HeadlineNumber],
    *,
    stale_mark: str | None,
) -> str:
    """Answer the crash question from the same figures printed above it."""
    gain, offset = numbers["hedge-gain"], numbers["offset-ratio"]
    if gain.value == NOT_MEASURED:
        return f"{NOT_MEASURED.capitalize()}: {gain.note}."
    rest = (
        "; there is no underlying loss to offset"
        if offset.value == NO_WORD
        else f", offsetting {offset.value} of the underlying's loss"
    )
    aged = "" if stale_mark is None else f" (read {stale_mark})"
    return f"It gains {gain.value} {gain.note}{rest}{aged}."


def _stale_mark(app: ProgramDashApp, ips_config: IpsConfig) -> str | None:
    """Return the mark the compliance strip carries, for what sits by it."""
    return verdict_stale_mark(
        app.program_state.resolution,
        now=program_now(ips_config.program.timezone),
    )


def _with_price_age(answer: str, mark: str | None, *, how: str) -> str:
    """Add how old the prices are to an answer, when they are old (#554)."""
    if mark is None:
        return answer
    return f"{answer.removesuffix('.')} ({how} {mark})."


def _held_answer(state: ProgramState) -> str:
    """Say how many lots are held, and how many nothing prices."""
    count = len(state.record.legs)
    unpriced = len(state.portfolio.unpriced_legs)
    tail = f"; {lots_not_priced(unpriced)}" if unpriced else ""
    return f"{format_count(count, 'lot')}{tail}."


def _standing_section(
    app: ProgramDashApp,
    ips_config: IpsConfig,
    portfolio: OptionPortfolio,
    numbers: Callable[[], dict[str, HeadlineNumber]],
    queue: Callable[[], QueueOutcome],
) -> Component:
    """Build "Where the program stands": the strip, then the five numbers.

    It takes the Compliance panel's place (B5): the one panel open by
    default. The strip answers the question; each half degrades alone.
    """
    return section_wrapper(
        _SECTION_COMPLIANCE,
        html.Div(
            [
                html.H2(_SECTION_COMPLIANCE.title),
                question_line(
                    "Is the book inside policy, and at what cost?", ""
                ),
                _build_compliance_panel(app, ips_config, portfolio, queue),
                safe_render(
                    lambda: five_numbers(
                        list(numbers().values()),
                        stale_mark=_stale_mark(app, ips_config),
                        valuation_line=valuation_day_line(
                            app.program_state.resolution.priced_session,
                            program_trading_date(
                                ips_config.program.timezone,
                            ).date(),
                        ),
                    ),
                ),
            ],
            className="standing",
        ),
    )


def render(app: ProgramDashApp) -> html.Div:
    """Build the /monitor page: crash-led headline, decisions, position detail.

    Every policy-dependent panel needs ``app.ips_config`` — when it's
    ``None`` there is no crash anchor to render around, so the whole
    page becomes a single "no IPS policy loaded" state rather than
    fabricating one.

    Each panel below is built by its own
    :func:`~deltadewa.app.panel_guard.safe_render`-wrapped function
    (#363): a raise in any one panel's analysis calls degrades that
    panel to a visible notice and leaves the rest of the page intact,
    where before this the whole page returned HTTP 500.
    """
    if app.ips_config is None:
        return _no_ips_layout(app.program_state)

    ips_config = app.ips_config
    if not app.program_state.priced:
        return build_unpriced_layout(
            app.program_state,
            title="Monitor",
            page_class="page-monitor",
            queue=queue_block(app, ips_config),
            body=[_market_data_section(app, ips_config), _page_footer()],
        )
    portfolio = app.program_state.portfolio

    # Each is read once for the page, inside whichever guard asks first.
    @cache
    def queue() -> QueueOutcome:
        return build_queue(app, ips_config)

    @cache
    def numbers() -> dict[str, HeadlineNumber]:
        return _numbers_by_key(app, ips_config)

    # #357: each anchor wraps the panel's already-built (safe_render'd)
    # output rather than living inside that closure — see section_nav's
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
            _build_shape_notice_panel(portfolio),
            _standing_section(app, ips_config, portfolio, numbers, queue),
            section_wrapper(
                _SECTION_CRASH_SCENARIO,
                collapsed_section(
                    _SECTION_CRASH_SCENARIO.title,
                    "What does the hedge do in the IPS crash?",
                    _answer(
                        lambda: _crash_answer(
                            numbers(),
                            stale_mark=_stale_mark(app, ips_config),
                        ),
                    ),
                    _build_scenario_explorer_panel(app, ips_config, portfolio),
                ),
            ),
            section_wrapper(
                _SECTION_DECISIONS,
                collapsed_section(
                    _SECTION_DECISIONS.title,
                    "Do any legs need rolling?",
                    _answer(
                        lambda: _with_price_age(
                            roll_answer(
                                queue(),
                                unpriced_lots=len(portfolio.unpriced_legs),
                                on_breach_legs=_on_breach_legs(
                                    portfolio,
                                    ips_config,
                                ),
                                unchecked=_convexity_unchecked(
                                    portfolio,
                                    ips_config,
                                ),
                            ),
                            _stale_mark(app, ips_config),
                            how="read",
                        ),
                    ),
                    _build_decisions_panel(app, ips_config, portfolio),
                ),
            ),
            section_wrapper(
                _SECTION_POSITION_DETAIL,
                collapsed_section(
                    _SECTION_POSITION_DETAIL.title,
                    "What is held?",
                    _answer(
                        lambda: _with_price_age(
                            _held_answer(app.program_state),
                            _stale_mark(app, ips_config),
                            how="valued",
                        ),
                    ),
                    _build_position_detail_panel(ips_config, portfolio),
                    class_name="position-detail",
                ),
            ),
            _market_data_section(app, ips_config),
            word_key_block(),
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
        Output("cost-panel", "children"),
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
            # must not draw a partial figure, and its header, compliance
            # strip and headline were drawn for the whole book: load it again.
            return no_update, no_update, no_update, _PAGE_PATH
        result = build_scenario(
            portfolio,
            ips_config,
            spot_pct=spot_pct,
            vol_points=vol_points,
            quantity=quantity,
        )
        # Book-level facts for the efficiency sentence's "cheap but too
        # small" combination (#304) — read fresh from the live portfolio
        # on every dial move (never cached across callback firings), but
        # via the single-shock convexity call (not #298's full 51-point
        # compute_crash_convexity): unaffected by any of the three dials,
        # so it would be identical work repeated on every keystroke.
        convexity = book_convexity_grading(portfolio, ips_config.convexity)
        vega_sufficiency_pct = PortfolioAnalyzer(
            portfolio,
        ).calculate_vega_sufficiency_pct()

        patched = Patch()
        patched["data"][4]["x"] = [result.spot_pct]
        patched["data"][4]["y"] = [result.hedge_value_shocked]
        return (
            patched,
            _scenario_numbers(result),
            _cost_panel(
                result,
                ips_config,
                convexity=convexity,
                vega_sufficiency_pct=vega_sufficiency_pct,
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
