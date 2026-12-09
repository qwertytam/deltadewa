"""Tests for deltadewa.analysis.sizing."""

from __future__ import annotations

import datetime
import sys

import pytest

from deltadewa import constants as const
from deltadewa.analysis.crash_repricing import CrashShock
from deltadewa.analysis.drawdown import grade_crash_loss
from deltadewa.analysis.sizing import (
    HedgeSizingResult,
    UnitSizingResult,
    beta_adjusted_notional,
    required_crash_offset,
    size_from_unit,
    size_hedge,
    sizing_basis,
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
    IpsSizing,
    IpsTriggers,
)
from deltadewa.portfolio.core import OptionPortfolio
from tests.book_helpers import FlatVolPortfolio
from tests.ips_sections import policy_sections

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_ips(
    *,
    annual_carry_pct: float = 2.0,
    crash_scenario_pct: float = -25.0,
    max_tolerance_pct: float = 20.0,
    target_min_pct: float = 5.0,
    target_max_pct: float = 30.0,
    portfolio_beta: float = 1.0,
    skew_steepening: float = 0.0,
    skew_reference_delta: float = 0.10,
) -> IpsConfig:
    return IpsConfig(
        program=IpsProgram(name="Test", instrument="SPX"),
        pricing=IpsPricing(exercise_style=ExerciseStyle.EUROPEAN),
        budget=IpsBudget(annual_carry_pct=annual_carry_pct),
        convexity=IpsConvexity(
            crash_scenario_pct=crash_scenario_pct,
            target_min_pct=target_min_pct,
            target_max_pct=target_max_pct,
            skew_steepening=skew_steepening,
            skew_reference_delta=skew_reference_delta,
            cliff_threshold_days=180,
            cliff_review_days=90,
            cliff_urgent_days=30,
            crash_vol_shock=0.15,
            crash_floor_reported=True,
            efficiency_min_ratio=3.0,
            efficiency_max_ratio=6.0,
        ),
        drawdown=IpsDrawdown(max_tolerance_pct=max_tolerance_pct),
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
            schedule=(IpsMonetizationStep(gain_pct=50.0, sell_pct=25.0),),
        ),
        **policy_sections(sizing=IpsSizing(portfolio_beta=portfolio_beta)),
    )


def _make_spx_portfolio(
    *,
    spot: float = 5000.0,
    qty: float = 100.0,
    vol: float = 0.20,
    rate: float = 0.04,
    div: float = 0.015,
    exercise_style: ExerciseStyle = ExerciseStyle.EUROPEAN,
) -> OptionPortfolio:
    return FlatVolPortfolio(
        spot_price=spot,
        underlying_quantity=qty,
        volatility=vol,
        risk_free_rate=rate,
        dividend_yield=div,
        default_exercise_style=exercise_style,
    )


# ---------------------------------------------------------------------------
# required_crash_offset
# ---------------------------------------------------------------------------


class TestRequiredCrashOffset:
    """Tests for required_crash_offset."""

    def test_hand_computed_case(self) -> None:
        """25% crash, 20% tolerance → offset = 5% of notional."""
        result = required_crash_offset(
            1_000_000.0, -25.0, 20.0, portfolio_beta=1.0
        )
        assert result == pytest.approx(50_000.0)

    def test_floor_at_zero_crash_less_than_tolerance(self) -> None:
        """Crash smaller than tolerance → no offset required."""
        result = required_crash_offset(
            1_000_000.0, -10.0, 20.0, portfolio_beta=1.0
        )
        assert result == pytest.approx(0.0)

    def test_floor_at_zero_exact_boundary(self) -> None:
        """Crash exactly equals tolerance → offset is zero."""
        result = required_crash_offset(
            1_000_000.0, -20.0, 20.0, portfolio_beta=1.0
        )
        assert result == pytest.approx(0.0)

    def test_zero_notional(self) -> None:
        """Zero book notional → zero offset regardless of crash."""
        assert required_crash_offset(
            0.0, -30.0, 10.0, portfolio_beta=1.0
        ) == pytest.approx(0.0, rel=1e-4)

    def test_beta_scales_the_loss_but_not_the_tolerance(self) -> None:
        """Invented book: 10,000,000, crash -25%, tolerance 15%, beta 1.2.

        The underlying loses 30% of the book; the tolerance is 15% of the
        book's actual value, so 15% of it, 1,500,000, must be offset (#582).
        """
        result = required_crash_offset(
            10_000_000.0, -25.0, 15.0, portfolio_beta=1.2
        )

        assert result == pytest.approx(1_500_000.0)

    def test_a_low_beta_can_need_no_hedge(self) -> None:
        """Beta 0.8: the underlying loses 20%, inside a 20% tolerance."""
        result = required_crash_offset(
            1_000_000.0, -25.0, 20.0, portfolio_beta=0.8
        )

        assert result == pytest.approx(0.0)

    def test_negative_notional_treated_as_zero(self) -> None:
        """Negative notional (invalid) → zero offset (defensive guard)."""
        assert required_crash_offset(
            -500_000.0, -25.0, 20.0, portfolio_beta=1.0
        ) == pytest.approx(0.0, rel=1e-4)


