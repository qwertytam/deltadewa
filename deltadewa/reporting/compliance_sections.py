"""The three IPS-compliance sections for a book, built one way (9c.4).

``/monitor``'s strip, ``/design``'s compliance panel, the ladder composer's
shadow book and the action queue all grade a book off the same three
sections. They live in ``reporting/`` (beside :func:`build_ips_compliance`,
which consumes them) rather than ``app/`` because the weekly digest builds the
action queue too, and ``reporting/`` never imports ``app/``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from deltadewa.analysis.base import PortfolioAnalyzer
from deltadewa.analysis.crash_payoff import compute_crash_convexity
from deltadewa.analysis.crash_repricing import CrashShock
from deltadewa.analysis.maturity import MaturityBuckets
from deltadewa.reporting.program_report import (
    build_cost_section,
    build_protection_section,
    build_vega_section,
)

if TYPE_CHECKING:
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.reporting.program_report import (
        CostSection,
        ProtectionSection,
        VegaSection,
    )

__all__ = ["compliance_sections_at_ips_anchor"]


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
