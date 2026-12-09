"""Tests for deltadewa.analysis.monetization."""

from __future__ import annotations

import datetime

import pytest

from deltadewa.analysis.market_environment import (
    DataQuality,
    MarketEnvironment,
    RegimeLabel,
)
from deltadewa.analysis.monetization import (
    MonetizationPlan,
    MonetizationStepStatus,
    build_monetization_plan,
    compute_hedge_gain_pct,
)
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.ips_config import (
    IpsBudget,
    IpsConfig,
    IpsConvexity,
    IpsDrawdown,
    IpsMonetization,
    IpsMonetizationStep,
    IpsPricing,
    IpsProgram,
    IpsTriggers,
)
from deltadewa.portfolio.core import OptionPortfolio
from tests.book_helpers import FlatVolPortfolio
from tests.ips_sections import policy_sections

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_SPOT = 5000.0
_MATURITY = datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(
    days=180,
)

# IPS with three-step schedule: +100%→sell 25%, +200%→sell 25%, +400%→sell 25%
_THREE_STEP_IPS = IpsConfig(
    program=IpsProgram(name="Test", instrument="SPX"),
    pricing=IpsPricing(exercise_style=ExerciseStyle.EUROPEAN),
    budget=IpsBudget(annual_carry_pct=2.0),
    convexity=IpsConvexity(
        crash_scenario_pct=-25.0,
        target_min_pct=5.0,
        target_max_pct=30.0,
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
        roll_at_months_remaining=1.0,
        rally_monitor_pct=5.0,
        rally_review_pct=10.0,
        rally_action_pct=15.0,
        rally_urgent_pct=20.0,
        roll_review_buffer=1.5,
        target_delta_ratio_pct=90.0,
        expiry_urgent_days=7,
        expiry_soon_days=21,
        gamma_drift_moderate_pct=2.0,
        gamma_drift_high_pct=5.0,
    ),
    monetization=IpsMonetization(
        schedule=(
            IpsMonetizationStep(gain_pct=100.0, sell_pct=25.0),
            IpsMonetizationStep(gain_pct=200.0, sell_pct=25.0),
            IpsMonetizationStep(gain_pct=400.0, sell_pct=25.0),
        ),
    ),
    **policy_sections(),
)


