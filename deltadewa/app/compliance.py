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

from deltadewa.analysis.base import PortfolioAnalyzer
from deltadewa.analysis.convexity_band import (
    COULD_NOT_BE_MEASURED,
    NOT_MEASURED,
)
from deltadewa.analysis.crash_payoff import compute_crash_convexity
from deltadewa.analysis.crash_repricing import CrashShock
from deltadewa.analysis.maturity import MaturityBuckets
from deltadewa.analysis.monitor_scenario import (
    build_scenario,
    ips_anchor_dials,
)
from deltadewa.analysis.pricing_resolution import (
    feed_alarm,
    old_quotes,
    stale_verdict_mark,
)
from deltadewa.reporting.program_report import (
    ComplianceStanding,
    CostSection,
    ProtectionSection,
    VegaSection,
    build_cost_section,
    build_ips_compliance,
    build_protection_section,
    build_vega_section,
    expired_legs_caveat,
)

if TYPE_CHECKING:
    from datetime import datetime

    from deltadewa.analysis.hedge_efficiency import HedgeEfficiency
    from deltadewa.analysis.pricing_resolution import ResolvedInputs
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.reporting.program_report import IpsComplianceSection


def compliance_sections_at_ips_anchor(
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
) -> tuple[CostSection, ProtectionSection, VegaSection]:
    """Build the three IPS-compliance sections for *portfolio* right now.

    One per standing IPS band — carry, crash convexity, vega sufficiency
    (#409) — packaged exactly as ``build_ips_compliance`` consumes them,
    so every caller grades the same book off the same three inputs.
    Priced at the IPS crash anchor (``CrashShock.from_ips``), the same
    basis ``/monitor``'s gauge and ``/design``'s PLANNING zone both use.
    """
    convexity = ips_config.convexity
    crash_result = compute_crash_convexity(
        portfolio,
        shock=CrashShock.from_ips(convexity),
        ips_convexity=convexity,
    )
    analyzer = PortfolioAnalyzer(portfolio)
    cost_section = build_cost_section(
        carry_metrics=analyzer.calculate_carry_metrics(
            MaturityBuckets.from_ips(ips_config.maturity_buckets),
        ),
        book_notional=(
            abs(portfolio.underlying_quantity) * portfolio.spot_price
        ),
        budget_annual_pct=ips_config.budget.annual_carry_pct,
        unpriced_lots=len(portfolio.unpriced_legs),
    )
    protection_section = build_protection_section(crash_result)
    vega_section = build_vega_section(
        sufficiency_pct=analyzer.calculate_vega_sufficiency_pct(),
        ips_vega=ips_config.vega,
    )
    return cost_section, protection_section, vega_section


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


def metric_list(compliance: IpsComplianceSection) -> str:
    """Name every metric the compliance section actually graded (#409).

    Lower-cased and comma-joined with a trailing "and", e.g. ``"carry
    cost, crash convexity and vega sufficiency"``. The PASS line is built
    from this rather than from a hand-written list of metric names, so a
    row added to ``build_ips_compliance`` cannot leave the sentence
    describing a narrower question than the verdict answers.

    Metric names are lower-cased only at their first character — "IPS" and
    similar stay as written — because the row labels are title-cased for a
    table header and this sentence is prose.
    """
    names = [row.metric[:1].lower() + row.metric[1:] for row in compliance.rows]
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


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

    Returns:
        ``id="compliance-strip"`` — a FAIL book cannot render a page
        carrying this without this id present
        (``tests/test_app/test_monitor.py``'s structural guard asserts
        exactly that, rather than pinning a string).

    """
    standing = compliance.standing
    lead = (
        "IPS compliance"
        if stale_mark is None
        else f"IPS compliance ({stale_mark})"
    )
    if standing is ComplianceStanding.PASS:
        # The metrics are named from the rows themselves, never spelled out
        # here (#409). The old wording enumerated "carry and crash
        # convexity" as a literal, which stayed narrowly true while
        # ``build_ips_compliance`` silently omitted a third banded IPS
        # metric — a reader taking PASS to mean "in policy" had no way to
        # see the sentence was describing a smaller question than they
        # were asking. Deriving it means the line cannot narrow again
        # without the row disappearing too.
        text = f"{lead}: PASS — {metric_list(compliance)} all within policy."
        modifier = "pass"
    elif standing is ComplianceStanding.INCOMPLETE:
        # Nothing is breached, but a banded metric could not be read: not a
        # PASS (it was not checked) and not a FAIL (nothing breached). With
        # every row unmeasured, as with one lot unpriced, "nothing is out of
        # policy" would reassure about a book nothing graded.
        unmeasured = compliance.unmeasured_metrics
        found = (
            "nothing could be checked:"
            if len(unmeasured) == len(compliance.rows)
            else "nothing is out of policy, but"
        )
        text = (
            f"{lead}: INCOMPLETE — {found} {', '.join(unmeasured)} "
            f"{COULD_NOT_BE_MEASURED}."
        )
        modifier = "incomplete"
    else:
        clauses = [
            f"{row.metric} {row.actual} vs. target {row.target}"
            for row in compliance.rows
            if row.passes is False
        ]
        text = f"{lead}: FAIL — " + "; ".join(clauses) + "."
        if compliance.unmeasured_metrics:
            text += (
                f" {NOT_MEASURED.capitalize()}: "
                + ", ".join(compliance.unmeasured_metrics)
                + "."
            )
        modifier = "fail"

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