# ---------------------------------------------------------------------------
# size_from_unit
# ---------------------------------------------------------------------------


class TestSizeFromUnit:
    """Tests for size_from_unit."""

    def test_returns_unit_sizing_result(self) -> None:
        """size_from_unit returns a UnitSizingResult instance."""
        result = size_from_unit(
            required_offset=200_000.0,
            per_contract_payoff=2_500.0,
            per_contract_carry=3_000.0,
            carry_budget=500_000.0,
        )
        assert isinstance(result, UnitSizingResult)

    def test_within_budget(self) -> None:
        """Standard case: 80 contracts, carry within budget."""
        r = size_from_unit(
            required_offset=200_000.0,
            per_contract_payoff=2_500.0,
            per_contract_carry=3_000.0,
            carry_budget=500_000.0,
        )
        assert r.contracts_needed == 80  # ceil(200_000 / 2_500)
        assert r.implied_annual_carry == pytest.approx(240_000.0)
        assert r.within_budget is True
        assert r.carry_headroom == pytest.approx(260_000.0)
        assert r.max_affordable_contracts == 166  # floor(500_000 / 3_000)

    def test_over_budget(self) -> None:
        """Large required offset pushes implied carry above budget."""
        r = size_from_unit(
            required_offset=1_000_000.0,
            per_contract_payoff=2_500.0,
            per_contract_carry=3_000.0,
            carry_budget=100_000.0,
        )
        assert r.contracts_needed == 400  # ceil(1_000_000 / 2_500)
        assert r.implied_annual_carry == pytest.approx(1_200_000.0)
        assert r.within_budget is False
        assert r.carry_headroom == pytest.approx(-1_100_000.0)
        assert r.max_affordable_contracts == 33  # floor(100_000 / 3_000)

    def test_zero_payoff_guard(self) -> None:
        """Zero payoff → contracts_needed is 0, no ZeroDivisionError."""
        r = size_from_unit(
            required_offset=100_000.0,
            per_contract_payoff=0.0,
            per_contract_carry=3_000.0,
            carry_budget=500_000.0,
        )
        assert r.contracts_needed == 0
        assert r.implied_annual_carry == pytest.approx(0.0)
        assert r.within_budget is True
        assert r.carry_headroom == pytest.approx(500_000.0)

    def test_zero_carry_guard(self) -> None:
        """Zero carry → max_affordable_contracts is sys.maxsize."""
        r = size_from_unit(
            required_offset=100_000.0,
            per_contract_payoff=2_500.0,
            per_contract_carry=0.0,
            carry_budget=500_000.0,
        )
        assert r.max_affordable_contracts == sys.maxsize

    def test_exact_offset_no_rounding(self) -> None:
        """Required offset exactly divisible by payoff → no rounding up."""
        r = size_from_unit(
            required_offset=250_000.0,
            per_contract_payoff=2_500.0,
            per_contract_carry=3_000.0,
            carry_budget=1_000_000.0,
        )
        assert r.contracts_needed == 100  # exact, no ceil effect


