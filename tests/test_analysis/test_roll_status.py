"""Tests for deltadewa.analysis.roll_status."""

from datetime import UTC, date, datetime, timedelta

import pytest

from deltadewa.analysis import roll_status
from deltadewa.analysis.convexity_band import (
    ConvexityGrading,
    grade_convexity,
)
from deltadewa.analysis.crash_repricing import CrashShock
from deltadewa.analysis.roll_planner import build_roll_plan
from deltadewa.analysis.roll_status import (
    RollVerdict,
    compute_moneyness_drift,
    estimate_roll_up_cost,
    evaluate_roll_status,
    verdict_reason,
)
from deltadewa.analysis.vocabulary import NO_WORD, leg_word
from deltadewa.clock import days_in_months_before
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.formatters.values import format_date, format_days
from deltadewa.ips_config import (
    IpsBudget,
    IpsConfig,
    IpsConvexity,
    IpsDrawdown,
    IpsMonetization,
    IpsPricing,
    IpsProgram,
    IpsTriggers,
)
from deltadewa.portfolio.core import OptionPortfolio
from deltadewa.portfolio.position import OptionPosition
from deltadewa.portfolio.vol_quote import ChainGapError, VolQuote
from deltadewa.valuation import OptionValuation
from tests.book_helpers import FlatVolPortfolio
from tests.clock_helpers import days_from_today
from tests.ips_sections import policy_sections


def _make_ips_config(
    *,
    roll_at_months_remaining: float = 1.0,
    roll_review_buffer: float = 1.5,
    crash_scenario_pct: float = -25.0,
    target_min_pct: float = 15.0,
    target_max_pct: float = 25.0,
) -> IpsConfig:
    return IpsConfig(
        program=IpsProgram(name="test", instrument="SPX"),
        pricing=IpsPricing(exercise_style=ExerciseStyle.EUROPEAN),
        budget=IpsBudget(annual_carry_pct=2.0),
        convexity=IpsConvexity(
            crash_scenario_pct=crash_scenario_pct,
            target_min_pct=target_min_pct,
            target_max_pct=target_max_pct,
            cliff_threshold_days=180,
            cliff_review_days=90,
            cliff_urgent_days=30,
            crash_vol_shock=0.15,
            skew_steepening=0.0,
            skew_reference_delta=0.10,
            crash_floor_reported=True,
            efficiency_min_ratio=3.0,
            efficiency_max_ratio=6.0,
        ),
        drawdown=IpsDrawdown(max_tolerance_pct=20.0),
        triggers=IpsTriggers(
            delta_ratio_deviation_warn_pct=5.0,
            delta_ratio_deviation_action_pct=10.0,
            roll_at_months_remaining=roll_at_months_remaining,
            rally_monitor_pct=5.0,
            rally_review_pct=10.0,
            rally_action_pct=15.0,
            rally_urgent_pct=20.0,
            roll_review_buffer=roll_review_buffer,
            target_delta_ratio_pct=90.0,
            expiry_urgent_days=7,
            expiry_soon_days=21,
            gamma_drift_moderate_pct=2.0,
            gamma_drift_high_pct=5.0,
        ),
        monetization=IpsMonetization(schedule=()),
        **policy_sections(),
    )


def _make_position(
    option_type: OptionType = OptionType.PUT,
    spot_price: float = 100.0,
    strike_price: float = 90.0,
    days_to_maturity: int = 200,
    quantity: int = 10,
    entry_spot: float | None = 100.0,
    volatility: float = 0.2,
) -> OptionPosition:
    option = OptionValuation(
        spot_price=spot_price,
        strike_price=strike_price,
        maturity_date=datetime.now(tz=UTC) + timedelta(days=days_to_maturity),
        volatility=volatility,
        risk_free_rate=0.04,
        dividend_yield=0.0,
        option_type=option_type,
        exercise_style=ExerciseStyle.EUROPEAN,
    )
    return OptionPosition(
        option=option,
        quantity=quantity,
        exercise_style=ExerciseStyle.EUROPEAN,
        entry_spot=entry_spot,
        entry_date=datetime.now(tz=UTC) - timedelta(days=30),
    )


