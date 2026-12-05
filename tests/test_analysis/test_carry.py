"""Tests for deltadewa.analysis.carry module."""

from datetime import UTC, datetime, timedelta

import pytest

from deltadewa.analysis.base import PortfolioAnalyzer
from deltadewa.analysis.carry import carry_trim, carry_vs_budget
from deltadewa.analysis.maturity import DEFAULT_MATURITY_BUCKETS
from deltadewa.constants import ExerciseStyle, OptionType
from tests.book_helpers import FlatVolPortfolio


class TestCarryMixin:
    """Test cases for CarryMixin."""

    def test_calculate_carry_metrics_empty(self) -> None:
        """Test carry metrics on empty portfolio."""
        portfolio = FlatVolPortfolio(
            default_exercise_style=ExerciseStyle.AMERICAN
        )
        analyzer = PortfolioAnalyzer(portfolio)

        metrics = analyzer.calculate_carry_metrics(DEFAULT_MATURITY_BUCKETS)

        assert metrics["total_theta_daily"] == pytest.approx(0.0, abs=1e-9)
        assert metrics["total_theta_weekly"] == pytest.approx(0.0, abs=1e-9)
        assert metrics["total_theta_monthly"] == pytest.approx(0.0, abs=1e-9)
        assert metrics["total_theta_annual"] == pytest.approx(0.0, abs=1e-9)
        assert metrics["is_positive_carry"] is False
        # #305: an empty book has zero theta in every bucket — a real
        # reading, not missing data (matches the vega panel's convention).
        assert set(metrics["theta_by_bucket"]) == set(
            DEFAULT_MATURITY_BUCKETS.labels,
        )
        assert all(
            v == pytest.approx(0.0) for v in metrics["theta_by_bucket"].values()
        )

    def test_calculate_carry_metrics_with_position(self) -> None:
        """Test carry metrics with a position."""
        portfolio = FlatVolPortfolio(
            underlying_quantity=100.0,
            spot_price=100.0,
            volatility=0.3,
            risk_free_rate=0.05,
            default_exercise_style=ExerciseStyle.AMERICAN,
        )

        # Add a short call (should have positive theta)
        portfolio.add_position(
            strike_price=105.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=30),
            quantity=-1,
            option_type=OptionType.CALL,
        )

        analyzer = PortfolioAnalyzer(portfolio)
        metrics = analyzer.calculate_carry_metrics(DEFAULT_MATURITY_BUCKETS)

        # Check structure
        assert "total_theta_daily" in metrics
        assert "total_theta_weekly" in metrics
        assert "total_theta_monthly" in metrics
        assert "total_theta_annual" in metrics
        assert "theta_by_bucket" in metrics
        assert "theta_by_type" in metrics
        assert "covered_call_theta" in metrics
        assert "is_positive_carry" in metrics

        # Short call should have positive theta
        assert metrics["covered_call_theta"] > 0
        assert metrics["is_positive_carry"]

    def test_empty_carry_metrics(self) -> None:
        """Test _empty_carry_metrics returns correct structure."""
        portfolio = FlatVolPortfolio(
            default_exercise_style=ExerciseStyle.AMERICAN
        )
        analyzer = PortfolioAnalyzer(portfolio)

        # pylint: disable=protected-access
        metrics = analyzer._empty_carry_metrics(DEFAULT_MATURITY_BUCKETS)

        assert metrics["total_theta_daily"] == pytest.approx(0.0, abs=1e-9)
        assert metrics["total_theta_weekly"] == pytest.approx(0.0, abs=1e-9)
        assert metrics["total_theta_monthly"] == pytest.approx(0.0, abs=1e-9)
        assert metrics["total_theta_annual"] == pytest.approx(0.0, abs=1e-9)
        assert set(metrics["theta_by_bucket"]) == set(
            DEFAULT_MATURITY_BUCKETS.labels,
        )
        assert not metrics["theta_by_type"]
        assert metrics["covered_call_theta"] == pytest.approx(0.0, abs=1e-9)
        assert metrics["long_call_theta"] == pytest.approx(0.0, abs=1e-9)
        assert metrics["hedge_put_theta"] == pytest.approx(0.0, abs=1e-9)
        assert metrics["short_put_theta"] == pytest.approx(0.0, abs=1e-9)
        assert metrics["net_carry"] == pytest.approx(0.0, abs=1e-9)
        assert set(metrics["carry_efficiency"]) == set(
            DEFAULT_MATURITY_BUCKETS.labels,
        )
        assert metrics["is_positive_carry"] is False

    def test_create_theta_summary_table(self) -> None:
        """Test theta summary table creation."""
        portfolio = FlatVolPortfolio(
            underlying_quantity=100.0,
            spot_price=100.0,
            volatility=0.3,
            default_exercise_style=ExerciseStyle.AMERICAN,
        )

        # Add positions
        portfolio.add_position(
            strike_price=105.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=30),
            quantity=-1,  # Short call
            option_type=OptionType.CALL,
        )

        portfolio.add_position(
            strike_price=95.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=30),
            quantity=1,  # Long put
            option_type=OptionType.PUT,
        )

        analyzer = PortfolioAnalyzer(portfolio)
        summary_table = analyzer.create_theta_summary_table()

        # Check it's a DataFrame
        assert hasattr(summary_table, "index")
        assert hasattr(summary_table, "columns")

        # Check columns exist
        assert "daily" in summary_table.columns
        assert "weekly" in summary_table.columns
        assert "monthly" in summary_table.columns
        assert "annual" in summary_table.columns

        # Check we have at least NET row
        assert "NET" in [idx[0] for idx in summary_table.index]

    def test_create_theta_summary_table_empty(self) -> None:
        """Test theta summary table with empty portfolio."""
        portfolio = FlatVolPortfolio(
            default_exercise_style=ExerciseStyle.AMERICAN
        )
        analyzer = PortfolioAnalyzer(portfolio)

        summary_table = analyzer.create_theta_summary_table()

        # Should still have NET row even when empty
        assert not summary_table.empty
        assert "NET" in [idx[0] for idx in summary_table.index]