# ---------------------------------------------------------------------------
# size_hedge integration
# ---------------------------------------------------------------------------


class TestSizeHedge:
    """Integration tests for size_hedge — prices a real OptionValuation."""

    def test_returns_hedgesizingresult(self) -> None:
        """size_hedge returns HedgeSizingResult with correct types."""
        portfolio = _make_spx_portfolio()
        ips = _make_ips()
        result = size_hedge(
            portfolio,
            ips,
            candidate_pct_otm=5.0,
            candidate_maturity_years=0.25,
        )
        assert isinstance(result, HedgeSizingResult)
        assert isinstance(result.contracts_needed, int)

    def test_book_notional_math(self) -> None:
        """book_notional == abs(underlying_quantity) * spot_price."""
        portfolio = _make_spx_portfolio(spot=5000.0, qty=100.0)
        result = size_hedge(
            portfolio,
            _make_ips(),
            candidate_pct_otm=5.0,
            candidate_maturity_years=0.25,
        )
        assert result.book_notional == pytest.approx(500_000.0)

    def test_carry_budget_math(self) -> None:
        """carry_budget == annual_carry_pct / 100 * book_notional."""
        portfolio = _make_spx_portfolio(spot=5000.0, qty=100.0)
        ips = _make_ips(annual_carry_pct=2.0)
        result = size_hedge(
            portfolio,
            ips,
            candidate_pct_otm=5.0,
            candidate_maturity_years=0.25,
        )
        assert result.carry_budget == pytest.approx(10_000.0)

    def test_per_contract_intrinsic_floor(self) -> None:
        """per_contract_intrinsic_floor matches hand-computed intrinsic * 100.

        spot=5000, 5% OTM → strike=4750; crash=-25% → crash_spot=3750;
        intrinsic = 4750 - 3750 = 1000; per contract = 1000 * 100 = 100_000.
        The repriced payoff is surfaced as a separate positive dollar value.
        """
        portfolio = _make_spx_portfolio(spot=5000.0)
        ips = _make_ips(crash_scenario_pct=-25.0)
        result = size_hedge(
            portfolio,
            ips,
            candidate_pct_otm=5.0,
            candidate_maturity_years=0.25,
        )
        assert result.per_contract_intrinsic_floor == pytest.approx(100_000.0)
        assert result.per_contract_payoff > 0.0

    def test_per_contract_carry_positive(self) -> None:
        """per_contract_carry is a positive dollar cost."""
        portfolio = _make_spx_portfolio()
        result = size_hedge(
            portfolio,
            _make_ips(),
            candidate_pct_otm=5.0,
            candidate_maturity_years=0.25,
        )
        assert result.per_contract_carry > 0.0

    def test_european_exercise_style_used(self) -> None:
        """Candidate uses portfolio.default_exercise_style without error."""
        portfolio = _make_spx_portfolio(exercise_style=ExerciseStyle.EUROPEAN)
        result = size_hedge(
            portfolio,
            _make_ips(),
            candidate_pct_otm=5.0,
            candidate_maturity_years=0.25,
        )
        assert result.per_contract_carry > 0.0

    def test_convexity_in_band(self) -> None:
        """Achieved convexity inside IPS band → meets_convexity_target True.

        spot=5000, qty=100 → notional=500_000; crash=-25%, tol=20% →
        required_offset=25_000; strike=4750 → repriced payoff ≈ 100_000/
        contract; 1 contract → convexity ≈ 20%, inside the [5, 30] band.
        """
        portfolio = _make_spx_portfolio(spot=5000.0, qty=100.0)
        ips = _make_ips(
            crash_scenario_pct=-25.0,
            max_tolerance_pct=20.0,
            target_min_pct=5.0,
            target_max_pct=30.0,
        )
        result = size_hedge(
            portfolio,
            ips,
            candidate_pct_otm=5.0,
            candidate_maturity_years=0.25,
        )
        # Achieved convexity lands inside the IPS band → target met.
        assert 5.0 <= result.achieved_convexity_pct <= 30.0
        assert result.meets_convexity_target is True

    def test_convexity_out_of_band_above(self) -> None:
        """Achieved convexity above target_max → meets_convexity_target False.

        crash=-50%, tol=5% → required_offset=225_000; strike=4750,
        crash_spot=2500 → payoff=225_000/contract; 1 contract → convexity
        =45% > target_max=30%.
        """
        portfolio = _make_spx_portfolio(spot=5000.0, qty=100.0)
        ips = _make_ips(
            crash_scenario_pct=-50.0,
            max_tolerance_pct=5.0,
            target_min_pct=5.0,
            target_max_pct=30.0,
        )
        result = size_hedge(
            portfolio,
            ips,
            candidate_pct_otm=5.0,
            candidate_maturity_years=0.25,
        )
        assert result.achieved_convexity_pct > 30.0
        assert result.meets_convexity_target is False

    def test_zero_notional_portfolio_raises(self) -> None:
        """No underlying position fails loud — never a fabricated result."""
        portfolio = _make_spx_portfolio(qty=0.0)
        with pytest.raises(ValueError, match="underlying position"):
            size_hedge(
                portfolio,
                _make_ips(),
                candidate_pct_otm=5.0,
                candidate_maturity_years=0.25,
            )


