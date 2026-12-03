"""Tests for deltadewa.app.format — pure formatting helpers."""

import pytest

from deltadewa.analysis.convexity_band import (
    ConvexityGrade,
    ConvexityGrading,
)
from deltadewa.analysis.roll_status import (
    MoneynessDrift,
    RollStatusRecord,
    RollVerdict,
    TriggerReason,
    verdict_reason,
)
from deltadewa.app import format as fmt
from deltadewa.app.format import (
    compact_currency,
    currency,
    percent,
    signed_compact_currency,
    signed_currency,
    signed_percent,
)


class TestCurrency:
    """Tests for currency."""

    def test_positive(self) -> None:
        assert currency(1_234_567.0) == "$1,234,567"

    def test_negative(self) -> None:
        assert currency(-1_234.0) == "-$1,234"

    def test_zero(self) -> None:
        assert currency(0.0) == "$0"

    def test_custom_decimals(self) -> None:
        assert currency(1_234.5, decimals=2) == "$1,234.50"


class TestSignedCurrency:
    """Tests for signed_currency."""

    def test_positive(self) -> None:
        assert signed_currency(45_000.0) == "+$45,000"

    def test_negative(self) -> None:
        assert signed_currency(-12_300.0) == "-$12,300"

    def test_zero(self) -> None:
        assert signed_currency(0.0) == "+$0"


class TestPercent:
    """Tests for percent."""

    def test_positive(self) -> None:
        assert percent(12.3) == "12.3%"

    def test_negative(self) -> None:
        assert percent(-4.5) == "-4.5%"

    def test_zero(self) -> None:
        assert percent(0.0) == "0.0%"

    def test_custom_decimals(self) -> None:
        assert percent(12.345, decimals=2) == "12.35%"


class TestSignedPercent:
    """Tests for signed_percent."""

    def test_positive(self) -> None:
        assert signed_percent(12.3) == "+12.3%"

    def test_negative(self) -> None:
        assert signed_percent(-4.5) == "-4.5%"

    def test_zero(self) -> None:
        assert signed_percent(0.0) == "+0.0%"


class TestCompactCurrency:
    """Tests for compact_currency."""

    def test_hundreds_tier(self) -> None:
        assert compact_currency(942.0) == "$942"

    def test_thousands_tier(self) -> None:
        assert compact_currency(45_231.0) == "$45.2K"

    def test_thousands_tier_no_decimal_needed(self) -> None:
        assert compact_currency(823_000.0) == "$823K"

    def test_millions_tier(self) -> None:
        assert compact_currency(5_226_004.0) == "$5.23M"

    def test_billions_tier(self) -> None:
        assert compact_currency(2_360_000_000.0) == "$2.36B"

    def test_rollover_boundary_does_not_use_scientific_notation(self) -> None:
        assert compact_currency(999_500.0) == "$1.00M"

    def test_zero(self) -> None:
        assert compact_currency(0.0) == "$0.00"


class TestSignedCompactCurrency:
    """Tests for signed_compact_currency."""

    def test_positive(self) -> None:
        assert signed_compact_currency(5_226_004.0) == "+$5.23M"

    def test_negative(self) -> None:
        assert signed_compact_currency(-823_000.0) == "-$823K"

    def test_zero(self) -> None:
        assert signed_compact_currency(0.0) == "+$0.00"

    def test_rollover_boundary(self) -> None:
        assert signed_compact_currency(-999_500.0) == "-$1.00M"


def _make_record(
    *,
    verdict: RollVerdict,
    time_verdict: RollVerdict,
    convexity_verdict: RollVerdict,
    rally_verdict: RollVerdict = RollVerdict.HOLD,
) -> RollStatusRecord:
    return RollStatusRecord(
        position=None,  # type: ignore[arg-type]
        moneyness=MoneynessDrift(
            entry_otm_pct=10.0,
            current_otm_pct=8.0,
            drift_pct=-2.0,
        ),
        days_to_maturity=200,
        roll_window_days=30,
        crash_convexity_pct=20.0,
        leg_convexity_contribution_pct=None,
        convexity_target_min_pct=15.0,
        convexity_target_max_pct=25.0,
        convexity=ConvexityGrading(
            value_pct=20.0,
            min_pct=15.0,
            max_pct=25.0,
            shock_pct=-25.0,
            grade=ConvexityGrade.WITHIN,
        ),
        verdict=verdict,
        estimated_roll_up_cost=None,
        time_trigger=TriggerReason(time_verdict, reason="time reason"),
        convexity_trigger=TriggerReason(
            convexity_verdict,
            reason="convexity reason",
        ),
        rally_trigger=TriggerReason(rally_verdict, reason="rally reason"),
    )


class TestRollVerdictReason:
    """Tests for roll_status.verdict_reason, the one source of the sentence."""

    def test_matches_time_trigger(self) -> None:
        record = _make_record(
            verdict=RollVerdict.ROLL,
            time_verdict=RollVerdict.ROLL,
            convexity_verdict=RollVerdict.HOLD,
        )

        assert verdict_reason(record) == "time reason"

    def test_matches_convexity_trigger(self) -> None:
        record = _make_record(
            verdict=RollVerdict.MONITOR,
            time_verdict=RollVerdict.HOLD,
            convexity_verdict=RollVerdict.MONITOR,
        )

        assert verdict_reason(record) == "convexity reason"

    def test_matches_rally_trigger(self) -> None:
        record = _make_record(
            verdict=RollVerdict.ROLL,
            time_verdict=RollVerdict.HOLD,
            convexity_verdict=RollVerdict.HOLD,
            rally_verdict=RollVerdict.ROLL,
        )

        assert verdict_reason(record) == "rally reason"


class TestNegativeAmountsLeadWithTheirSign:
    """#473: "-$5", and never a negative zero."""

    @pytest.mark.parametrize(
        ("value", "decimals", "shown"),
        [
            (-5.0, 0, "-$5"),
            (-0.0, 2, "$0.00"),
            (-0.004, 2, "$0.00"),
            (-0.4, 0, "$0"),
        ],
    )
    def test_currency(self, value: float, decimals: int, shown: str) -> None:
        assert fmt.currency(value, decimals=decimals) == shown

    def test_the_signed_forms_have_no_negative_zero(self) -> None:
        assert fmt.signed_currency(-0.4) == "+$0"
        assert fmt.signed_compact_currency(-0.0001).startswith("+$0")
        assert fmt.compact_currency(-1_500_000.0).startswith("-$1.5")
