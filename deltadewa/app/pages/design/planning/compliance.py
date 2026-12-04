"""PLANNING zone: the IPS compliance strip (#298), now also on /design.

``/monitor``'s compliance strip has always been the program's one-line
PASS/FAIL headline (#298); ``/design`` never carried it, which read as
an oversight rather than a decision once field-tested against the live
book — nothing in the docs or the strip's own history documented leaving
it off this page deliberately. Batch 8a.4 adds it here, reusing
``app.compliance`` end to end (both the section computation and the
rendered strip itself) rather than writing a second grader — the same
#298/#409 discipline this page's other panels already follow for their
own numbers.

Unlike every other PLANNING panel, compliance is not priced on one
basis: carry and vega sufficiency read the book at today's market, crash
convexity reads it at the IPS crash shock — that mix is exactly what
"compliant" means, not a single repriced number, so it carries its own
chip rather than the zone's shared crash-skew one.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from dash import Input, Output, html

from deltadewa.app.basis_chip import basis_chip
from deltadewa.app.compliance import (
    compliance_strip,
    verdict_stale_mark,
)
from deltadewa.app.panel_guard import safe_render as _safe_render
from deltadewa.app.panel_head import question_line
from deltadewa.app.queue_block import accepted_marks, build_queue
from deltadewa.app.section_nav import SectionSpec
from deltadewa.clock import program_now
from deltadewa.reporting.compliance_sections import (
    compliance_sections_at_ips_anchor,
)
from deltadewa.reporting.program_report import build_ips_compliance

from ..book import BOOK_VERSION_STORE

if TYPE_CHECKING:
    from collections.abc import Callable

    from dash.development.base_component import Component

    from deltadewa.analysis.pricing_resolution import ResolvedInputs
    from deltadewa.analysis.queue_items import QueueOutcome
    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio

_BASIS_IPS_POLICY = "basis: IPS policy verdict"

#: #357: this panel's TOC entry and heading id, from one source. Same
#: anchor id monitor.py's own compliance section uses — the two pages
#: never render at once, so the id is free to repeat (precedent:
#: "shape-notice").
SECTION: Final[SectionSpec] = SectionSpec(
    anchor_id="section-compliance",
    title="Compliance",
)


def _render_compliance_panel_logic(
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    resolution: ResolvedInputs,
    queue: Callable[[], QueueOutcome] | None = None,
) -> Component:
    """Render the compliance strip for the current book."""

    def _build() -> Component:
        cost_section, protection_section, vega_section = (
            compliance_sections_at_ips_anchor(portfolio, ips_config)
        )
        compliance = build_ips_compliance(
            cost_section,
            protection_section,
            vega_section,
        )
        strip = compliance_strip(
            compliance,
            stale_mark=verdict_stale_mark(
                resolution,
                now=program_now(ips_config.program.timezone),
            ),
            excluded_expired=protection_section.excluded_expired_legs,
            accepted=None if queue is None else accepted_marks(queue),
        )
        # The strip is the answer.
        return html.Div(
            [question_line("Is the book inside policy?", ""), strip]
        )

    return _safe_render(_build)


def layout(
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    resolution: ResolvedInputs,
    queue: Callable[[], QueueOutcome],
) -> html.Div:
    """Build the Compliance panel.

    The verdict is a repricing of the priced book against the policy, so it
    reads no market-environment reading: only *resolution*, to mark itself
    stale while the pricing feed is down.
    """
    return html.Div(
        [
            html.H3(
                [SECTION.title, basis_chip(_BASIS_IPS_POLICY)],
                id=SECTION.anchor_id,
            ),
            html.Div(
                _render_compliance_panel_logic(
                    portfolio=portfolio,
                    ips_config=ips_config,
                    resolution=resolution,
                    queue=queue,
                ),
                id="plan-compliance-panel",
            ),
        ],
        className="panel",
    )


def register(app: ProgramDashApp, *, ips_config: IpsConfig) -> None:
    """Wire the Compliance panel's re-render callback."""

    @app.callback(
        Output("plan-compliance-panel", "children"),
        Input(BOOK_VERSION_STORE, "data"),
    )
    def _render_compliance_panel(_version: int) -> Component:
        # The state's priced book and resolution are read inside the guard,
        # so a raise degrades this panel alone.
        return _safe_render(
            lambda: _render_compliance_panel_logic(
                portfolio=app.program_state.portfolio,
                ips_config=ips_config,
                resolution=app.program_state.resolution,
                queue=lambda: build_queue(app, ips_config),
            ),
        )
