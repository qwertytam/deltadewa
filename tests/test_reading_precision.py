"""A reading is never printed on the other side of the edge it failed (#493).

One test per site the issue and its later comment name, each with a reading a
hair off the edge. Invented figures throughout.
"""

from __future__ import annotations

import pytest

from deltadewa.analysis.carry import display_carry
from deltadewa.analysis.convexity_band import display_matching
from deltadewa.analysis.hedge_triggers import (
    TriggerStatus,
    rally_reason,
)
from tests.ips_sections import hedge_thresholds


class TestCarryAgainstItsBudget:
    def test_a_hair_over_does_not_print_as_the_budget(self) -> None:
        assert display_carry(1.5004, 1.5, of=None) == "1.5004%"

    def test_at_the_budget_is_met_and_prints_so(self) -> None:
        assert display_carry(1.5, 1.5, of=None) == "1.50%"

    def test_a_hair_under_may_print_equal(self) -> None:
        """Equal to the ceiling is inside it, so rounding up is harmless."""
        assert display_carry(1.4999, 1.5, of=None) == "1.50%"


class TestARallyAgainstItsBands:
    def test_just_under_a_band_does_not_print_on_it(self) -> None:
        shown = display_matching(4.97, lambda v: v >= 5.0, signed=True)

        assert shown == "+4.97"


class TestTheBookLevelRally:
    """The comment on #493: the review band is named where it is shown."""

    def test_a_leg_in_the_review_band_is_named_as_such(self) -> None:
        reason = rally_reason((12.0, "PUT 4,000"), hedge_thresholds())

        assert reason.status is TriggerStatus.MONITOR
        assert "in the 10-15% review band" in reason.reason

    @pytest.mark.parametrize(
        ("rally", "band"),
        [(17.0, "15% action band"), (22.0, "20% urgent band")],
    )
    def test_the_bands_above_are_named(self, rally: float, band: str) -> None:
        reason = rally_reason((rally, "PUT 4,000"), hedge_thresholds())

        assert reason.status is TriggerStatus.ACTION
        assert band in reason.reason

    def test_under_the_review_band_reads_as_before(self) -> None:
        reason = rally_reason((7.0, "PUT 4,000"), hedge_thresholds())

        assert "past the 5% monitor band" in reason.reason
