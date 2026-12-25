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
    lots: tuple[tuple[str, int], ...] = (),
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
        lots=lots,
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
        assert row.actual == "earns 3.00% of notional a year, spends nothing"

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


class TestTheDragLineAgreesWithTheRow:
    """§4's drag is the row's own figure, never a minus sign on nothing."""

    def test_a_book_that_earns_has_zero_drag_and_no_minus(self) -> None:
        from deltadewa.reporting.program_report import (
            ReturnFramingSection,
            _drag_text,
        )

        text = _drag_text(ReturnFramingSection(carry_drag_annual_pct=0.0))

        assert text == "0.00% of notional a year"

    def test_no_notional_is_not_measured(self) -> None:
        from deltadewa.analysis.convexity_band import NOT_MEASURED
        from deltadewa.reporting.program_report import (
            ReturnFramingSection,
            _drag_text,
        )

        text = _drag_text(ReturnFramingSection(carry_drag_annual_pct=None))

        assert text == NOT_MEASURED

    def test_a_cost_keeps_its_minus_and_its_basis(self) -> None:
        from deltadewa.reporting.program_report import (
            ReturnFramingSection,
            _drag_text,
        )

        text = _drag_text(ReturnFramingSection(carry_drag_annual_pct=1.15))

        assert text == f"{chr(0x2212)}1.15% of notional a year"


class TestTheRemedyNamesTheLotsItReaches:
    """Act says which lots come down, and by how many contracts (#662)."""

    def test_each_lot_and_its_cut_is_said(self) -> None:
        row, _ = _row(
            -30_000.0,
            lots=(("long put 4,000 1 Jan 2030", 20), ("short put 3,000", 5)),
        )

        assert row.remedy is not None
        assert "That is 14 of 20 contracts in the long put 4,000" in row.remedy
        assert "4 of 5 contracts in the short put 3,000." in row.remedy

    def test_no_lots_says_no_count(self) -> None:
        row, _ = _row(-30_000.0)

        assert row.remedy is not None
        assert "That is" not in row.remedy