class TestCarryVsBudget:
    """Test cases for carry_vs_budget."""

    def test_zero_or_negative_notional_returns_zero_pct(self) -> None:
        """book_notional <= 0 yields 0.0%, never a division error."""
        status = carry_vs_budget(
            theta_annual=-50_000.0,
            book_notional=0.0,
            budget_annual_pct=2.0,
        )

        assert status.carry_pct_of_notional == pytest.approx(0.0)
        assert status.within_budget is True
        assert status.theta_annual == pytest.approx(-50_000.0)

    def test_negative_notional_also_returns_zero_pct(self) -> None:
        """A negative book_notional is treated the same as zero."""
        status = carry_vs_budget(
            theta_annual=-50_000.0,
            book_notional=-1.0,
            budget_annual_pct=2.0,
        )

        assert status.carry_pct_of_notional == pytest.approx(0.0)
        assert status.theta_annual == pytest.approx(-50_000.0)

    def test_boundary_at_exactly_the_budget_is_within_budget(self) -> None:
        """carry_pct_of_notional == budget_annual_pct is within budget (<=)."""
        status = carry_vs_budget(
            theta_annual=-20_000.0,
            book_notional=1_000_000.0,
            budget_annual_pct=2.0,
        )

        assert status.carry_pct_of_notional == pytest.approx(2.0)
        assert status.within_budget is True
        assert status.theta_annual == pytest.approx(-20_000.0)

    def test_over_budget_is_not_within_budget(self) -> None:
        """A carry cost above the IPS budget reports within_budget=False."""
        status = carry_vs_budget(
            theta_annual=-50_000.0,
            book_notional=1_000_000.0,
            budget_annual_pct=2.0,
        )

        assert status.carry_pct_of_notional == pytest.approx(5.0)
        assert status.within_budget is False
        assert status.theta_annual == pytest.approx(-50_000.0)

    def test_theta_sign_is_irrelevant(self) -> None:
        """Positive or negative theta_annual yields the same magnitude."""
        negative = carry_vs_budget(
            theta_annual=-20_000.0,
            book_notional=1_000_000.0,
            budget_annual_pct=2.0,
        )
        positive = carry_vs_budget(
            theta_annual=20_000.0,
            book_notional=1_000_000.0,
            budget_annual_pct=2.0,
        )

        assert negative.carry_pct_of_notional == pytest.approx(
            positive.carry_pct_of_notional,
        )
        assert negative.theta_annual == pytest.approx(-20_000.0)
        assert positive.theta_annual == pytest.approx(20_000.0)


class TestCarryTrim:
    """How much has to go to bring carry inside budget (#556)."""

    def test_the_cut_clears_the_budget(self) -> None:
        # Invented: 1.0% of 10,000,000 is 100,000; theta costs 160,000.
        trim = carry_trim(
            theta_annual=-160_000.0,
            book_notional=10_000_000.0,
            budget_annual_pct=1.0,
        )

        assert trim is not None
        assert trim.over_dollars == pytest.approx(60_000.0)
        assert trim.cut_pct == 38  # 37.5%, rounded up
        left = -160_000.0 * (1 - trim.cut_pct / 100)
        assert carry_vs_budget(
            theta_annual=left,
            book_notional=10_000_000.0,
            budget_annual_pct=1.0,
        ).within_budget

    def test_an_exact_share_is_not_rounded_up_a_point(self) -> None:
        trim = carry_trim(
            theta_annual=-200_000.0,
            book_notional=10_000_000.0,
            budget_annual_pct=1.0,
        )

        assert trim is not None
        assert trim.cut_pct == 50

    @pytest.mark.parametrize(
        ("theta", "notional"),
        [(-90_000.0, 10_000_000.0), (-100_000.0, 10_000_000.0), (-1.0, 0.0)],
    )
    def test_nothing_to_size(self, theta: float, notional: float) -> None:
        assert (
            carry_trim(
                theta_annual=theta,
                book_notional=notional,
                budget_annual_pct=1.0,
            )
            is None
        )

    def test_a_book_earning_theta_is_not_sized(self) -> None:
        trim = carry_trim(
            theta_annual=160_000.0,
            book_notional=10_000_000.0,
            budget_annual_pct=1.0,
        )

        assert trim is not None
        assert trim.cut_pct is None
        assert "not worked out here" in trim.sentence()

    def test_the_sentence_gives_the_size_and_what_it_leaves_open(self) -> None:
        trim = carry_trim(
            theta_annual=-160_000.0,
            book_notional=10_000_000.0,
            budget_annual_pct=1.0,
        )

        assert trim is not None
        said = trim.sentence()
        assert "$60,000 a year less theta" in said
        assert "at least 38% off every option lot, short ones too" in said
        assert "convexity, vega and the net loss is not worked out" in said
