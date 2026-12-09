"""Tests for roll_status.verdict_reason."""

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

    def test_never_names_the_convexity_trigger(self) -> None:
        """The convexity trigger grades the book, never a leg's verdict."""
        record = _make_record(
            verdict=RollVerdict.MONITOR,
            time_verdict=RollVerdict.HOLD,
            convexity_verdict=RollVerdict.MONITOR,
            rally_verdict=RollVerdict.MONITOR,
        )

        assert verdict_reason(record) == "rally reason"

    def test_matches_rally_trigger(self) -> None:
        record = _make_record(
            verdict=RollVerdict.ROLL,
            time_verdict=RollVerdict.HOLD,
            convexity_verdict=RollVerdict.HOLD,
            rally_verdict=RollVerdict.ROLL,
        )

        assert verdict_reason(record) == "rally reason"