def _portfolio_with_put(
    *,
    strike: float = 4500.0,
    quantity: int = 1,
    contract_size: int = 100,
) -> OptionPortfolio:
    """Return a European SPX portfolio with one long put position."""
    portfolio = FlatVolPortfolio(
        spot_price=_SPOT,
        underlying_quantity=100.0,
        volatility=0.20,
        risk_free_rate=0.04,
        dividend_yield=0.015,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    portfolio.add_position(
        strike_price=strike,
        maturity_date=_MATURITY,
        quantity=quantity,
        option_type=OptionType.PUT,
        contract_size=contract_size,
        exercise_style=ExerciseStyle.EUROPEAN,
    )
    return portfolio


def _make_market_env(regime: RegimeLabel) -> MarketEnvironment:
    """Return a minimal MarketEnvironment with the given regime label."""
    return MarketEnvironment(
        vix=None,
        regime_band_position_pct=None,
        regime_label=regime,
        skew_index=None,
        skew_percentile=None,
        term_structure=None,
        term_shape=None,
        forward_vol_front_3m=None,
        hedge_cost_verdict=None,
        data_quality=DataQuality.LIVE,
        as_of=datetime.datetime(2026, 7, 24, tzinfo=datetime.UTC),
    )


# ---------------------------------------------------------------------------
# compute_hedge_gain_pct
# ---------------------------------------------------------------------------


class TestComputeHedgeGainPct:
    """Tests for compute_hedge_gain_pct."""

    def test_empty_portfolio_returns_none(self) -> None:
        """Empty portfolio → None, no raise."""
        portfolio = FlatVolPortfolio(
            spot_price=_SPOT,
            underlying_quantity=100.0,
            volatility=0.20,
            risk_free_rate=0.04,
            dividend_yield=0.015,
        )
        assert compute_hedge_gain_pct(portfolio) is None

    def test_no_long_puts_returns_none(self) -> None:
        """A portfolio with only calls (no puts) → None."""
        portfolio = FlatVolPortfolio(
            spot_price=_SPOT,
            underlying_quantity=100.0,
            volatility=0.20,
            risk_free_rate=0.04,
            dividend_yield=0.015,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )
        portfolio.add_position(
            strike_price=5500.0,
            maturity_date=_MATURITY,
            quantity=1,
            option_type=OptionType.CALL,
        )
        portfolio.positions[0].entry_premium = 10.0
        assert compute_hedge_gain_pct(portfolio) is None

    def test_missing_entry_premium_returns_none(self) -> None:
        """Long put with entry_premium=None → None, no raise."""
        portfolio = _portfolio_with_put()
        assert portfolio.positions[0].entry_premium is None
        assert compute_hedge_gain_pct(portfolio) is None

    def test_positive_gain(self) -> None:
        """entry_premium set to price/2.5 → gain ≈ 150%."""
        portfolio = _portfolio_with_put()
        pos = portfolio.positions[0]
        pos.entry_premium = pos.option.price() / 2.5
        gain = compute_hedge_gain_pct(portfolio)
        assert gain is not None
        assert gain == pytest.approx(150.0, rel=1e-6)

    def test_negative_gain(self) -> None:
        """entry_premium set to price/0.6 → gain ≈ -40%."""
        portfolio = _portfolio_with_put()
        pos = portfolio.positions[0]
        pos.entry_premium = pos.option.price() / 0.6
        gain = compute_hedge_gain_pct(portfolio)
        assert gain is not None
        assert gain == pytest.approx(-40.0, rel=1e-6)

    def test_partial_missing_premium_returns_none(self) -> None:
        """Two long puts, one missing entry_premium → None."""
        portfolio = FlatVolPortfolio(
            spot_price=_SPOT,
            underlying_quantity=100.0,
            volatility=0.20,
            risk_free_rate=0.04,
            dividend_yield=0.015,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )
        for strike in (4500.0, 4000.0):
            portfolio.add_position(
                strike_price=strike,
                maturity_date=_MATURITY,
                quantity=1,
                option_type=OptionType.PUT,
                exercise_style=ExerciseStyle.EUROPEAN,
            )
        portfolio.positions[0].entry_premium = 5.0
        # positions[1].entry_premium remains None
        assert compute_hedge_gain_pct(portfolio) is None

    def test_short_put_excluded(self) -> None:
        """Short put (quantity < 0) is not counted; portfolio → None."""
        portfolio = FlatVolPortfolio(
            spot_price=_SPOT,
            underlying_quantity=100.0,
            volatility=0.20,
            risk_free_rate=0.04,
            dividend_yield=0.015,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )
        portfolio.add_position(
            strike_price=4500.0,
            maturity_date=_MATURITY,
            quantity=-1,
            option_type=OptionType.PUT,
            exercise_style=ExerciseStyle.EUROPEAN,
        )
        portfolio.positions[0].entry_premium = 5.0
        assert compute_hedge_gain_pct(portfolio) is None


# ---------------------------------------------------------------------------
# build_monetization_plan — trigger thresholds
# ---------------------------------------------------------------------------


class TestBuildMonetizationPlanTriggers:
    """Step-trigger tests for build_monetization_plan."""

    def test_below_first_threshold_no_steps_triggered(self) -> None:
        """Gain < 100% → all steps untriggered, recommended = 0."""
        portfolio = _portfolio_with_put()
        pos = portfolio.positions[0]
        pos.entry_premium = pos.option.price() / 1.5  # gain ≈ 50%
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert plan.recommended_cumulative_sell_pct == pytest.approx(0.0)
        assert all(not s.triggered for s in plan.steps)
        assert plan.value_to_harvest == pytest.approx(0.0)

    def test_above_first_threshold_only(self) -> None:
        """Gain ≈ 150% → only the +100% step triggered, recommended = 25%."""
        portfolio = _portfolio_with_put()
        pos = portfolio.positions[0]
        pos.entry_premium = pos.option.price() / 2.5  # gain ≈ 150%
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert plan.recommended_cumulative_sell_pct == pytest.approx(25.0)
        triggered = [s for s in plan.steps if s.triggered]
        assert len(triggered) == 1
        assert triggered[0].gain_pct == pytest.approx(100.0)

    def test_above_second_threshold(self) -> None:
        """Gain ≈ 250% → first two steps triggered, recommended = 50%."""
        portfolio = _portfolio_with_put()
        pos = portfolio.positions[0]
        pos.entry_premium = pos.option.price() / 3.5  # gain ≈ 250%
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert plan.recommended_cumulative_sell_pct == pytest.approx(50.0)
        triggered = [s for s in plan.steps if s.triggered]
        assert len(triggered) == 2

    def test_exact_threshold_triggers(self) -> None:
        """Gain == threshold → step is triggered (>= boundary)."""
        portfolio = _portfolio_with_put()
        pos = portfolio.positions[0]
        pos.entry_premium = pos.option.price() / 2.0  # gain exactly 100%
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert plan.steps[0].triggered is True

    def test_step_statuses_mirror_ips_schedule(self) -> None:
        """Steps list matches IPS schedule order and values."""
        portfolio = _portfolio_with_put()
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert len(plan.steps) == 3
        assert plan.steps[0].gain_pct == pytest.approx(100.0)
        assert plan.steps[1].gain_pct == pytest.approx(200.0)
        assert plan.steps[2].gain_pct == pytest.approx(400.0)
        for s in plan.steps:
            assert s.sell_pct == pytest.approx(25.0)


# ---------------------------------------------------------------------------
# build_monetization_plan — value_to_harvest
# ---------------------------------------------------------------------------


class TestValueToHarvest:
    """value_to_harvest arithmetic tests."""

    def test_harvest_equals_recommended_pct_times_mark(self) -> None:
        """value_to_harvest == recommended_sell_pct/100 * hedge mark."""
        portfolio = _portfolio_with_put()
        pos = portfolio.positions[0]
        pos.entry_premium = pos.option.price() / 2.5  # gain ≈ 150%
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        expected_mark = pos.position_value()
        expected_harvest = (
            plan.recommended_cumulative_sell_pct / 100.0 * expected_mark
        )
        assert plan.value_to_harvest == pytest.approx(
            expected_harvest,
            rel=1e-9,
        )

    def test_zero_harvest_when_no_triggers(self) -> None:
        """No steps triggered → value_to_harvest == 0."""
        portfolio = _portfolio_with_put()
        # No entry_premium → gain None → no triggers
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert plan.value_to_harvest == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# build_monetization_plan — per-step cumulative_sell_value (#327)
# ---------------------------------------------------------------------------


class TestCumulativeSellValue:
    """Each step's running-total dollar figure (#327)."""

    def test_last_triggered_step_reconciles_with_value_to_harvest(
        self,
    ) -> None:
        """The last triggered step's cumulative == the summary's harvest."""
        portfolio = _portfolio_with_put()
        pos = portfolio.positions[0]
        # gain ≈ 250%: triggers the 100% and 200% steps, not the 400% one.
        pos.entry_premium = pos.option.price() / 3.5
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)

        triggered_steps = [s for s in plan.steps if s.triggered]
        assert len(triggered_steps) == 2
        assert triggered_steps[-1].cumulative_sell_value == pytest.approx(
            plan.value_to_harvest,
            rel=1e-9,
        )

    def test_running_total_not_marginal(self) -> None:
        """Two triggered 25% steps: the second's total is double the first's,
        not a repeat of the same marginal 25% figure.
        """
        portfolio = _portfolio_with_put()
        pos = portfolio.positions[0]
        pos.entry_premium = pos.option.price() / 3.5  # gain ≈ 250%
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)

        first, second, third = plan.steps
        assert first.triggered
        assert second.triggered
        assert not third.triggered
        assert second.cumulative_sell_value == pytest.approx(
            first.cumulative_sell_value * 2.0,
            rel=1e-9,
        )
        assert third.cumulative_sell_value == pytest.approx(0.0)

    def test_zero_when_gain_unknown(self) -> None:
        """No cost basis → no triggers → every step's total is 0."""
        portfolio = _portfolio_with_put()
        # No entry_premium → gain_basis == "unknown".
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)

        assert plan.gain_basis == "unknown"
        assert all(
            s.cumulative_sell_value == pytest.approx(0.0) for s in plan.steps
        )