# ---------------------------------------------------------------------------
# beta_adjusted_notional
# ---------------------------------------------------------------------------


class TestBetaAdjustedNotional:
    """The pure beta-adjusted-notional helper.

    Handbook `Beta-Adjusted Hedge Sizing
    <https://qwertytam.github.io/deltadewa-handbook/part-7/beta-adjusted-hedge-sizing/>`_.
    """

    def test_beta_one_is_identity(self) -> None:
        """Beta 1.0 leaves the book notional unchanged."""
        assert beta_adjusted_notional(500_000.0, 1.0) == pytest.approx(
            500_000.0,
        )

    def test_beta_below_one_sizes_down(self) -> None:
        """Beta 0.85 sizes the hedge notional down to 85% of book."""
        assert beta_adjusted_notional(500_000.0, 0.85) == pytest.approx(
            425_000.0,
        )

    def test_beta_above_one_sizes_up(self) -> None:
        """Beta 1.3 sizes the hedge notional up to 130% of book."""
        assert beta_adjusted_notional(500_000.0, 1.3) == pytest.approx(
            650_000.0,
        )


# ---------------------------------------------------------------------------
# Beta-adjusted size_hedge
# ---------------------------------------------------------------------------


class TestBetaAdjustedSizing:
    """size_hedge sizes against book_notional * portfolio_beta."""

    def test_beta_one_reproduces_pre_beta_sizing(self) -> None:
        """Beta 1.0: adjusted notional == book; offset unchanged (25_000)."""
        portfolio = _make_spx_portfolio(spot=5000.0, qty=100.0)
        result = size_hedge(
            portfolio,
            _make_ips(
                crash_scenario_pct=-25.0,
                max_tolerance_pct=20.0,
                portfolio_beta=1.0,
            ),
            candidate_pct_otm=5.0,
            candidate_maturity_years=0.25,
        )
        assert result.portfolio_beta == pytest.approx(1.0)
        assert result.beta_adjusted_notional == pytest.approx(500_000.0)
        # 500_000 * (25 - 20) / 100 — the pre-beta offset, unchanged.
        assert result.required_crash_offset == pytest.approx(25_000.0)

    def test_beta_scales_the_loss_and_the_notional_not_the_tolerance(
        self,
    ) -> None:
        """Beta 2.0 doubles the beta-adjusted notional; the offset is the
        net-loss row's: book * (beta * crash - tolerance) (#582)."""
        portfolio = _make_spx_portfolio(spot=5000.0, qty=10_000.0)
        base = size_hedge(
            portfolio,
            _make_ips(portfolio_beta=1.0),
            candidate_pct_otm=5.0,
            candidate_maturity_years=0.25,
        )
        scaled = size_hedge(
            portfolio,
            _make_ips(portfolio_beta=2.0),
            candidate_pct_otm=5.0,
            candidate_maturity_years=0.25,
        )
        book = 10_000.0 * 5000.0
        assert scaled.beta_adjusted_notional == pytest.approx(
            2.0 * base.beta_adjusted_notional,
        )
        assert base.required_crash_offset == pytest.approx(book * 0.05)
        assert scaled.required_crash_offset == pytest.approx(book * 0.30)
        assert scaled.contracts_needed > base.contracts_needed

    @pytest.mark.parametrize("beta", [0.9, 1.0, 1.2, 1.5])
    def test_sizing_asks_for_the_gain_the_net_loss_row_needs(
        self,
        beta: float,
    ) -> None:
        """At any beta, the offset is the gain that brings the row to its limit.

        The row grades ``beta * underlying loss - hedge gain <= tolerance *
        book``; with no hedge held, the gain it needs is the excess of the
        unhedged loss over the tolerance, which is sizing's required offset.
        """
        portfolio = _make_spx_portfolio(spot=5000.0, qty=2_000.0)
        ips = _make_ips(portfolio_beta=beta, max_tolerance_pct=15.0)
        basis = sizing_basis(portfolio, ips, purpose="test")

        unhedged = grade_crash_loss(portfolio, ips)

        assert unhedged.loss_pct is not None
        needed = (unhedged.loss_pct - 15.0) / 100.0 * basis.book_notional
        assert basis.required_crash_offset == pytest.approx(max(needed, 0.0))

    def test_carry_budget_not_beta_adjusted(self) -> None:
        """Carry budget stays on the true book value, independent of beta."""
        portfolio = _make_spx_portfolio(spot=5000.0, qty=100.0)
        base = size_hedge(
            portfolio,
            _make_ips(portfolio_beta=1.0),
            candidate_pct_otm=5.0,
            candidate_maturity_years=0.25,
        )
        scaled = size_hedge(
            portfolio,
            _make_ips(portfolio_beta=1.5),
            candidate_pct_otm=5.0,
            candidate_maturity_years=0.25,
        )
        assert scaled.carry_budget == pytest.approx(base.carry_budget)

    def test_beta_single_sourced_from_ips(self) -> None:
        """The beta used is exactly ips_config.sizing.portfolio_beta."""
        portfolio = _make_spx_portfolio(spot=5000.0, qty=100.0)
        ips = _make_ips(portfolio_beta=1.3)
        result = size_hedge(
            portfolio,
            ips,
            candidate_pct_otm=5.0,
            candidate_maturity_years=0.25,
        )
        assert result.portfolio_beta == pytest.approx(1.3)
        assert result.beta_adjusted_notional == pytest.approx(
            result.book_notional * ips.sizing.portfolio_beta,
        )

    def test_sizing_payoff_agrees_with_gauge_at_equal_depth(self) -> None:
        """size_hedge per-contract payoff equals the book gauge at equal depth.

        The M1.7 acceptance criterion: a candidate sized by the workbench and a
        held leg priced by the book gauge run through one skew function, so at
        the same strike/tenor their per-contract crash value is identical — the
        workbench can no longer under-state payoffs relative to the gauge.
        """
        from deltadewa.analysis.crash_repricing import crash_hedge_value

        portfolio = _make_spx_portfolio(spot=5000.0, qty=100.0)
        ips = _make_ips(skew_steepening=0.10, crash_scenario_pct=-25.0)
        pct_otm = 30.0
        maturity_years = 1.5

        sized = size_hedge(
            portfolio,
            ips,
            candidate_pct_otm=pct_otm,
            candidate_maturity_years=maturity_years,
        )

        # Book gauge basis: a held leg at the same strike/tenor priced through
        # the same crash_hedge_value with the IPS skew.
        strike = portfolio.spot_price * (1.0 - pct_otm / 100.0)
        maturity_date = portfolio.valuation_date + datetime.timedelta(
            days=round(maturity_years * const.DAYS_PER_YEAR),
        )
        portfolio.add_position(
            strike_price=strike,
            maturity_date=maturity_date,
            quantity=1,
            option_type=OptionType.PUT,
            volatility=portfolio.flat_volatility,
        )
        gauge_per_contract = crash_hedge_value(
            portfolio,
            shock=CrashShock(
                crash_scenario_pct=ips.convexity.crash_scenario_pct,
                crash_vol_shock=ips.convexity.crash_vol_shock,
                skew_steepening=ips.convexity.skew_steepening,
                skew_reference_delta=ips.convexity.skew_reference_delta,
            ),
            positions=[portfolio.positions[0]],
        )
        assert sized.per_contract_payoff == pytest.approx(gauge_per_contract)

    def test_sizing_payoff_follows_the_ips_wing_anchor(self) -> None:
        """Tuning ``skew_reference_delta`` moves the sized payoff (M1.8/M1.9).

        The candidate half of the anchor-propagation guard. Its book twin lives
        in ``test_crash_repricing.py``
        (``TestSkewReferenceDeltaReachesBookSurfaces``); both must move, and by
        the same construction path, or book and workbench drift apart the
        moment anyone tunes the wing. Before the ``CrashShock`` bundle only
        this side responded — which is precisely what made the defect
        invisible at the shipped ``0.10``.

        The candidate sits at **20% OTM, inside the wing**. That matters: the
        M1.7 cap holds the steepening at ``skew_steepening`` for anything
        deeper than the anchor's own wing (~21.6% OTM at 0.10, ~28.3% at 0.05
        for this fixture), so a deep-enough candidate is *correctly*
        anchor-independent and would make this assertion fail for the right
        reason. Only strikes inside the wing carry the anchor's signal.
        """
        portfolio = _make_spx_portfolio(spot=5000.0, qty=100.0)

        def _payoff_at(anchor: float) -> float:
            return size_hedge(
                portfolio,
                _make_ips(
                    skew_steepening=0.10,
                    crash_scenario_pct=-25.0,
                    skew_reference_delta=anchor,
                ),
                candidate_pct_otm=20.0,
                candidate_maturity_years=1.5,
            ).per_contract_payoff

        assert _payoff_at(0.10) != pytest.approx(_payoff_at(0.05), rel=1e-6)

    def test_sizing_payoff_is_anchor_independent_past_the_wing(self) -> None:
        """Past the wing the cap takes over — and that is correct (M1.7 D5).

        The complement of the test above, pinned so the boundary is not
        mistaken for a propagation failure later: beyond the calibrated wing
        the steepening is held flat at ``skew_steepening`` rather than
        extrapolated, so moving the anchor cannot change a deep candidate's
        payoff. Without this, someone re-checking anchor propagation on a
        40%-OTM candidate would read the cap as a regression.
        """
        portfolio = _make_spx_portfolio(spot=5000.0, qty=100.0)

        def _payoff_at(anchor: float) -> float:
            return size_hedge(
                portfolio,
                _make_ips(
                    skew_steepening=0.10,
                    crash_scenario_pct=-25.0,
                    skew_reference_delta=anchor,
                ),
                candidate_pct_otm=40.0,
                candidate_maturity_years=1.5,
            ).per_contract_payoff

        assert _payoff_at(0.10) == pytest.approx(_payoff_at(0.05))

    def test_skew_on_raises_payoff_and_not_more_contracts(self) -> None:
        """Skew-on sizing lifts the payoff and needs no more contracts.

        Turning ``skew_steepening`` on raises the per-contract payoff versus the
        flat bump, so covering the same crash offset needs no more contracts —
        the workbench stops over-hedging relative to the gauge (M1.7).
        """
        portfolio = _make_spx_portfolio(spot=5000.0, qty=100.0)
        kwargs = {
            "candidate_pct_otm": 30.0,
            "candidate_maturity_years": 1.5,
        }
        flat = size_hedge(portfolio, _make_ips(skew_steepening=0.0), **kwargs)
        skewed = size_hedge(
            portfolio,
            _make_ips(skew_steepening=0.10),
            **kwargs,
        )
        assert skewed.per_contract_payoff > flat.per_contract_payoff
        assert skewed.contracts_needed <= flat.contracts_needed
