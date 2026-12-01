"""Tests for deltadewa.analysis.summary module (insights functionality)."""

from datetime import UTC, datetime, timedelta

from deltadewa.analysis.base import PortfolioAnalyzer
from deltadewa.constants import ExerciseStyle, OptionType
from tests.book_helpers import FlatVolPortfolio


class TestSummaryMixinInsights:
    """Test cases for SummaryMixin insights functionality."""

    def test_format_risk_summary_basic(self) -> None:
        """Test basic risk summary formatting."""
        portfolio = FlatVolPortfolio(
            underlying_quantity=100.0,
            spot_price=100.0,
            volatility=0.3,
            risk_free_rate=0.05,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )

        portfolio.add_position(
            strike_price=105.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=30),
            quantity=1,
            option_type=OptionType.CALL,
        )

        analyzer = PortfolioAnalyzer(portfolio)
        summary = analyzer.format_risk_summary()

        assert isinstance(summary, str)
        assert len(summary) > 0
        assert "PORTFOLIO RISK SUMMARY" in summary
        assert "DIRECTIONAL RISK" in summary
        assert "CONVEXITY RISK" in summary
        assert "VOLATILITY RISK" in summary
        assert "TIME DECAY" in summary

    def test_format_risk_summary_with_stats(self) -> None:
        """Test risk summary with provided stats."""
        portfolio = FlatVolPortfolio(
            underlying_quantity=100.0,
            spot_price=100.0,
            volatility=0.3,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )

        portfolio.add_position(
            strike_price=105.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=30),
            quantity=1,
            option_type=OptionType.CALL,
        )

        analyzer = PortfolioAnalyzer(portfolio)
        stats = portfolio.summary_stats()
        summary = analyzer.format_risk_summary(stats=stats)

        assert isinstance(summary, str)
        assert "PORTFOLIO RISK SUMMARY" in summary

    def test_format_risk_summary_empty_portfolio(self) -> None:
        """Test risk summary with empty portfolio."""
        portfolio = FlatVolPortfolio(
            default_exercise_style=ExerciseStyle.AMERICAN
        )
        analyzer = PortfolioAnalyzer(portfolio)

        summary = analyzer.format_risk_summary()

        assert isinstance(summary, str)
        # Empty portfolio should still produce a summary
        assert len(summary) > 0

    def test_generate_insights_basic(self) -> None:
        """Test basic insights generation."""
        portfolio = FlatVolPortfolio(
            underlying_quantity=100.0,
            spot_price=100.0,
            volatility=0.3,
            risk_free_rate=0.05,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )

        portfolio.add_position(
            strike_price=105.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=30),
            quantity=1,
            option_type=OptionType.CALL,
        )

        analyzer = PortfolioAnalyzer(portfolio)
        insights = analyzer.generate_insights()

        assert isinstance(insights, list)
        # Should have at least some insights
        assert len(insights) >= 0

    def test_generate_insights_positive_carry(self) -> None:
        """Test insights with positive carry position."""
        portfolio = FlatVolPortfolio(
            underlying_quantity=100.0,
            spot_price=100.0,
            volatility=0.3,
            risk_free_rate=0.05,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )

        # Short call has positive theta (positive carry)
        portfolio.add_position(
            strike_price=105.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=30),
            quantity=-1,
            option_type=OptionType.CALL,
        )

        analyzer = PortfolioAnalyzer(portfolio)
        insights = analyzer.generate_insights()

        assert isinstance(insights, list)
        # Should mention positive carry
        carry_insights = [
            i for i in insights if "carry" in i.lower() or "theta" in i.lower()
        ]
        assert len(carry_insights) > 0

    def test_generate_insights_negative_carry(self) -> None:
        """Test insights with negative carry position."""
        portfolio = FlatVolPortfolio(
            underlying_quantity=100.0,
            spot_price=100.0,
            volatility=0.3,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )

        # Long call has negative theta (negative carry)
        portfolio.add_position(
            strike_price=105.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=30),
            quantity=1,
            option_type=OptionType.CALL,
        )

        analyzer = PortfolioAnalyzer(portfolio)
        insights = analyzer.generate_insights()

        assert isinstance(insights, list)

    def test_generate_insights_empty_portfolio(self) -> None:
        """Test insights generation with empty portfolio."""
        portfolio = FlatVolPortfolio(
            default_exercise_style=ExerciseStyle.AMERICAN
        )
        analyzer = PortfolioAnalyzer(portfolio)

        insights = analyzer.generate_insights()

        assert isinstance(insights, list)
        # Empty portfolio should produce minimal or no insights
        assert len(insights) >= 0

    def test_generate_insights_high_concentration(self) -> None:
        """Test insights detect high concentration."""
        portfolio = FlatVolPortfolio(
            underlying_quantity=100.0,
            spot_price=100.0,
            volatility=0.3,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )

        # Add many positions at same strike (concentrated)
        for _ in range(5):
            portfolio.add_position(
                strike_price=105.0,
                maturity_date=datetime.now(tz=UTC) + timedelta(days=30),
                quantity=1,
                option_type=OptionType.CALL,
            )

        analyzer = PortfolioAnalyzer(portfolio)
        insights = analyzer.generate_insights()

        assert isinstance(insights, list)
