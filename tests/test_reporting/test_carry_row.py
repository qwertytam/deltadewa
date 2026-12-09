"""The carry row grades net carry, and says what it could not (#588, #607).

Invented books. The budget is written against the whole structure's theta, so
a net gain spends nothing, and with no underlying there is no share to take.
"""

from __future__ import annotations

import pytest

from deltadewa.analysis.carry import NO_NOTIONAL
from deltadewa.analysis.compliance import (
    ComplianceStanding,
    HedgeDirection,
    IpsComplianceRow,
    IpsComplianceSection,
)
from deltadewa.analysis.drawdown import CrashLossGrading
from deltadewa.reporting.program_report import (
    build_cost_section,
    build_ips_compliance,
    build_protection_section,
    build_vega_section,
)

from ..test_analysis.test_roll_by import _book, _ips, _put
from .test_numpy_carry_flag import _crash_result

_BUDGET = 1.0
_NOTIONAL = 1_000_000.0


def _row(
    theta: float,
    *,
    notional: float = _NOTIONAL,
    long_theta: float | None = None,
    short_theta: float = 0.0,
) -> tuple[IpsComplianceRow, IpsComplianceSection]:
    cost = build_cost_section(
        carry_metrics={
            "total_theta_annual": theta,
            "long_theta_annual": theta if long_theta is None else long_theta,
            "short_theta_annual": short_theta,
        },
        book_notional=notional,
        budget_annual_pct=_BUDGET,
        unpriced_lots=0,
    )
    book = _book(_put(days=400))
    book.underlying_quantity = 500
    section = build_ips_compliance(
        cost,
        build_protection_section(_crash_result(book)),
        build_vega_section(sufficiency_pct=2.5, ips_vega=_ips().vega),
        CrashLossGrading(
            loss_pct=1.0,
            tolerance_pct=15.0,
            shock_pct=-25.0,
            portfolio_beta=1.0,
        ),
    )
    row = next(r for r in section.rows if r.metric == "Annual carry cost")
    return row, section


class TestANetGainSpendsNothing:
    """A book whose net theta is a gain larger than the budget (#588)."""

    def test_it_passes_and_asks_for_nothing(self) -> None:
        row, _ = _row(30_000.0, long_theta=-10_000.0, short_theta=40_000.0)

        assert row.passes is True
        assert row.action is None
        assert row.remedy is None
        assert row.direction is None
        assert row.actual == "earns 3.00%"

    def test_the_same_size_of_cost_still_fails_and_reduces(self) -> None:
        row, _ = _row(-30_000.0)

        assert row.passes is False
        assert row.direction is HedgeDirection.REDUCE
        assert row.remedy is not None
        assert row.actual == "3.00%"


class TestNoNotionalIsNotMeasured:
    """A zero notional read 0.00% and within budget (#607)."""

    def test_the_row_says_why_it_is_not_measured(self) -> None:
        row, section = _row(-30_000.0, notional=0.0)

        assert row.passes is None
        assert row.actual == "not measured"
        assert row.action is not None
        assert NO_NOTIONAL in row.action
        assert row.direction is None
        assert row.reading is None
        assert "Annual carry cost" in section.unmeasured_metrics
        # Never PASS: another row in this fixture is breached, so the
        # section reads FAIL, but this row alone would make it INCOMPLETE.
        assert section.standing is not ComplianceStanding.PASS
        assert not section.all_pass

    @pytest.mark.parametrize("theta", [-30_000.0, 0.0, 30_000.0])
    def test_whatever_the_theta_it_is_never_within_budget(
        self,
        theta: float,
    ) -> None:
        row, _ = _row(theta, notional=0.0)

        assert row.passes is None