class TestComputeMoneynessDrift:
    """Tests for compute_moneyness_drift."""

    def test_call_otm_positive_above_strike_unreached(self) -> None:
        """Test a CALL below its strike is OTM (positive %OTM)."""
        position = _make_position(
            option_type=OptionType.CALL,
            strike_price=110.0,
            entry_spot=100.0,
        )

        drift = compute_moneyness_drift(position, current_spot=100.0)

        assert drift.current_otm_pct == pytest.approx(10.0)

    def test_put_otm_positive_below_strike_unreached(self) -> None:
        """Test a PUT above its strike is OTM (positive %OTM)."""
        position = _make_position(
            option_type=OptionType.PUT,
            strike_price=90.0,
            entry_spot=100.0,
        )

        drift = compute_moneyness_drift(position, current_spot=100.0)

        assert drift.current_otm_pct == pytest.approx(10.0)

    def test_drift_pct_is_difference_of_otm(self) -> None:
        """Test drift_pct equals current_otm_pct - entry_otm_pct."""
        position = _make_position(
            option_type=OptionType.PUT,
            strike_price=90.0,
            entry_spot=100.0,
        )

        drift = compute_moneyness_drift(position, current_spot=95.0)

        assert drift.entry_otm_pct is not None
        assert drift.drift_pct is not None
        assert drift.entry_otm_pct == pytest.approx(10.0)
        assert drift.current_otm_pct == pytest.approx((95 - 90) / 95 * 100)
        assert drift.drift_pct == pytest.approx(
            drift.current_otm_pct - drift.entry_otm_pct,
        )
        assert drift.drift_pct < 0  # moved nearer the money

    def test_no_entry_spot_yields_none_entry_and_drift(self) -> None:
        """Test missing entry_spot yields None entry_otm_pct/drift_pct."""
        position = _make_position(entry_spot=None)

        drift = compute_moneyness_drift(position, current_spot=95.0)

        assert drift.entry_otm_pct is None
        assert drift.drift_pct is None
        assert drift.current_otm_pct is not None


class TestEstimateRollUpCost:
    """Tests for estimate_roll_up_cost."""

    def test_same_strike_and_vol_costs_approximately_zero(self) -> None:
        """Test rolling to the same strike/vol costs ~nothing."""
        position = _make_position(option_type=OptionType.PUT, strike_price=90.0)

        cost = estimate_roll_up_cost(
            position,
            new_strike=90.0,
            vol=position.option.volatility,
        )

        assert cost == pytest.approx(0.0, abs=1e-6)

    def test_rolling_put_to_higher_strike_costs_more(self) -> None:
        """Test rolling a long put closer to the money costs more (debit)."""
        position = _make_position(
            option_type=OptionType.PUT,
            strike_price=90.0,
            quantity=10,
        )

        cost = estimate_roll_up_cost(
            position,
            new_strike=98.0,
            vol=position.option.volatility,
        )

        assert cost > 0


def _grading(
    value_pct: float,
    target_min_pct: float,
    target_max_pct: float,
) -> ConvexityGrading:
    """The referee's grading of *value_pct* at the IPS depth."""
    return grade_convexity(
        value_pct,
        IpsConvexity(
            crash_scenario_pct=-25.0,
            target_min_pct=target_min_pct,
            target_max_pct=target_max_pct,
            cliff_threshold_days=180,
            cliff_review_days=90,
            cliff_urgent_days=30,
            crash_vol_shock=0.15,
            skew_steepening=0.0,
            skew_reference_delta=0.10,
            crash_floor_reported=True,
            efficiency_min_ratio=3.0,
            efficiency_max_ratio=6.0,
        ),
        at_shock_pct=-25.0,
    )


