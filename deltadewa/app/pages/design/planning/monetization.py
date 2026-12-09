"""PLANNING zone: the Monetization panel.

The market-environment snapshot (``market_env``) is a parameter, not
computed here — see ``market_env.py``'s module docstring for the
shared-snapshot invariant this panel is the other half of.

``basis_crash_skew`` is a parameter, not a module constant: every
PLANNING panel that prices the IPS crash shares this basis chip text,
so the string lives in ``page.py`` and is passed down.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from dash import Input, Output, html

from deltadewa.analysis.market_environment import assess_market_environment
from deltadewa.analysis.monetization import build_monetization_plan
from deltadewa.analysis.vocabulary import NO_WORD
from deltadewa.app.basis_chip import basis_chip
from deltadewa.app.compliance import verdict_stale_mark
from deltadewa.app.panel_guard import safe_render as _safe_render
from deltadewa.app.panel_head import question_line
from deltadewa.app.section_nav import SectionSpec
from deltadewa.clock import program_now
from deltadewa.formatters.values import format_money, format_pct

from ..book import BOOK_VERSION_STORE

if TYPE_CHECKING:
    from collections.abc import Callable

    from dash.development.base_component import Component

    from deltadewa.analysis.market_environment import MarketEnvironment
    from deltadewa.analysis.monetization import (
        MonetizationPlan,
        MonetizationStepStatus,
    )
    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio

#: #357: this panel's TOC entry and heading id, from one source.
SECTION: Final[SectionSpec] = SectionSpec(
    anchor_id="section-monetization",
    title="Monetization",
)


def _of_puts(sell_pct: float) -> str:
    """Say a share to sell, and what it is a share of (#584)."""
    return format_pct(sell_pct, of="the long puts")


def _monetization_step_row(step: MonetizationStepStatus) -> html.Tr:
    """One row of the IPS monetization schedule."""
    return html.Tr(
        [
            html.Td(format_pct(step.gain_pct, of=None)),
            html.Td(format_pct(step.sell_pct, of=None)),
            html.Td("triggered" if step.triggered else "not yet"),
            html.Td(format_money(step.cumulative_sell_value, compact=True)),
        ],
    )


def _monetization_panel_view(
    plan: MonetizationPlan,
    *,
    stale_mark: str | None = None,
) -> Component:
    """Render the full IPS monetization schedule at the current mark.

    Unlike /monitor's one-sentence summary, shows every schedule step —
    now meaningful for a hand-entered book once B0 gave entry_premium a
    write path.
    """
    children: list[Component]
    if plan.unevaluated_reason is not None:
        children = [
            html.P(plan.unevaluated_reason, className="plain-language"),
        ]
    else:
        gain_text = (
            format_pct(plan.current_gain_pct, of="premium paid")
            if plan.current_gain_pct is not None
            else NO_WORD
        )
        header = html.Tr(
            [
                html.Th("Gain trigger, on premium paid"),
                html.Th("Sell, of the long puts"),
                html.Th("Status"),
                # #327: explicit about granularity, per the issue -- a
                # marginal (this-step-alone) figure sitting next to a
                # cumulative summary line below would invite misreading.
                html.Th("Cumulative value"),
            ],
        )
        rows = [_monetization_step_row(step) for step in plan.steps]
        children = [
            html.P(
                f"Current hedge gain (long puts only): {gain_text}.",
                className="plain-language",
            ),
            html.Table(
                [html.Thead(header), html.Tbody(rows)],
                className="planning-table",
            ),
            html.P(
                "Recommended cumulative sell: "
                f"{_of_puts(plan.recommended_cumulative_sell_pct)} "
                f"({format_money(plan.value_to_harvest, compact=True)} to "
                "harvest) — "
                f"{_of_puts(plan.remaining_sell_capacity)} remaining "
                "sell capacity in the schedule.",
            ),
        ]
    if plan.vol_spike_context is not None:
        children.append(
            html.P(plan.vol_spike_context, className="vol-spike-context"),
        )
    answer = _gains_answer(plan)
    if stale_mark is not None:
        answer = f"{answer} Read {stale_mark}."
    question = question_line("Are there gains to take?", answer)
    return html.Div([question, *children])


def _gains_answer(plan: MonetizationPlan) -> str:
    """Answer from the plan the panel goes on to detail."""
    if plan.unevaluated_reason is not None:
        return "Not judged: the reason is below."
    if plan.recommended_cumulative_sell_pct > 0:
        return (
            "Yes: the schedule says sell "
            f"{_of_puts(plan.recommended_cumulative_sell_pct)} in all."
        )
    return "No: no step of the schedule has been reached."


def _render_monetization_panel_logic(
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    market_env: MarketEnvironment | None,
    stale_mark: str | None = None,
) -> Component:
    """Render the monetization panel at the current mark."""
    return _safe_render(
        lambda: _monetization_panel_view(
            build_monetization_plan(
                portfolio,
                ips_config,
                market_env=market_env,
            ),
            stale_mark=stale_mark,
        ),
    )


def layout(
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    market_env: Callable[[], MarketEnvironment],
    basis_crash_skew: str,
    stale_mark: str | None = None,
) -> html.Div:
    """Build the Monetization panel."""
    return html.Div(
        [
            html.H3(
                [SECTION.title, basis_chip(basis_crash_skew)],
                id=SECTION.anchor_id,
            ),
            html.Div(
                _safe_render(
                    lambda: _render_monetization_panel_logic(
                        portfolio=portfolio,
                        ips_config=ips_config,
                        market_env=market_env(),
                        stale_mark=stale_mark,
                    ),
                ),
                id="plan-monetization-panel",
            ),
        ],
        className="panel",
    )


def register(app: ProgramDashApp, *, ips_config: IpsConfig) -> None:
    """Wire the Monetization panel's re-render callback."""

    @app.callback(
        Output("plan-monetization-panel", "children"),
        Input(BOOK_VERSION_STORE, "data"),
    )
    def _render_monetization_panel(_version: int) -> Component:
        return _safe_render(
            lambda: _render_monetization_panel_logic(
                portfolio=app.program_state.portfolio,
                ips_config=ips_config,
                market_env=assess_market_environment(
                    app.market_data,
                    ips_config.market_environment,
                ),
                stale_mark=verdict_stale_mark(
                    app.program_state.resolution,
                    now=program_now(ips_config.program.timezone),
                ),
            ),
        )