# ---------------------------------------------------------------------------
# build_monetization_plan — gain_basis and missing cost basis
# ---------------------------------------------------------------------------


class TestGainBasis:
    """Tests for gain_basis field and graceful degradation."""

    def test_no_long_put_is_its_own_basis_and_reason(self) -> None:
        """An empty book is not a missing entry price (#589)."""
        portfolio = FlatVolPortfolio(
            spot_price=_SPOT,
            underlying_quantity=100.0,
            volatility=0.20,
            risk_free_rate=0.04,
            dividend_yield=0.015,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )

        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)

        assert plan.gain_basis == "no_long_put"
        assert plan.current_gain_pct is None
        assert plan.unevaluated_reason is not None
        assert "no long put" in plan.unevaluated_reason
        assert "entry price" not in plan.unevaluated_reason

    def test_a_short_put_alone_holds_no_long_put(self) -> None:
        portfolio = _portfolio_with_put(quantity=-1)

        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)

        assert plan.gain_basis == "no_long_put"

    def test_a_missing_entry_price_still_says_so(self) -> None:
        plan = build_monetization_plan(_portfolio_with_put(), _THREE_STEP_IPS)

        assert plan.gain_basis == "unknown"
        assert plan.unevaluated_reason is not None
        assert "No entry price is recorded" in plan.unevaluated_reason

    def test_paid_when_all_premiums_known(self) -> None:
        """All positions with entry_premium → gain_basis == 'paid'."""
        portfolio = _portfolio_with_put()
        pos = portfolio.positions[0]
        pos.entry_premium = pos.option.price() / 2.5
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert plan.gain_basis == "paid"

    def test_paid_when_entry_premium_set_via_add_position(self) -> None:
        """entry_premium threaded through add_position() → gain_basis
        'paid' (not just settable by direct attribute assignment)."""
        portfolio = FlatVolPortfolio(
            spot_price=_SPOT,
            underlying_quantity=100.0,
            volatility=0.20,
            risk_free_rate=0.04,
            dividend_yield=0.015,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )
        portfolio.add_position(
            strike_price=4500.0,
            maturity_date=_MATURITY,
            quantity=1,
            option_type=OptionType.PUT,
            contract_size=100,
            exercise_style=ExerciseStyle.EUROPEAN,
            entry_premium=portfolio.spot_price * 0.02,
        )
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert plan.gain_basis == "paid"

    def test_unknown_when_entry_premium_missing(self) -> None:
        """Missing entry_premium → gain_basis == 'unknown', no raise."""
        portfolio = _portfolio_with_put()
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert plan.gain_basis == "unknown"
        assert plan.current_gain_pct is None

    def test_no_long_put_when_no_long_puts(self) -> None:
        """No long puts → gain_basis == 'no_long_put' (#589)."""
        portfolio = FlatVolPortfolio(
            spot_price=_SPOT,
            underlying_quantity=100.0,
            volatility=0.20,
            risk_free_rate=0.04,
            dividend_yield=0.015,
        )
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert plan.gain_basis == "no_long_put"
        assert plan.current_gain_pct is None

    def test_no_triggers_when_gain_unknown(self) -> None:
        """Unknown gain → all steps untriggered regardless of schedule."""
        portfolio = _portfolio_with_put()
        # entry_premium not set → None
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert all(not s.triggered for s in plan.steps)
        assert plan.recommended_cumulative_sell_pct == pytest.approx(0.0)

    def test_empty_portfolio_no_raise(self) -> None:
        """Empty portfolio → MonetizationPlan returned, no exception."""
        portfolio = FlatVolPortfolio(
            spot_price=_SPOT,
            underlying_quantity=100.0,
            volatility=0.20,
            risk_free_rate=0.04,
            dividend_yield=0.015,
        )
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert isinstance(plan, MonetizationPlan)
        assert plan.current_gain_pct is None
        assert plan.gain_basis == "no_long_put"