class TestTriggerHelpers:
    """Direct tests of the private trigger-verdict helpers."""

    def test_time_trigger_roll_within_window(self) -> None:
        """Test ROLL when days_to_maturity is within the roll window."""
        trigger = roll_status._time_trigger_verdict(
            days_to_maturity=10,
            roll_window_days=30,
            review_buffer=1.5,
        )

        assert trigger.verdict == RollVerdict.ROLL
        assert "10 days to maturity" in trigger.reason
        assert "opens at 30 days" in trigger.reason

    def test_time_trigger_review_within_buffer(self) -> None:
        """Test REVIEW when within the buffered window but not the window."""
        trigger = roll_status._time_trigger_verdict(
            days_to_maturity=40,
            roll_window_days=30,
            review_buffer=1.5,
        )

        assert trigger.verdict == RollVerdict.REVIEW
        assert "40 days to maturity" in trigger.reason
        assert "opens at 30 days" in trigger.reason
        assert "review starts at 45 days" in trigger.reason

    def test_time_trigger_hold_outside_buffer(self) -> None:
        """Test HOLD when well outside the roll window."""
        trigger = roll_status._time_trigger_verdict(
            days_to_maturity=100,
            roll_window_days=30,
            review_buffer=1.5,
        )

        assert trigger.verdict == RollVerdict.HOLD
        assert "100 days to maturity" in trigger.reason
        assert "opens at 30 days" in trigger.reason
        assert "review starts at 45 days" in trigger.reason

    def test_convexity_trigger_roll_below_min(self) -> None:
        """Test ROLL when crash convexity is below the target band."""
        trigger = roll_status._convexity_trigger_verdict(
            _grading(5.0, 15.0, 25.0),
        )

        assert trigger.verdict == RollVerdict.ROLL
        assert "5.0%" in trigger.reason
        assert "15-25%" in trigger.reason

    def test_convexity_trigger_monitor_above_max(self) -> None:
        """Test MONITOR when crash convexity exceeds the target band."""
        trigger = roll_status._convexity_trigger_verdict(
            _grading(40.0, 15.0, 25.0),
        )

        assert trigger.verdict == RollVerdict.MONITOR
        assert "40.0%" in trigger.reason
        assert "15-25%" in trigger.reason

    def test_over_the_band_says_it_asks_no_roll(self) -> None:
        """MONITOR above the band must not read as the breach's answer."""
        above = roll_status._convexity_trigger_verdict(
            _grading(40.0, 15.0, 25.0),
        )
        within = roll_status._convexity_trigger_verdict(
            _grading(20.0, 15.0, 25.0),
        )

        note = "No roll is asked for this: being over the band is a compliance"
        assert note in above.reason
        assert note not in within.reason

    def test_convexity_trigger_hold_within_band(self) -> None:
        """Test HOLD when crash convexity is within the target band."""
        trigger = roll_status._convexity_trigger_verdict(
            _grading(20.0, 15.0, 25.0),
        )

        assert trigger.verdict == RollVerdict.HOLD
        assert "20.0%" in trigger.reason
        assert "15-25%" in trigger.reason


