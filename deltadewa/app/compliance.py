"""The IPS compliance strip (#298) — one definition, shown on two pages.

``/monitor``'s compliance strip and ``/design``'s PLANNING-zone compliance
panel (Batch 8a.4) both need the same thing: the three
``reporting.program_report`` sections — carry, crash convexity, vega
sufficiency (#409) — computed at the IPS crash anchor for the *current*
book, graded by ``build_ips_compliance``, and rendered as one PASS/FAIL
line. Each page used to build its own copy of the section-computation glue
(``monitor.py``'s old ``_compliance_sections``); a second copy is exactly
the class of drift #298/#409's single-compliance rule exists to prevent,
so both pages now call the same three functions here.

``reporting.program_report`` itself stays repricing-free by design (see
its own module docstring) — this module is where the actual
``PortfolioAnalyzer``/``compute_crash_convexity`` calls happen; their
results are handed to program_report's section builders, which do no
further computation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from dash import html
from dash.development.base_component import Component

from deltadewa.analysis.monitor_scenario import (
    build_scenario,
    ips_anchor_dials,
)
from deltadewa.analysis.pricing_resolution import (
    feed_alarm,
    old_quotes,
    stale_verdict_mark,
)
from deltadewa.reporting.compliance_sections import (
    compliance_sections_at_ips_anchor,
    compliance_sentence,
)
from deltadewa.reporting.program_report import (
    build_ips_compliance,
    expired_legs_caveat,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import date, datetime

    from deltadewa.analysis.compliance import (
        IpsComplianceSection,
    )
    from deltadewa.analysis.hedge_efficiency import HedgeEfficiency
    from deltadewa.analysis.pricing_resolution import ResolvedInputs
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio


@dataclass(frozen=True)
class Scorecard:
    """One book's standing against the program, graded once (#410).

    The IPS compliance rows (carry, crash convexity, vega sufficiency) plus
    the hedge-efficiency reading -- the handbook's convexity-to-carry ratio
    against the IPS band, which is how Part VII compares one ladder with
    another. Built for the live book and for a proposed ladder's shadow
    book by the *same* call, so a baseline and a proposal are graded by one
    function and cannot be graded differently.

    Attributes:
        compliance: The strip's rows and overall verdict.
        efficiency: Crash gain per dollar of annual carry, read against the
            IPS band.

    """

    compliance: IpsComplianceSection
    efficiency: HedgeEfficiency


def scorecard(
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
) -> Scorecard:
    """Grade *portfolio* the way the program grades the live book.

    No arithmetic of its own: the compliance rows come from
    :func:`compliance_sections_at_ips_anchor` (what ``/monitor``'s and
    ``/design``'s strips render), and the efficiency from
    :func:`~deltadewa.analysis.monitor_scenario.build_scenario` at the IPS
    anchor -- the same call ``/monitor``'s cost panel makes. That is what
    lets a ladder composer show a proposal beside the live book without a
    second grader.
    """
    compliance = build_ips_compliance(
        *compliance_sections_at_ips_anchor(portfolio, ips_config),
    )
    dials = ips_anchor_dials(portfolio, ips_config)
    scenario = build_scenario(
        portfolio,
        ips_config,
        spot_pct=dials.spot_pct,
        vol_points=dials.vol_points,
        quantity=dials.quantity,
    )
    return Scorecard(compliance=compliance, efficiency=scenario.efficiency)


def verdict_stale_mark(
    resolution: ResolvedInputs,
    *,
    now: datetime,
) -> str | None:
    """Return what a verdict on *resolution*'s prices says beside itself.

    The feed alarm's mark ("on prices n sessions old") and that of any lot
    on an old quote or fill, or ``None`` for neither. Aged at *now*, never
    at the start-up instant.
    """
    return stale_verdict_mark(
        feed_alarm(resolution, now=now),
        old_quotes(resolution, now=now),
    )


def compliance_strip(
    compliance: IpsComplianceSection,
    *,
    stale_mark: str | None,
    excluded_expired: tuple[str, ...] = (),
    accepted: Mapping[str, date] | None = None,
) -> html.Div:
    """Build the one-line IPS compliance strip (#298).

    The program's single definition of "compliant" is
    ``reporting.program_report.build_ips_compliance`` — the same function
    the weekly digest's §6 calls. This renders its result; it never
    re-derives pass/fail from a band comparison of its own, so this line,
    the digest's Overall verdict, and every page that calls it cannot
    silently disagree.

    Callers build ``compliance`` from the *stored* book at the IPS
    anchor via :func:`compliance_sections_at_ips_anchor` — never from a
    scenario explorer's dial-driven numbers — so this line states a fact
    about the book and the policy, not about a what-if.

    Args:
        compliance: This week's compliance result, computed at the IPS
            anchor via ``build_ips_compliance``.
        stale_mark: :func:`verdict_stale_mark` for the prices the book was
            graded on, or ``None``. It marks the verdict and never gates
            it: a breach on old prices is still shown as a breach.
        excluded_expired: ``ProtectionSection.excluded_expired_legs``
            (#375) — long-put leg labels dropped from the convexity
            figures for being already expired. Empty ``()`` (the
            default) renders no caveat.
        accepted: The day each accepted breach was accepted, by metric,
            from the queue: said beside the FAIL, never instead of it.

    Returns:
        ``id="compliance-strip"`` — a FAIL book cannot render a page
        carrying this without this id present
        (``tests/test_app/test_monitor.py``'s structural guard asserts
        exactly that, rather than pinning a string).

    """
    text, modifier = compliance_sentence(
        compliance,
        stale_mark=stale_mark,
        accepted=accepted,
    )

    children: list[Component] = [
        html.P(
            text,
            className=f"compliance-verdict compliance-verdict--{modifier}",
        ),
    ]
    expired_caveat = expired_legs_caveat(excluded_expired)
    if expired_caveat is not None:
        children.append(
            html.P(expired_caveat, className="plain-language"),
        )
    return html.Div(
        children,
        id="compliance-strip",
        className="compliance-strip",
    )