# ---------------------------------------------------------------------------
# build_monetization_plan — remaining_sell_capacity
# ---------------------------------------------------------------------------


class TestRemainingSellCapacity:
    """Tests for remaining_sell_capacity."""

    def test_full_capacity_when_none_triggered(self) -> None:
        """No triggers → remaining == sum of all steps' sell_pct (75)."""
        portfolio = _portfolio_with_put()
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert plan.remaining_sell_capacity == pytest.approx(75.0)

    def test_reduced_capacity_when_first_triggered(self) -> None:
        """First step triggered → remaining = 50 (steps 2 and 3 unused)."""
        portfolio = _portfolio_with_put()
        pos = portfolio.positions[0]
        pos.entry_premium = pos.option.price() / 2.5  # gain ≈ 150%
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert plan.remaining_sell_capacity == pytest.approx(50.0)


# ---------------------------------------------------------------------------
# build_monetization_plan — vol-spike context
# ---------------------------------------------------------------------------


class TestVolSpikeContext:
    """Tests for vol_spike_context."""

    def test_no_market_env_no_context(self) -> None:
        """market_env=None → vol_spike_context is None."""
        portfolio = _portfolio_with_put()
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert plan.vol_spike_context is None

    def test_high_regime_sets_context(self) -> None:
        """regime_label=HIGH → vol_spike_context is not None."""
        portfolio = _portfolio_with_put()
        env = _make_market_env(RegimeLabel.HIGH)
        plan = build_monetization_plan(
            portfolio,
            _THREE_STEP_IPS,
            market_env=env,
        )
        assert plan.vol_spike_context is not None
        assert "HIGH" in plan.vol_spike_context

    def test_normal_regime_no_context(self) -> None:
        """regime_label=NORMAL → vol_spike_context is None."""
        portfolio = _portfolio_with_put()
        env = _make_market_env(RegimeLabel.NORMAL)
        plan = build_monetization_plan(
            portfolio,
            _THREE_STEP_IPS,
            market_env=env,
        )
        assert plan.vol_spike_context is None

    def test_low_regime_no_context(self) -> None:
        """regime_label=LOW → vol_spike_context is None."""
        portfolio = _portfolio_with_put()
        env = _make_market_env(RegimeLabel.LOW)
        plan = build_monetization_plan(
            portfolio,
            _THREE_STEP_IPS,
            market_env=env,
        )
        assert plan.vol_spike_context is None


# ---------------------------------------------------------------------------
# Return-type contract
# ---------------------------------------------------------------------------


class TestReturnTypes:
    """Verify MonetizationPlan and MonetizationStepStatus types."""

    def test_plan_is_dataclass_instance(self) -> None:
        """build_monetization_plan always returns a MonetizationPlan."""
        portfolio = _portfolio_with_put()
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert isinstance(plan, MonetizationPlan)

    def test_steps_are_step_status_instances(self) -> None:
        """Every element of plan.steps is a MonetizationStepStatus."""
        portfolio = _portfolio_with_put()
        plan = build_monetization_plan(portfolio, _THREE_STEP_IPS)
        assert all(isinstance(s, MonetizationStepStatus) for s in plan.steps)