class TestEvaluateRollStatus:
    """Integration tests for evaluate_roll_status."""

    def _portfolio_with(self, position: OptionPosition) -> OptionPortfolio:
        portfolio = FlatVolPortfolio(spot_price=position.option.spot_price)
        portfolio.positions.append(position)
        return portfolio

    def _patch_convexity(
        self,
        monkeypatch: pytest.MonkeyPatch,
        value: float,
    ) -> None:
        def _fake_calculate_crash_convexity_pct(
            self,
            shock: CrashShock,
        ) -> float:
            return value

        monkeypatch.setattr(
            roll_status.PortfolioAnalyzer,
            "calculate_crash_convexity_pct",
            _fake_calculate_crash_convexity_pct,
        )

    def test_hold_when_nothing_triggers(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Test HOLD when time/convexity/rally are all comfortable."""
        self._patch_convexity(monkeypatch, 20.0)
        position = _make_position(
            days_to_maturity=200,
            entry_spot=100.0,
        )
        portfolio = self._portfolio_with(position)
        ips = _make_ips_config(target_min_pct=15.0, target_max_pct=25.0)

        records = evaluate_roll_status(portfolio, ips, current_spot=100.0)

        assert records[0].verdict == RollVerdict.HOLD
        assert records[0].estimated_roll_up_cost is None
        assert records[0].time_trigger.verdict == RollVerdict.HOLD
        assert records[0].convexity_trigger.verdict == RollVerdict.HOLD
        assert records[0].rally_trigger.verdict == RollVerdict.HOLD

    def test_roll_from_time_trigger_alone(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Test ROLL driven purely by an imminent maturity."""
        self._patch_convexity(monkeypatch, 20.0)
        position = _make_position(days_to_maturity=10, entry_spot=100.0)
        portfolio = self._portfolio_with(position)
        ips = _make_ips_config(roll_at_months_remaining=1.0)  # ~30 day window

        records = evaluate_roll_status(portfolio, ips, current_spot=100.0)

        assert records[0].verdict == RollVerdict.ROLL
        assert records[0].estimated_roll_up_cost is not None

    def test_a_strike_the_chain_cannot_price_leaves_the_cost_unmeasured(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """No stand-in: both roll builders carry the reason, not a figure."""
        # The status table re-strikes at the held expiry; the plan moves this
        # time roll out, and says why neither has a figure.
        self._patch_convexity(monkeypatch, 20.0)
        position = _make_position(days_to_maturity=10, entry_spot=100.0)
        portfolio = self._portfolio_with(position)
        ips = _make_ips_config(roll_at_months_remaining=1.0)

        class _Gap:
            session_date = position.option.valuation_date.date()

            def standard_expiries(self) -> tuple[date, ...]:
                return (self.session_date + timedelta(days=548),)

            def vol_for(self, **_kwargs: object) -> VolQuote:
                raise ChainGapError(100.0, position.option.maturity_date.date())

        portfolio.vol_source = _Gap()

        (record,) = evaluate_roll_status(portfolio, ips, current_spot=100.0)
        (planned,) = build_roll_plan(portfolio, ips)

        reason = "the chain has no usable quotes at the new strike"
        assert record.verdict == RollVerdict.ROLL
        assert record.estimated_roll_up_cost is None
        assert record.roll_cost_gap == reason
        assert planned.roll_up_cost is None
        assert planned.time_target is not None
        assert planned.time_target.net_cost is None
        assert planned.time_target.gap == reason

    def test_valuation_date_moves_roll_verdict(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A what-if valuation date, not the wall clock, drives the roll DTE."""
        self._patch_convexity(monkeypatch, 20.0)  # convexity comfortable
        position = _make_position(days_to_maturity=200, entry_spot=100.0)
        ips = _make_ips_config(
            roll_at_months_remaining=1.0
        )  # ~30-day roll window

        # As of today (~200 days out) -> HOLD.
        today_rec = evaluate_roll_status(
            self._portfolio_with(position),
            ips,
            current_spot=100.0,
        )[0]
        assert today_rec.verdict == RollVerdict.HOLD

        # Move the valuation date to 10 days before maturity -> ROLL.
        whatif = self._portfolio_with(position)
        whatif.valuation_date = position.option.maturity_date - timedelta(
            days=10,
        )
        whatif_rec = evaluate_roll_status(whatif, ips, current_spot=100.0)[0]
        assert whatif_rec.days_to_maturity == 10
        assert whatif_rec.verdict == RollVerdict.ROLL

    def test_convexity_below_min_alone_does_not_grade_the_leg(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A shortfall alone is HOLD for the leg; the trigger still reads ROLL.

        The shortfall is the book's, decided once as ON_BREACH (9e.6); it is
        not any leg's verdict.
        """
        self._patch_convexity(monkeypatch, 5.0)
        position = _make_position(days_to_maturity=200, entry_spot=100.0)
        portfolio = self._portfolio_with(position)
        ips = _make_ips_config(target_min_pct=15.0, target_max_pct=25.0)

        records = evaluate_roll_status(portfolio, ips, current_spot=100.0)

        assert records[0].verdict == RollVerdict.HOLD
        assert records[0].convexity_trigger.verdict == RollVerdict.ROLL

    def test_convexity_above_max_alone_does_not_grade_the_leg(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Over-hedged crash convexity alone is HOLD for the leg (9e.6)."""
        self._patch_convexity(monkeypatch, 40.0)
        position = _make_position(days_to_maturity=200, entry_spot=100.0)
        portfolio = self._portfolio_with(position)
        ips = _make_ips_config(target_min_pct=15.0, target_max_pct=25.0)

        records = evaluate_roll_status(portfolio, ips, current_spot=100.0)

        assert records[0].verdict == RollVerdict.HOLD
        assert records[0].convexity_trigger.verdict == RollVerdict.MONITOR

    def test_no_entry_data_does_not_crash(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Test a position with entry_spot=None evaluates without error."""
        self._patch_convexity(monkeypatch, 20.0)
        position = _make_position(entry_spot=None, days_to_maturity=200)
        portfolio = self._portfolio_with(position)
        ips = _make_ips_config()

        records = evaluate_roll_status(portfolio, ips, current_spot=100.0)

        assert records[0].moneyness.entry_otm_pct is None
        assert records[0].verdict == RollVerdict.HOLD
        assert records[0].estimated_roll_up_cost is None


def _expiring_position(
    days_to_maturity: int,
    *,
    strike_price: float = 90.0,
    quantity: int = 10,
    option_type: OptionType = OptionType.PUT,
) -> OptionPosition:
    """Build a leg whose maturity is seeded off the *program* clock.

    ``_make_position`` above seeds from ``datetime.now(tz=UTC)``, which
    disagrees with a portfolio's ``program_trading_date()``-derived
    valuation date for up to four hours a night (#321/#343). Every
    expiry-boundary assertion below turns on the exact day count, so these
    fixtures route through ``tests/clock_helpers`` instead.
    """
    option = OptionValuation(
        spot_price=100.0,
        strike_price=strike_price,
        maturity_date=days_from_today(days_to_maturity),
        volatility=0.2,
        risk_free_rate=0.04,
        dividend_yield=0.0,
        option_type=option_type,
        exercise_style=ExerciseStyle.EUROPEAN,
    )
    return OptionPosition(
        option=option,
        quantity=quantity,
        exercise_style=ExerciseStyle.EUROPEAN,
        entry_spot=100.0,
        entry_date=days_from_today(-30),
    )


def _hedged_portfolio(*positions: OptionPosition) -> OptionPortfolio:
    """A book with an underlying, so convexity ratios are defined."""
    portfolio = FlatVolPortfolio(spot_price=100.0, underlying_quantity=1000)
    portfolio.positions.extend(positions)
    return portfolio


class TestTheTimeTriggerStatesItsRule:
    """#463: the reason says which side of the window, and where both edges are.

    The old reason, "NNNd to maturity, 180d roll window", was one string for
    all three verdicts, so a leg in the review buffer read as though it were
    already past the window. Now the wording depends on the verdict, and
    both numbers come from the IPS.
    """

    def test_each_verdict_states_the_rule_it_was_graded_by(self) -> None:
        def reason(days: int, verdict: RollVerdict) -> str:
            return roll_status.time_trigger_phrase(days, 180.0, 1.5, verdict)

        assert reason(150, RollVerdict.ROLL) == (
            "150 days to maturity \u2014 inside the roll window "
            "(opens at 180 days)"
        )
        assert reason(233, RollVerdict.REVIEW) == (
            "233 days to maturity \u2014 approaching the roll window "
            "(opens at 180 days; review starts at 270 days)"
        )
        assert reason(300, RollVerdict.HOLD) == (
            "300 days to maturity \u2014 not near the roll window "
            "(opens at 180 days; review starts at 270 days)"
        )

    def test_the_review_phrase_is_the_reviews_own_words(self) -> None:
        trigger = roll_status._time_trigger_verdict(233, 180.0, 1.5)

        assert trigger.verdict is RollVerdict.REVIEW
        assert (
            "approaching the roll window (opens at 180 days; "
            "review starts at 270 days)" in trigger.reason
        )

    @pytest.mark.parametrize("days", [150, 233, 300])
    def test_the_old_wording_is_gone(self, days: int) -> None:
        trigger = roll_status._time_trigger_verdict(days, 180.0, 1.5)

        assert ", 180d roll window" not in trigger.reason

    def test_both_edges_come_from_the_ips_not_the_string(self) -> None:
        """4 months x 1.25: neither number is in the source."""
        ips = _make_ips_config(
            roll_at_months_remaining=4.0,
            roll_review_buffer=1.25,
        )
        position = _make_position(days_to_maturity=135)
        portfolio = _hedged_portfolio(position)
        # Four calendar months before this expiry, whatever the calendar says.
        window = days_in_months_before(
            position.option.maturity_date.date(),
            4.0,
        )

        (record,) = roll_status.evaluate_roll_status(portfolio, ips)

        assert record.time_trigger.verdict is RollVerdict.REVIEW
        assert (
            f"(opens at {format_days(window)}; "
            f"review starts at {format_days(window * 1.25)})"
        ) in record.time_trigger.reason
        assert "180d" not in record.time_trigger.reason
        assert "270d" not in record.time_trigger.reason

    def test_a_non_integral_edge_prints_as_it_is(self) -> None:
        """283.5d is where the trigger really stops: never rounded to 284d."""
        phrase = roll_status.time_trigger_phrase(
            260,
            189.0,
            1.5,
            RollVerdict.REVIEW,
        )

        assert "review starts at 283.5 days" in phrase
        assert roll_status._time_trigger_verdict(283, 189.0, 1.5).verdict is (
            RollVerdict.REVIEW
        )
        assert roll_status._time_trigger_verdict(284, 189.0, 1.5).verdict is (
            RollVerdict.HOLD
        )

    @pytest.mark.parametrize(
        ("days", "expected"),
        [
            (180, RollVerdict.ROLL),
            (181, RollVerdict.REVIEW),
            (270, RollVerdict.REVIEW),
            (271, RollVerdict.HOLD),
        ],
    )
    def test_the_verdict_edges_did_not_move(
        self,
        days: int,
        expected: RollVerdict,
    ) -> None:
        trigger = roll_status._time_trigger_verdict(days, 180.0, 1.5)

        assert trigger.verdict is expected


class TestExpiredLegVerdict:
    """#373: an expired leg is gone, not urgent."""

    def test_expired_leg_reads_expired_not_roll(self) -> None:
        """A leg that expired long ago must not grade as the worst roll."""
        portfolio = _hedged_portfolio(_expiring_position(-435))
        ips = _make_ips_config(roll_at_months_remaining=6.0)

        record = evaluate_roll_status(portfolio, ips, current_spot=100.0)[0]

        assert record.verdict is RollVerdict.EXPIRED
        assert record.days_to_maturity == -435

    def test_expired_reason_says_so_in_words(self) -> None:
        """The sign of the day count must not be the only signal."""
        portfolio = _hedged_portfolio(_expiring_position(-435))
        ips = _make_ips_config()

        record = evaluate_roll_status(portfolio, ips, current_spot=100.0)[0]
        reason = roll_status.verdict_reason(record)

        assert "expired" in reason
        assert "435 days ago" in reason
        assert format_date(record.position.option.maturity_date) in reason

    def test_expired_at_the_boundary_is_expired(self) -> None:
        """``maturity <= valuation_date`` is the boundary (is_expired)."""
        portfolio = _hedged_portfolio(_expiring_position(0))
        ips = _make_ips_config()

        record = evaluate_roll_status(portfolio, ips, current_spot=100.0)[0]

        assert record.verdict is RollVerdict.EXPIRED

    def test_one_day_of_runway_is_still_graded(self) -> None:
        """The guard is on residence, not near-expiry — 1d out still rolls."""
        portfolio = _hedged_portfolio(_expiring_position(1))
        ips = _make_ips_config(roll_at_months_remaining=6.0)

        record = evaluate_roll_status(portfolio, ips, current_spot=100.0)[0]

        assert record.verdict is RollVerdict.ROLL

    def test_expired_leg_runs_no_triggers_and_costs_nothing(self) -> None:
        """Three triggers computed off a negative day count are noise."""
        portfolio = _hedged_portfolio(_expiring_position(-30))
        ips = _make_ips_config()

        record = evaluate_roll_status(portfolio, ips, current_spot=100.0)[0]

        assert record.estimated_roll_up_cost is None
        for trigger in (
            record.time_trigger,
            record.convexity_trigger,
            record.rally_trigger,
        ):
            assert trigger.verdict is RollVerdict.EXPIRED
            assert "expired" in trigger.reason

    def test_expired_leg_keeps_its_moneyness(self) -> None:
        """Strike vs spot is a fact; the table's OTM columns stay populated."""
        portfolio = _hedged_portfolio(_expiring_position(-30))
        ips = _make_ips_config()

        record = evaluate_roll_status(portfolio, ips, current_spot=100.0)[0]

        assert record.moneyness.current_otm_pct == pytest.approx(10.0)
        assert record.moneyness.entry_otm_pct == pytest.approx(10.0)

    def test_expired_is_not_on_the_severity_scale(self) -> None:
        """Structural pin: no severity, so no reduction can rank it."""
        assert RollVerdict.EXPIRED not in roll_status._SEVERITY
        assert RollVerdict.EXPIRED not in roll_status.GRADABLE_VERDICTS
        assert (
            frozenset(
                {
                    RollVerdict.HOLD,
                    RollVerdict.MONITOR,
                    RollVerdict.REVIEW,
                    RollVerdict.ROLL,
                },
            )
            == roll_status.GRADABLE_VERDICTS
        )

    def test_expired_leg_is_reported_never_dropped(self) -> None:
        """Every position gets a record, expired or not."""
        portfolio = _hedged_portfolio(
            _expiring_position(-435),
            _expiring_position(200, strike_price=80.0),
        )
        ips = _make_ips_config()

        records = evaluate_roll_status(portfolio, ips, current_spot=100.0)

        assert len(records) == 2
        assert records[0].verdict is RollVerdict.EXPIRED
        assert records[1].verdict is not RollVerdict.EXPIRED


class TestLegConvexityContribution:
    """#306: the per-tranche number the book-level gate never carried."""

    def test_contributions_sum_to_the_book_figure(self) -> None:
        """Exactly additive — this is what makes the column trustworthy."""
        portfolio = _hedged_portfolio(
            _expiring_position(200, strike_price=90.0),
            _expiring_position(400, strike_price=80.0),
            _expiring_position(
                300,
                strike_price=110.0,
                quantity=-5,
                option_type=OptionType.CALL,
            ),
        )
        ips = _make_ips_config()

        records = evaluate_roll_status(portfolio, ips, current_spot=100.0)
        total = sum(r.leg_convexity_contribution_pct or 0.0 for r in records)

        assert total == pytest.approx(
            records[0].crash_convexity_pct,
            abs=1e-9,
        )

    def test_rows_differ_when_tranches_differ(self) -> None:
        """The defect: one book-level number repeated down every row."""
        portfolio = _hedged_portfolio(
            _expiring_position(200, strike_price=90.0),
            _expiring_position(200, strike_price=70.0),
        )
        ips = _make_ips_config()

        records = evaluate_roll_status(portfolio, ips, current_spot=100.0)
        first, second = (r.leg_convexity_contribution_pct for r in records)

        assert first is not None
        assert second is not None
        assert first != second

    def test_all_identical_tranches_contribute_equally(self) -> None:
        """Degenerate case: identical legs must not be made to differ."""
        portfolio = _hedged_portfolio(
            _expiring_position(200, strike_price=90.0),
            _expiring_position(200, strike_price=90.0),
        )
        ips = _make_ips_config()

        records = evaluate_roll_status(portfolio, ips, current_spot=100.0)

        assert records[0].leg_convexity_contribution_pct == pytest.approx(
            records[1].leg_convexity_contribution_pct,
        )

    def test_single_leg_contributes_the_whole_book_figure(self) -> None:
        """Degenerate case: one leg, so the decomposition is the total."""
        portfolio = _hedged_portfolio(_expiring_position(200))
        ips = _make_ips_config()

        record = evaluate_roll_status(portfolio, ips, current_spot=100.0)[0]

        assert record.leg_convexity_contribution_pct == pytest.approx(
            record.crash_convexity_pct,
            abs=1e-9,
        )

    def test_expired_leg_contributes_none_not_zero(self) -> None:
        """Zero reads as worthless; None reads as never priced."""
        portfolio = _hedged_portfolio(_expiring_position(-30))
        ips = _make_ips_config()

        record = evaluate_roll_status(portfolio, ips, current_spot=100.0)[0]

        assert record.leg_convexity_contribution_pct is None

    def test_no_underlying_yields_none(self) -> None:
        """Degenerate case: the ratio is undefined without a protected book."""
        portfolio = FlatVolPortfolio(spot_price=100.0)
        portfolio.positions.append(_expiring_position(200))
        ips = _make_ips_config()

        record = evaluate_roll_status(portfolio, ips, current_spot=100.0)[0]

        assert record.leg_convexity_contribution_pct is None

    def test_empty_book_yields_no_records(self) -> None:
        """Degenerate case: nothing to decompose."""
        portfolio = FlatVolPortfolio(spot_price=100.0, underlying_quantity=1000)
        ips = _make_ips_config()

        assert evaluate_roll_status(portfolio, ips, current_spot=100.0) == []


class TestRallyTrigger:
    """#297: handbook Rule 2, banded per tranche from its own entry spot."""

    @staticmethod
    def _at_rally(rally_pct: float) -> OptionPortfolio:
        """A 16%-OTM put entered at 100, now priced after *rally_pct*.

        Entry spot is exactly 100, so ``100 + rally_pct`` is the exact
        post-rally spot. ``100 * (1 + rally_pct / 100)`` is not: at 15 it
        yields 114.99999999999999, and the band boundary tests below then
        read 14.999999999999986 and land one band low.
        """
        spot = 100.0 + rally_pct
        option = OptionValuation(
            spot_price=spot,
            strike_price=84.0,
            maturity_date=days_from_today(400),
            volatility=0.2,
            risk_free_rate=0.04,
            dividend_yield=0.0,
            option_type=OptionType.PUT,
            exercise_style=ExerciseStyle.EUROPEAN,
        )
        position = OptionPosition(
            option=option,
            quantity=10,
            exercise_style=ExerciseStyle.EUROPEAN,
            entry_spot=100.0,
            entry_date=days_from_today(-30),
        )
        portfolio = FlatVolPortfolio(
            spot_price=spot,
            underlying_quantity=1000,
        )
        portfolio.positions.append(position)
        return portfolio

    def _trigger(self, rally_pct: float) -> roll_status.TriggerReason:
        portfolio = self._at_rally(rally_pct)
        records = evaluate_roll_status(
            portfolio,
            _make_ips_config(),
            current_spot=portfolio.spot_price,
        )
        return records[0].rally_trigger

    @pytest.mark.parametrize(
        ("rally_pct", "expected", "band"),
        [
            (2.0, RollVerdict.HOLD, "below the 5% monitor band"),
            (7.0, RollVerdict.MONITOR, "monitor band"),
            (12.0, RollVerdict.REVIEW, "review band"),
            (17.0, RollVerdict.ROLL, "action band"),
            (25.0, RollVerdict.ROLL, "urgent band"),
        ],
    )
    def test_the_handbook_bands(
        self,
        rally_pct: float,
        expected: RollVerdict,
        band: str,
    ) -> None:
        """All four named bands plus the quiet region below them."""
        trigger = self._trigger(rally_pct)

        assert trigger.verdict is expected
        assert band in trigger.reason

    def test_action_and_urgent_are_distinguishable_in_the_reason(self) -> None:
        """Both grade ROLL; the handbook's action must not be lost."""
        action = self._trigger(17.0).reason
        urgent = self._trigger(25.0).reason

        assert "roll the ladder closer to spot" in action
        assert "close and re-establish" in urgent

    def test_boundaries_are_inclusive_lower_edges(self) -> None:
        assert self._trigger(5.0).verdict is RollVerdict.MONITOR
        assert self._trigger(10.0).verdict is RollVerdict.REVIEW
        assert self._trigger(15.0).verdict is RollVerdict.ROLL
        assert self._trigger(20.0).verdict is RollVerdict.ROLL

    def test_a_selloff_does_not_fire_the_rally_trigger(self) -> None:
        """The reading is signed; only a rally is a Rule 2 event."""
        assert self._trigger(-15.0).verdict is RollVerdict.HOLD

    def test_no_entry_spot_is_unavailable_not_zero(self) -> None:
        """Degenerate case: the reading cannot be taken."""
        portfolio = _hedged_portfolio(_expiring_position(400))
        portfolio.positions[0].entry_spot = None

        record = evaluate_roll_status(portfolio, _make_ips_config())[0]

        assert record.rally_trigger.verdict is RollVerdict.HOLD
        assert "no entry spot" in record.rally_trigger.reason

    def test_an_expired_leg_runs_no_rally_trigger(self) -> None:
        """Expiry short-circuits every trigger, this one included."""
        portfolio = _hedged_portfolio(_expiring_position(-30))

        record = evaluate_roll_status(portfolio, _make_ips_config())[0]

        assert record.rally_trigger.verdict is RollVerdict.EXPIRED


class TestAWordSaysWhenPartOfItWasNotRead:
    """An unread trigger does not fire, which is not clear (9c.6)."""

    @pytest.mark.parametrize(
        ("entry_spot", "word"),
        [(5000.0, NO_WORD), (None, f"{NO_WORD}, not fully checked")],
        ids=["every trigger read", "no entry spot"],
    )
    def test_the_printed_word(
        self,
        entry_spot: float | None,
        word: str,
    ) -> None:
        ips = _make_ips_config(target_min_pct=0.0, target_max_pct=1_000.0)
        position = _make_position(
            option_type=OptionType.PUT,
            spot_price=5000.0,
            strike_price=4000.0,
            days_to_maturity=400,
            entry_spot=entry_spot,
        )

        (record,) = evaluate_roll_status(_hedged_portfolio(position), ips)

        assert record.verdict is RollVerdict.HOLD, verdict_reason(record)
        assert leg_word(record, None) == word
