"""The IPS-compliance readings for a book, built one way (9c.4).

``/monitor``'s strip, ``/design``'s compliance panel, the ladder composer's
shadow book and the action queue all grade a book off the same four
readings. They live in ``reporting/`` (beside :func:`build_ips_compliance`,
which consumes them) rather than ``app/`` because the weekly digest builds the
action queue too, and ``reporting/`` never imports ``app/``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from deltadewa.analysis.base import PortfolioAnalyzer
from deltadewa.analysis.breach_escalation import BreachState
from deltadewa.analysis.breach_text import breach_line, breach_reading
from deltadewa.analysis.compliance import ComplianceStanding
from deltadewa.analysis.convexity_band import (
    COULD_NOT_BE_MEASURED,
    NOT_MEASURED,
)
from deltadewa.analysis.crash_payoff import compute_crash_convexity
from deltadewa.analysis.crash_repricing import CrashShock
from deltadewa.analysis.drawdown import CrashLossGrading, grade_crash_loss
from deltadewa.analysis.maturity import MaturityBuckets
from deltadewa.analysis.vocabulary import say
from deltadewa.reporting.program_report import (
    CostSection,
    ProtectionSection,
    VegaSection,
    build_cost_section,
    build_protection_section,
    build_vega_section,
    option_lots,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import date

    from deltadewa.analysis.compliance import IpsComplianceSection
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio

#: The four IPS readings, in the order ``build_ips_compliance`` takes them.
ComplianceSections = tuple[
    CostSection,
    ProtectionSection,
    VegaSection,
    CrashLossGrading,
]

__all__ = [
    "ComplianceSections",
    "compliance_sections_at_ips_anchor",
    "compliance_sentence",
]


def compliance_sections_at_ips_anchor(
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
) -> ComplianceSections:
    """Build the four IPS-compliance readings for *portfolio* right now.

    One per standing IPS limit — carry, crash convexity, vega sufficiency
    (#409) and the drawdown tolerance (#547) — packaged exactly as
    ``build_ips_compliance`` consumes them, so every caller grades the same
    book off the same inputs.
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
        lots=option_lots(portfolio),
    )
    protection_section = build_protection_section(crash_result)
    vega_section = build_vega_section(
        sufficiency_pct=analyzer.calculate_vega_sufficiency_pct(),
        ips_vega=ips_config.vega,
    )
    return (
        cost_section,
        protection_section,
        vega_section,
        grade_crash_loss(portfolio, ips_config),
    )


def _metric_list(
    compliance: IpsComplianceSection,
    *,
    passing_only: bool = False,
) -> str:
    """Name every metric the compliance section actually graded (#409).

    Lower-cased and comma-joined with a trailing "and", e.g. ``"carry
    cost, crash convexity and vega sufficiency"``. The PASS line is built
    from this rather than from a hand-written list of metric names, so a
    row added to ``build_ips_compliance`` cannot leave the sentence
    describing a narrower question than the verdict answers.

    Metric names are lower-cased only at their first character, so "IPS" and
    similar stay as written: the row labels are title-cased for a table
    header and this sentence is prose. With *passing_only*, only the rows in
    policy are named (the FAIL line says which others are fine, #648).
    """
    names = [
        row.metric[:1].lower() + row.metric[1:]
        for row in compliance.rows
        if not passing_only or row.passes is True
    ]
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


def compliance_sentence(
    compliance: IpsComplianceSection,
    *,
    stale_mark: str | None,
    accepted: Mapping[str, date] | None = None,
) -> tuple[str, str]:
    """Say the compliance strip in one line, and which of the three it is.

    ``/monitor``'s and ``/design``'s strips and the digest's "Where the
    program stands" print this one sentence.

    Args:
        compliance: The graded rows.
        stale_mark: What old prices put beside the verdict, or ``None``.
        accepted: The day each accepted breach was accepted, by metric
            (:meth:`~deltadewa.analysis.queue_items.ActionQueue.accepted_on`).
            An accepted breach still reads as a breach: the date is said
            beside it and nothing else changes.

    Returns:
        The sentence, and ``"pass"``, ``"fail"`` or ``"incomplete"``.

    """
    standing = compliance.standing
    lead = (
        "IPS compliance"
        if stale_mark is None
        else f"IPS compliance ({stale_mark})"
    )
    if standing is ComplianceStanding.PASS:
        return (
            (
                f"{lead}: {say(standing)} — {_metric_list(compliance)} all "
                "within policy."
            ),
            "pass",
        )
    if standing is ComplianceStanding.INCOMPLETE:
        # Nothing is breached, but a banded metric could not be read: not a
        # PASS (it was not checked) and not a FAIL (nothing breached). With
        # every row unmeasured, as with one lot unpriced, "nothing is out of
        # policy" would reassure about a book nothing graded.
        unmeasured = compliance.unmeasured_metrics
        found = (
            "nothing could be checked:"
            if len(unmeasured) == len(compliance.rows)
            else f"nothing is {say(BreachState.BREACH)}, but"
        )
        return (
            (
                f"{lead}: {say(standing)} — {found} {', '.join(unmeasured)} "
                f"{COULD_NOT_BE_MEASURED}."
            ),
            "incomplete",
        )
    accepted = {} if accepted is None else accepted
    clauses = [
        breach_line(breach_reading(row, accepted=accepted.get(row.metric)))
        for row in compliance.rows
        if row.passes is False
    ]
    text = f"{lead}: {say(standing)} — " + "; ".join(clauses)
    if any(row.passes is True for row in compliance.rows):
        text += f"; {_metric_list(compliance, passing_only=True)} within policy"
    text += "."
    if compliance.unmeasured_metrics:
        text += (
            f" {NOT_MEASURED.capitalize()}: "
            + ", ".join(compliance.unmeasured_metrics)
            + "."
        )
    return text, "fail"
