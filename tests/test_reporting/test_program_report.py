"""Tests for deltadewa.reporting.program_report."""

import dataclasses
import datetime
from html import escape

import pytest

from deltadewa.analysis.compliance import (
    IpsComplianceRow,
)
from deltadewa.analysis.convexity_band import grade_convexity
from deltadewa.analysis.crash_payoff import (
    CrashConvexityResult,
    CrashScenarioRow,
    PremiumBasis,
    compute_crash_convexity,
)
from deltadewa.analysis.crash_repricing import (
    CrashShock,
    crash_convexity_pct,
    describe_expired_legs,
)
from deltadewa.analysis.drawdown import CrashLossGrading, grade_crash_loss
from deltadewa.analysis.market_environment import (
    DataQuality,
    HedgeCostVerdict,
    MarketEnvironment,
    TermShape,
    VixBand,
)
from deltadewa.analysis.monetization import (
    MonetizationPlan,
    MonetizationStepStatus,
)
from deltadewa.analysis.pricing_resolution import (
    InputOrigin,
    ResolvedInputs,
    ResolvedValue,
)
from deltadewa.analysis.provenance import (
    ProvenanceLedger,
    build_provenance_ledger,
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
from deltadewa.portfolio.book_record import BookRecord
from deltadewa.portfolio.core import OptionPortfolio
from deltadewa.reporting.program_report import (
    CONVEXITY_ROW_LABEL,
    HTML_STYLE,
    MARKET_TIMING_SCOPE,
    MARKET_TIMING_TITLE,
    ProgramReport,
    build_ips_compliance,
    build_program_report,
    build_protection_section,
    expired_legs_caveat,
    render_html,
    render_html_body,
    render_markdown,
)
from tests.book_helpers import FlatVolPortfolio
from tests.ips_sections import REVIEW, policy_sections

# ── Fixtures / helpers ────────────────────────────────────────────────────

_AS_OF = datetime.date(2026, 6, 24)
_IPS_CONVEXITY = IpsConvexity(
    crash_scenario_pct=-25.0,
    target_min_pct=10.0,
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
)


_PASSING_CRASH_LOSS = CrashLossGrading(
    loss_pct=3.0,
    tolerance_pct=5.0,
    shock_pct=_IPS_CONVEXITY.crash_scenario_pct,
    portfolio_beta=1.0,
)


def _make_ips_config(
    annual_carry_pct: float = 2.0,
    schedule_steps: int = 2,
) -> IpsConfig:
    steps = tuple(
        IpsMonetizationStep(gain_pct=float(i + 1) * 100, sell_pct=50.0)
        for i in range(schedule_steps)
    )
    return IpsConfig(
        program=IpsProgram(name="SPX Tail Hedge", instrument="SPX"),
        pricing=IpsPricing(exercise_style=ExerciseStyle.EUROPEAN),
        budget=IpsBudget(annual_carry_pct=annual_carry_pct),
        convexity=_IPS_CONVEXITY,
        drawdown=IpsDrawdown(max_tolerance_pct=5.0),
        triggers=IpsTriggers(
            delta_ratio_deviation_warn_pct=5.0,
            delta_ratio_deviation_action_pct=10.0,
            roll_at_months_remaining=2.0,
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
        monetization=IpsMonetization(schedule=steps),
        **policy_sections(),
    )


def _expired_put_position() -> object:
    """One long put whose maturity is already past the valuation date."""
    portfolio = FlatVolPortfolio(
        spot_price=5_000.0,
        default_exercise_style=ExerciseStyle.EUROPEAN,
        valuation_date=datetime.datetime(2026, 6, 24, tzinfo=datetime.UTC),
    )
    portfolio.add_position(
        strike_price=4_500.0,
        maturity_date=datetime.datetime(2026, 5, 1, tzinfo=datetime.UTC),
        quantity=5,
        option_type=OptionType.PUT,
        # #365: this fixture deliberately wants an already-expired leg.
        reject_expired=False,
    )
    return portfolio.positions[0]


def _make_crash_result(
    *,
    ips_convexity: IpsConvexity | None = _IPS_CONVEXITY,
    payoff_vs_premium: float | None = 8.5,
    convexity_pct: float | None = 15.0,
    premium_paid: float = 10_000.0,
    excluded_expired: tuple = (),
) -> CrashConvexityResult:
    rows = []
    if ips_convexity is not None:
        rows.append(
            CrashScenarioRow(
                shock_pct=ips_convexity.crash_scenario_pct,
                hedge_pnl=premium_paid * (payoff_vs_premium or 0),
                payoff_vs_premium=payoff_vs_premium or 0.0,
                convexity_pct=convexity_pct,
                # The grade is the referee's, derived from the number: a
                # fixture can no longer assert "meets" beside a figure that
                # is out of band (#434).
                convexity=grade_convexity(
                    convexity_pct,
                    ips_convexity,
                    at_shock_pct=ips_convexity.crash_scenario_pct,
                ),
                intrinsic_floor=premium_paid * (payoff_vs_premium or 0) * 0.2,
            ),
        )
    return CrashConvexityResult(
        curve=[],
        scenario_rows=rows,
        payoff_vs_premium=payoff_vs_premium,
        premium_paid=premium_paid,
        premium_basis=PremiumBasis.PAID,
        ips_convexity=ips_convexity,
        excluded_expired=excluded_expired,
    )


_ENV_AS_OF = datetime.datetime(2026, 7, 24, tzinfo=datetime.UTC)


def _make_market_env(
    data_quality: DataQuality = DataQuality.LIVE,
) -> MarketEnvironment:
    if data_quality is DataQuality.UNAVAILABLE:
        return MarketEnvironment(
            vix=None,
            regime_band_position_pct=None,
            regime_label=None,
            skew_index=None,
            skew_percentile=None,
            term_structure=None,
            term_shape=None,
            forward_vol_front_3m=None,
            hedge_cost_verdict=None,
            data_quality=DataQuality.UNAVAILABLE,
            as_of=None,
        )
    return MarketEnvironment(
        vix=18.0,
        regime_band_position_pct=30.0,
        regime_label=VixBand.INSIDE,
        skew_index=130.0,
        skew_percentile=0.45,
        term_structure={
            "VIX": 18.0,
            "VIX3M": 19.0,
            "VIX6M": 20.0,
            "VIX1Y": 21.0,
        },
        term_shape=TermShape.CONTANGO,
        forward_vol_front_3m=20.0,
        hedge_cost_verdict=HedgeCostVerdict.FAIR,
        data_quality=data_quality,
        as_of=_ENV_AS_OF,
    )


def _make_carry_metrics(theta_annual: float = -8_000.0) -> dict:
    return {"total_theta_annual": theta_annual}


def _make_portfolio(
    underlying_quantity: float = 100.0,
    spot_price: float = 5_000.0,
) -> OptionPortfolio:
    return FlatVolPortfolio(
        underlying_quantity=underlying_quantity,
        spot_price=spot_price,
    )


#: The close the report's book is priced from: the day before the report.
_PRICED_SESSION = datetime.date(2026, 6, 23)
#: Long enough before the report that the feed alarm fires.
_STALE_SESSION = datetime.date(2026, 6, 12)
#: The instant the report is built at.
_NOW = datetime.datetime(2026, 6, 24, 13, tzinfo=datetime.UTC)


def _make_resolution(priced_session: datetime.date) -> ResolvedInputs:
    """What priced the report's book: one close, spot and rate from it."""

    def fed(value: float) -> ResolvedValue:
        return ResolvedValue(
            value,
            InputOrigin.FETCHED,
            f"{priced_session} close",
            session=priced_session,
        )

    return ResolvedInputs(
        spot=fed(5_000.0),
        risk_free_rate=fed(0.04),
        dividend_yield=0.015,
        legs={},
        readings={},
        series=(),
        priced_session=priced_session,
        rate_session=priced_session,
        feed_down_after_sessions=3,
        error=None,
        resolved_at=_NOW,
    )


def _make_provenance_ledger(
    market_env: MarketEnvironment,
    priced_session: datetime.date = _PRICED_SESSION,
) -> ProvenanceLedger:
    return build_provenance_ledger(
        market_env,
        BookRecord(),
        REVIEW,
        resolution=_make_resolution(priced_session),
        as_of=_AS_OF,
        now=_NOW,
    )


def _make_plan(
    *,
    current_gain_pct: float | None = 75.0,
    recommended_cumulative_sell_pct: float = 25.0,
    value_to_harvest: float = 2_500.0,
) -> MonetizationPlan:
    """Minimal MonetizationPlan for use in report tests."""
    return MonetizationPlan(
        current_gain_pct=current_gain_pct,
        steps=[
            MonetizationStepStatus(
                gain_pct=50.0,
                sell_pct=25.0,
                triggered=True,
                cumulative_sell_value=2_500.0,
            ),
            MonetizationStepStatus(
                gain_pct=100.0,
                sell_pct=25.0,
                triggered=False,
                cumulative_sell_value=0.0,
            ),
        ],
        recommended_cumulative_sell_pct=recommended_cumulative_sell_pct,
        value_to_harvest=value_to_harvest,
        remaining_sell_capacity=25.0,
        gain_basis="paid",
        vol_spike_context=None,
    )


def _build(
    *,
    theta_annual: float = -8_000.0,
    budget_pct: float = 2.0,
    underlying_quantity: float = 100.0,
    spot_price: float = 5_000.0,
    ips_convexity: IpsConvexity | None = _IPS_CONVEXITY,
    payoff_vs_premium: float | None = 8.5,
    convexity_pct: float | None = 15.0,
    data_quality: DataQuality = DataQuality.LIVE,
    schedule_steps: int = 2,
    monetization_plan: MonetizationPlan | None = None,
    vega_sufficiency_pct: float | None = 2.5,
    crash_loss: CrashLossGrading | None = None,
) -> ProgramReport:
    portfolio = _make_portfolio(
        underlying_quantity=underlying_quantity,
        spot_price=spot_price,
    )
    market_env = _make_market_env(data_quality)
    return build_program_report(
        portfolio=portfolio,
        ips_config=_make_ips_config(
            annual_carry_pct=budget_pct,
            schedule_steps=schedule_steps,
        ),
        crash_result=_make_crash_result(
            ips_convexity=ips_convexity,
            payoff_vs_premium=payoff_vs_premium,
            convexity_pct=convexity_pct,
        ),
        carry_metrics=_make_carry_metrics(theta_annual),
        vega_sufficiency_pct=vega_sufficiency_pct,
        crash_loss=crash_loss or _PASSING_CRASH_LOSS,
        market_env=market_env,
        provenance_ledger=_make_provenance_ledger(market_env),
        period_label="Q2 2026",
        as_of=_AS_OF,
        monetization_plan=monetization_plan,
    )


# ── expired_legs_caveat / build_protection_section (#375) ─────────────────


class TestExpiredLegsCaveat:
    """Tests for expired_legs_caveat."""

    def test_none_when_no_legs(self) -> None:
        assert expired_legs_caveat(()) is None

    def test_singular_for_one_leg(self) -> None:
        text = expired_legs_caveat(("4,500 PUT, expired 2026-05-01",))
        assert text == (
            "Convexity excludes 1 expired leg: 4,500 PUT, expired 2026-05-01."
        )

    def test_plural_for_multiple_legs(self) -> None:
        text = expired_legs_caveat(
            (
                "4,500 PUT, expired 2026-05-01",
                "4,600 PUT, expired 2026-05-15",
            ),
        )
        assert text is not None
        assert text.startswith("Convexity excludes 2 expired legs: ")

    def test_caps_at_three_named_legs(self) -> None:
        legs = tuple(f"leg-{i}" for i in range(5))
        text = expired_legs_caveat(legs)
        assert text is not None
        assert "leg-0" in text
        assert "leg-1" in text
        assert "leg-2" in text
        assert "leg-3" not in text
        assert "…and 2 more" in text


class TestBuildProtectionSectionExcludedExpired:
    """build_protection_section threads excluded_expired through (#375)."""

    def test_empty_when_nothing_excluded(self) -> None:
        result = _make_crash_result()
        section = build_protection_section(result)
        assert section.excluded_expired_legs == ()

    def test_names_excluded_expired_legs(self) -> None:
        position = _expired_put_position()
        result = _make_crash_result(excluded_expired=(position,))

        section = build_protection_section(result)

        assert section.excluded_expired_legs == describe_expired_legs(
            (position,),
        )
        assert len(section.excluded_expired_legs) == 1

    def test_names_excluded_expired_legs_without_ips_convexity(self) -> None:
        """The no-IPS branch also threads excluded_expired (#375)."""
        position = _expired_put_position()
        result = _make_crash_result(
            ips_convexity=None,
            excluded_expired=(position,),
        )

        section = build_protection_section(result)

        assert len(section.excluded_expired_legs) == 1


# ── build_program_report ──────────────────────────────────────────────────


class TestBuildProgramReport:
    """Tests for build_program_report."""

    def test_header_fields(self) -> None:
        """Header is populated from IPS config and call arguments."""
        report = _build()
        h = report.header
        assert h.program_name == "SPX Tail Hedge"
        assert h.instrument == "SPX"
        assert h.period_label == "Q2 2026"
        assert h.as_of == _AS_OF

    def test_cost_within_budget(self) -> None:
        """carry_pct <= budget → within_budget True."""
        # notional = 100 * 5000 = 500_000; carry = 8000/500000*100 = 1.6%
        report = _build(theta_annual=-8_000.0, budget_pct=2.0)
        assert report.cost.carry_pct_of_notional == pytest.approx(1.6)
        assert report.cost.within_budget is True

    def test_cost_over_budget(self) -> None:
        """carry_pct > budget → within_budget False."""
        report = _build(theta_annual=-15_000.0, budget_pct=2.0)
        # 15000/500000*100 = 3%
        assert report.cost.carry_pct_of_notional == pytest.approx(3.0)
        assert report.cost.within_budget is False

    def test_cost_exactly_at_budget(self) -> None:
        """carry_pct == budget exactly → within_budget True."""
        # 10_000 / 500_000 * 100 = 2.0%
        report = _build(theta_annual=-10_000.0, budget_pct=2.0)
        assert report.cost.within_budget is True

    def test_cost_book_notional(self) -> None:
        """book_notional derives from underlying_quantity * spot_price."""
        report = _build(underlying_quantity=200.0, spot_price=3_000.0)
        assert report.cost.book_notional == pytest.approx(600_000.0)

    def test_protection_row_matched(self) -> None:
        """IPS crash_pct matches a scenario_row → fields populated."""
        report = _build(convexity_pct=18.0)
        p = report.protection
        assert p.ips_crash_pct == pytest.approx(-25.0)
        assert p.convexity_pct == pytest.approx(18.0)
        assert p.meets_target is True
        assert p.payoff_vs_premium == pytest.approx(8.5)
        assert p.target_min_pct == pytest.approx(10.0)
        assert p.target_max_pct == pytest.approx(30.0)

    def test_protection_row_not_meeting_target(self) -> None:
        """meets_target False when convexity below band."""
        report = _build(convexity_pct=5.0)
        assert report.protection.meets_target is False

    def test_protection_no_ips_convexity(self) -> None:
        """All optional protection fields are None when no IPS scenario."""
        report = _build(ips_convexity=None, payoff_vs_premium=None)
        p = report.protection
        assert p.ips_crash_pct is None
        assert p.convexity_pct is None
        assert p.target_min_pct is None
        assert p.target_max_pct is None
        assert p.meets_target is None

    def test_market_context_live(self) -> None:
        """LIVE quality → all fields populated."""
        report = _build(data_quality=DataQuality.LIVE)
        mc = report.market_context
        assert mc.market_readings_quality == "LIVE"
        assert mc.vix == pytest.approx(18.0)
        assert mc.regime_label == "inside the band"
        assert mc.skew_percentile == pytest.approx(0.45)
        assert mc.hedge_cost_verdict == "FAIR"

    def test_the_vix_band_read_is_never_called_a_percentile(self) -> None:
        """#429: the VIX row prints the band read; the skew row ranks."""
        report = _build(data_quality=DataQuality.LIVE)

        for text in (render_markdown(report), render_html_body(report)):
            (row,) = [
                line for line in text.splitlines() if "VIX regime" in line
            ]
            assert "inside the band" in row
            assert "percentile" not in row.lower()

    def test_market_context_static(self) -> None:
        """STATIC readings are said to be STATIC."""
        report = _build(data_quality=DataQuality.STATIC)
        assert report.market_context.market_readings_quality == "STATIC"

    def test_market_context_unavailable(self) -> None:
        """UNAVAILABLE → regime/skew/verdict all None."""
        report = _build(data_quality=DataQuality.UNAVAILABLE)
        mc = report.market_context
        assert mc.market_readings_quality == "UNAVAILABLE"
        assert mc.vix is None
        assert mc.regime_label is None
        assert mc.skew_percentile is None
        assert mc.hedge_cost_verdict is None

    @pytest.mark.parametrize(
        ("session", "alarmed"),
        [(_PRICED_SESSION, False), (_STALE_SESSION, True)],
        ids=["current", "stale"],
    )
    def test_market_context_says_what_the_ledger_says(
        self,
        session: datetime.date,
        alarmed: bool,
    ) -> None:
        """§3's freshness line and alarm are the pages' ledger's own.

        The market readings are LIVE both times: the feed alarm is about
        the prices, never about VIX or SKEW.
        """
        market_env = _make_market_env(DataQuality.LIVE)
        ledger = _make_provenance_ledger(market_env, session)

        report = build_program_report(
            portfolio=_make_portfolio(),
            ips_config=_make_ips_config(),
            crash_result=_make_crash_result(),
            carry_metrics=_make_carry_metrics(),
            vega_sufficiency_pct=2.5,
            crash_loss=_PASSING_CRASH_LOSS,
            market_env=market_env,
            provenance_ledger=ledger,
            period_label="Q2 2026",
            as_of=_AS_OF,
        )

        mc = report.market_context
        assert mc.market_readings_quality == "LIVE"
        assert mc.freshness == ledger.freshness_sentence
        assert (mc.alarm is not None) is alarmed
        md = render_markdown(report)
        assert f"| Prices | {ledger.freshness_sentence} |" in md
        assert ("PRICING FEED DOWN" in md) is alarmed
        assert ("## 6. IPS Compliance (on prices" in md) is alarmed
        assert ("PRICING FEED DOWN" in render_html_body(report)) is alarmed

    def test_return_framing_carry_drag(self) -> None:
        """carry_drag_annual_pct mirrors cost.carry_pct_of_notional."""
        report = _build(theta_annual=-8_000.0)
        assert report.return_framing.carry_drag_annual_pct == pytest.approx(
            report.cost.carry_pct_of_notional,
        )

    def test_return_framing_weekly_fields_default_none(self) -> None:
        """The standalone builder never populates the weekly-carry fields.

        Only build_weekly_digest (weekly_report.py) has a prior-week
        baseline to compute them from — see Issue #171.
        """
        rf = _build().return_framing
        assert rf.weekly_carry_cost is None
        assert rf.elapsed_days is None
        assert rf.cumulative_carry_cost is None
        assert rf.cumulative_since is None
        assert rf.premium_paid_point_in_time is None

    def test_monetization_label_is_placeholder(self) -> None:
        """realized_label is always the placeholder string, in plain words."""
        report = _build()
        assert "not tracked" in report.monetization.realized_label
        assert "realized-gains history" in report.monetization.realized_label

    def test_monetization_schedule_steps(self) -> None:
        """schedule_steps reflects the IPS monetization schedule length."""
        report = _build(schedule_steps=3)
        assert report.monetization.schedule_steps == 3

    def test_monetization_separate_from_carry(self) -> None:
        """Monetization realized_label is never derived from cost fields."""
        report = _build()
        assert report.monetization.realized_label != str(
            report.cost.total_theta_annual,
        )
        assert report.monetization.realized_label != str(
            report.cost.carry_pct_of_notional,
        )

    def test_ips_compliance_all_pass(self) -> None:
        """all_pass True when both carry and convexity pass."""
        report = _build(
            theta_annual=-8_000.0,
            budget_pct=2.0,
            convexity_pct=15.0,
        )
        assert report.ips_compliance.all_pass is True

    def test_ips_compliance_carry_fail(self) -> None:
        """all_pass False when carry exceeds budget."""
        report = _build(
            theta_annual=-20_000.0,
            budget_pct=2.0,
        )
        assert report.ips_compliance.all_pass is False

    def test_ips_compliance_convexity_fail(self) -> None:
        """all_pass False when convexity misses the band."""
        report = _build(
            theta_annual=-8_000.0,
            budget_pct=2.0,
            convexity_pct=5.0,
        )
        assert report.ips_compliance.all_pass is False

    def test_ips_compliance_row_count(self) -> None:
        """Four rows: carry, convexity, vega (#409) and net loss (#547)."""
        report = _build()
        assert [row.metric for row in report.ips_compliance.rows] == [
            "Annual carry cost",
            "Crash convexity (-25% shock)",
            "Vega sufficiency",
            "Net loss (-25% shock)",
        ]

    def test_passing_rows_have_no_action(self) -> None:
        """action is None exactly when passes is True (#307)."""
        report = _build(theta_annual=-8_000.0, budget_pct=2.0)
        for row in report.ips_compliance.rows:
            assert row.passes is True
            assert row.action is None

    def test_carry_over_budget_has_an_action(self) -> None:
        report = _build(theta_annual=-20_000.0, budget_pct=2.0)
        row = next(
            r
            for r in report.ips_compliance.rows
            if r.metric == "Annual carry cost"
        )
        assert row.passes is False
        assert row.action is not None
        assert "budget" in row.action

    def test_convexity_below_band_action_says_under_hedged(self) -> None:
        # target_min_pct=10.0 on _IPS_CONVEXITY — 5.0 is below it.
        report = _build(convexity_pct=5.0)
        row = next(
            r
            for r in report.ips_compliance.rows
            if "Crash convexity" in r.metric
        )
        assert row.action is not None
        assert "under-hedged" in row.action
        assert "over-hedged" not in row.action

    def test_convexity_above_band_action_says_over_hedged(self) -> None:
        # target_max_pct=30.0 on _IPS_CONVEXITY — 35.0 is above it.
        report = _build(convexity_pct=35.0)
        row = next(
            r
            for r in report.ips_compliance.rows
            if "Crash convexity" in r.metric
        )
        assert row.action is not None
        assert "over-hedged" in row.action
        assert "under-hedged" not in row.action

    def test_no_convexity_policy_action_names_the_gap(self) -> None:
        report = _build(ips_convexity=None)
        row = next(
            r
            for r in report.ips_compliance.rows
            if r.metric == "Crash convexity"
        )
        assert row.action is not None
        assert "No IPS convexity policy" in row.action

    def test_decision_populated_with_a_real_verdict(self) -> None:
        """build_program_report always sets decision — never None (#307)."""
        report = _build()
        assert report.decision is not None
        assert report.decision.verdict != "INSUFFICIENT_DATA"
        assert report.decision.entry_recommendation != ""

    def test_decision_insufficient_data_without_a_convexity_policy(
        self,
    ) -> None:
        """No fabricated number is fed to the classifier (#307)."""
        report = _build(ips_convexity=None)
        assert report.decision is not None
        assert report.decision.verdict == "INSUFFICIENT_DATA"
        assert "No convexity band is loaded" in report.decision.rationale
        # A missing policy is not a data-quality withholding (#493).
        assert report.decision.data_quality_note is None
        assert "withheld: market readings" not in render_markdown(report)


# ── render_markdown ───────────────────────────────────────────────────────


def _make_full_report() -> ProgramReport:
    return _build()


def _with_weekly_carry_framing(report: ProgramReport) -> ProgramReport:
    """Populate return_framing's weekly-carry fields (Issue #171).

    Mirrors what build_weekly_digest (weekly_report.py) does to the
    embedded report before rendering, so these tests exercise the same
    "populated" branch a real digest hits.
    """
    return dataclasses.replace(
        report,
        return_framing=dataclasses.replace(
            report.return_framing,
            weekly_carry_cost=1_400.0,
            elapsed_days=7,
            cumulative_carry_cost=2_800.0,
            cumulative_since=datetime.date(2026, 7, 1),
            premium_paid_point_in_time=report.protection.premium_paid,
        ),
    )


class TestRenderMarkdown:
    """Tests for render_markdown."""

    def test_returns_string(self) -> None:
        """render_markdown returns a str."""
        md = render_markdown(_make_full_report())
        assert isinstance(md, str)

    def test_section_headers_present(self) -> None:
        """All six numbered section headers are present."""
        md = render_markdown(_make_full_report())
        for heading in (
            "## 1. Cost",
            "## 2. Protection",
            "## 3. Market Context",
            "## 4. Return Framing",
            "## 5. Monetization Realized",
            "## 6. IPS Compliance",
        ):
            assert heading in md, f"missing: {heading!r}"

    def test_pass_symbols_present(self) -> None:
        """✓ PASS and ✗ appear somewhere in the output."""
        md_pass = render_markdown(
            _build(theta_annual=-8_000.0),
        )
        assert "✓ PASS" in md_pass

        md_fail = render_markdown(
            _build(theta_annual=-20_000.0, convexity_pct=5.0),
        )
        assert "✗ FAIL" in md_fail

    def test_pending_return_note_present(self) -> None:
        """PENDING label appears in the return framing section."""
        md = render_markdown(_make_full_report())
        assert "PENDING" in md

    def test_weekly_carry_framing_replaces_pending(self) -> None:
        """Populated weekly-carry fields render real figures, not PENDING.

        Issue #171: a digest embedding this report must never show a
        PENDING return-framing section under one that already answered
        the same question with real numbers.
        """
        md = render_markdown(_with_weekly_carry_framing(_make_full_report()))

        assert "PENDING" not in md
        assert "Carry cost this period" in md
        assert "$1,400 over 7 days" in md
        assert "Cumulative carry cost since 1 Jul 2026" in md
        assert "$2,800" in md
        assert "Point-in-time premium invested" in md
        assert "not a return" in md

    def test_static_caveat_present_when_static(self) -> None:
        """Data-quality caveat appears for STATIC data."""
        md = render_markdown(_build(data_quality=DataQuality.STATIC))
        assert "STATIC" in md
        assert "reference values" in md

    def test_caveat_absent_when_live(self) -> None:
        """No caveat injected for LIVE data."""
        md = render_markdown(_build(data_quality=DataQuality.LIVE))
        assert "PRICING FEED DOWN" not in md

    def test_caveat_absent_when_cached(self) -> None:
        """No caveat for CACHED — the steady state once a cron exists."""
        md = render_markdown(_build(data_quality=DataQuality.CACHED))
        assert "PRICING FEED DOWN" not in md

    def test_stale_readings_are_said_without_the_feed_alarm(self) -> None:
        """Stale VIX or SKEW do not price the book: said, never alarmed."""
        md = render_markdown(_build(data_quality=DataQuality.STALE))
        assert "| Market readings (VIX, term structure, SKEW) | STALE |" in md
        assert "they do not price the book" in md
        assert "PRICING FEED DOWN" not in md

    def test_expired_legs_caveat_absent_by_default(self) -> None:
        """No #375 caveat when no legs were excluded."""
        md = render_markdown(_make_full_report())
        assert "Convexity excludes" not in md

    def test_expired_legs_caveat_present_when_legs_excluded(self) -> None:
        """The #375 caveat names the excluded expired leg, after §2."""
        report = _make_full_report()
        report = dataclasses.replace(
            report,
            protection=dataclasses.replace(
                report.protection,
                excluded_expired_legs=("4,500 PUT, expired 2026-05-01",),
            ),
        )
        md = render_markdown(report)
        assert "Convexity excludes 1 expired leg" in md
        assert "4,500 PUT, expired 2026-05-01" in md
        assert md.index("Convexity excludes") > md.index("## 2. Protection")
        assert md.index("Convexity excludes") < md.index("## 3. Market Context")

    def test_monetization_placeholder_present(self) -> None:
        """The monetization placeholder string appears in the output."""
        md = render_markdown(_make_full_report())
        assert "not tracked" in md
        assert "realized-gains history" in md

    def test_key_figures_in_output(self) -> None:
        """Cost % and budget % appear numerically in the output."""
        report = _build(theta_annual=-8_000.0, budget_pct=2.0)
        md = render_markdown(report)
        # 1.60% carry; budget ≤ 2.00%
        assert "1.60%" in md
        assert "2.00%" in md

    def test_ips_compliance_table_row_count(self) -> None:
        """Compliance pipe-table has two data rows (header + separator + 2)."""
        md = render_markdown(_make_full_report())
        # Count lines that look like table rows with 4 pipes
        table_rows = [
            ln
            for ln in md.splitlines()
            if ln.startswith("|") and ln.count("|") >= 5
        ]
        # header row + 2 data rows = 3
        assert len(table_rows) >= 2

    def test_decision_section_present(self) -> None:
        """§7 Market timing renders when report.decision is set."""
        md = render_markdown(_make_full_report())
        assert f"## 7. {MARKET_TIMING_TITLE}" in md
        assert MARKET_TIMING_SCOPE in md
        assert "**Verdict:**" in md
        assert "**Whether and how to buy:**" in md

    def test_decision_section_absent_when_none(self) -> None:
        """§7 is skipped entirely for a report with no decision (#307)."""
        report = dataclasses.replace(_make_full_report(), decision=None)
        md = render_markdown(report)
        assert MARKET_TIMING_TITLE not in md

    def test_recommended_action_line_for_failing_row(self) -> None:
        report = _build(theta_annual=-20_000.0, budget_pct=2.0)
        md = render_markdown(report)
        assert "**Recommended action — Annual carry cost:**" in md

    def test_no_recommended_action_line_when_all_pass(self) -> None:
        report = _build(theta_annual=-8_000.0, budget_pct=2.0)
        md = render_markdown(report)
        assert "Recommended action" not in md


# ── render_html ───────────────────────────────────────────────────────────


class TestRenderHtml:
    """Tests for render_html."""

    def test_returns_string(self) -> None:
        """render_html returns a str."""
        html = render_html(_make_full_report())
        assert isinstance(html, str)

    def test_doctype_present(self) -> None:
        """Output starts with <!DOCTYPE html>."""
        html = render_html(_make_full_report())
        assert html.startswith("<!DOCTYPE html>")

    def test_wraps_render_html_body_unchanged(self) -> None:
        """render_html is exactly render_html_body wrapped in the shell.

        Locks the M2.6 refactor that split the two apart (so the weekly
        digest can embed the body without a second, nested HTML document):
        render_html's own output must stay byte-for-byte what it was
        before the split.
        """
        report = _make_full_report()
        html = render_html(report)
        body = render_html_body(report)

        assert body in html
        assert html == (
            f"<!DOCTYPE html>\n"
            f'<html lang="en">\n'
            f"<head>\n"
            f'<meta charset="UTF-8">\n'
            f"<title>Hedge Program Report &mdash; "
            f"{report.header.program_name}</title>\n"
            f"<style>\n{HTML_STYLE}\n</style>\n"
            f"</head>\n"
            f"<body>\n\n{body}\n\n</body>\n"
            f"</html>"
        )

    def test_section_headings_present(self) -> None:
        """All six <h2> section headings appear in the HTML."""
        html = render_html(_make_full_report())
        for heading in (
            "1. Cost",
            "2. Protection",
            "3. Market Context",
            "4. Return Framing",
            "5. Monetization Realized",
            "6. IPS Compliance",
        ):
            assert heading in html, f"missing heading: {heading!r}"

    def test_compliance_table_present(self) -> None:
        """The compliance table tag is present."""
        html = render_html(_make_full_report())
        assert "<table>" in html

    def test_pending_label_present(self) -> None:
        """PENDING label appears in the return-framing section."""
        html = render_html(_make_full_report())
        assert "PENDING" in html

    def test_weekly_carry_framing_replaces_pending(self) -> None:
        """Populated weekly-carry fields render real figures, not PENDING.

        HTML counterpart of the markdown test above (Issue #171).
        """
        html = render_html(_with_weekly_carry_framing(_make_full_report()))

        assert "PENDING" not in html
        assert "Carry cost this period" in html
        assert "Cumulative carry cost since 1 Jul 2026" in html
        assert "Point-in-time premium invested" in html
        assert "not a return" in html

    def test_monetization_placeholder_present(self) -> None:
        """Monetization placeholder string is in the HTML."""
        html = render_html(_make_full_report())
        assert "not tracked" in html
        assert "realized-gains history" in html

    @pytest.mark.parametrize(
        "quality",
        [DataQuality.LIVE, DataQuality.CACHED, DataQuality.STALE],
    )
    def test_no_caveat_for_any_market_readings_quality(
        self,
        quality: DataQuality,
    ) -> None:
        """Only the feed alarm earns the §3 caveat."""
        html = render_html(_build(data_quality=quality))
        assert 'class="caveat"' not in html

    def test_expired_legs_caveat_absent_by_default(self) -> None:
        """No #375 caveat when no legs were excluded."""
        html = render_html(_make_full_report())
        assert "Convexity excludes" not in html

    def test_expired_legs_caveat_present_when_legs_excluded(self) -> None:
        """The #375 caveat names the excluded expired leg, after §2."""
        report = _make_full_report()
        report = dataclasses.replace(
            report,
            protection=dataclasses.replace(
                report.protection,
                excluded_expired_legs=("4,500 PUT, expired 2026-05-01",),
            ),
        )
        html = render_html(report)
        assert "Convexity excludes 1 expired leg" in html
        assert "4,500 PUT, expired 2026-05-01" in html
        assert html.index("Convexity excludes") > html.index(
            "<h2>2. Protection</h2>",
        )
        assert html.index("Convexity excludes") < html.index(
            "<h2>3. Market Context</h2>",
        )

    def test_pass_class_present(self) -> None:
        """HTML class 'pass' appears for passing metrics."""
        html = render_html(
            _build(theta_annual=-8_000.0),
        )
        assert 'class="pass"' in html

    def test_fail_class_present(self) -> None:
        """HTML class 'fail' appears for failing metrics."""
        html = render_html(
            _build(theta_annual=-20_000.0, convexity_pct=5.0),
        )
        assert 'class="fail"' in html

    def test_inline_style_block(self) -> None:
        """Output contains an inline <style> block."""
        html = render_html(_make_full_report())
        assert "<style>" in html

    def test_no_external_dependencies(self) -> None:
        """No link rel=stylesheet or script src in the output."""
        html = render_html(_make_full_report())
        assert 'rel="stylesheet"' not in html
        assert "<script" not in html

    def test_decision_section_present(self) -> None:
        """§7 Market timing renders when report.decision is set."""
        html = render_html(_make_full_report())
        assert f"7. {escape(MARKET_TIMING_TITLE)}" in html
        assert escape(MARKET_TIMING_SCOPE) in html
        assert "<strong>Verdict:</strong>" in html

    def test_decision_section_absent_when_none(self) -> None:
        """§7 is skipped entirely for a report with no decision (#307)."""
        report = dataclasses.replace(_make_full_report(), decision=None)
        html = render_html(report)
        assert escape(MARKET_TIMING_TITLE) not in html

    def test_recommended_action_line_for_failing_row(self) -> None:
        report = _build(theta_annual=-20_000.0, budget_pct=2.0)
        html = render_html(report)
        assert "Recommended action &mdash; Annual carry cost:" in html

    def test_no_recommended_action_line_when_all_pass(self) -> None:
        report = _build(theta_annual=-8_000.0, budget_pct=2.0)
        html = render_html(report)
        assert "Recommended action" not in html


class TestUnmeasuredRowLead:
    """#637: a row that was not measured is headed by what is missing."""

    @staticmethod
    def _unmeasured_reports() -> dict[str, ProgramReport]:
        """Return a report per producer of an unmeasured row."""
        no_underlying = _build(underlying_quantity=0.0)
        no_policy = _build(convexity_pct=None)
        base = _build()
        cost = dataclasses.replace(base.cost, unpriced_lots=1)
        unpriced = dataclasses.replace(
            base,
            cost=cost,
            ips_compliance=build_ips_compliance(
                cost,
                base.protection,
                base.vega,
                _PASSING_CRASH_LOSS,
            ),
        )
        return {
            "carry, no underlying": no_underlying,
            "convexity, no reading": no_policy,
            "an unpriced lot": unpriced,
        }

    @pytest.mark.parametrize(
        "producer",
        ["carry, no underlying", "convexity, no reading", "an unpriced lot"],
    )
    def test_markdown_heads_it_not_measured(self, producer: str) -> None:
        report = self._unmeasured_reports()[producer]
        unmeasured = [
            row for row in report.ips_compliance.rows if row.passes is None
        ]
        assert unmeasured, producer
        md = render_markdown(report)
        for row in unmeasured:
            assert f"**Not measured — {row.metric}:**" in md
            assert f"Recommended action — {row.metric}" not in md

    @pytest.mark.parametrize(
        "producer",
        ["carry, no underlying", "convexity, no reading", "an unpriced lot"],
    )
    def test_html_heads_it_not_measured(self, producer: str) -> None:
        report = self._unmeasured_reports()[producer]
        html = render_html(report)
        for row in report.ips_compliance.rows:
            if row.passes is None:
                assert f"Not measured &mdash; {escape(row.metric)}:" in html
                assert (
                    f"Recommended action &mdash; {escape(row.metric)}"
                    not in (html)
                )

    def test_a_failing_row_is_still_an_action(self) -> None:
        md = render_markdown(_build(theta_annual=-20_000.0, budget_pct=2.0))
        assert "**Recommended action — Annual carry cost:**" in md


# ── MonetizationSection with plan ────────────────────────────────────────


class TestMonetizationSectionWithPlan:
    """build_program_report with a MonetizationPlan: advisory fields."""

    def test_advisory_fields_populated(self) -> None:
        """Advisory fields mirror the plan's values."""
        plan = _make_plan(
            current_gain_pct=75.0,
            recommended_cumulative_sell_pct=25.0,
            value_to_harvest=2_500.0,
        )
        report = _build(monetization_plan=plan)
        m = report.monetization
        assert m.current_gain_pct == pytest.approx(75.0)
        assert m.recommended_cumulative_sell_pct == pytest.approx(25.0)
        assert m.value_to_harvest == pytest.approx(2_500.0)

    def test_realized_label_still_placeholder(self) -> None:
        """realized_label keeps the placeholder even with a plan supplied."""
        report = _build(monetization_plan=_make_plan())
        assert "not tracked" in report.monetization.realized_label

    def test_advisory_not_netted_against_carry(self) -> None:
        """recommended_cumulative_sell_pct is independent of cost fields."""
        plan = _make_plan(recommended_cumulative_sell_pct=25.0)
        report = _build(
            theta_annual=-8_000.0,
            monetization_plan=plan,
        )
        m = report.monetization
        assert m.recommended_cumulative_sell_pct != pytest.approx(
            report.cost.carry_pct_of_notional,
        )
        assert m.recommended_cumulative_sell_pct != pytest.approx(
            abs(report.cost.total_theta_annual),
        )

    def test_unknown_gain_renders_gracefully(self) -> None:
        """current_gain_pct=None is stored without error."""
        plan = _make_plan(current_gain_pct=None)
        report = _build(monetization_plan=plan)
        assert report.monetization.current_gain_pct is None

    def test_markdown_shows_recommended_table(self) -> None:
        """Markdown includes the advisory table header and key labels."""
        report = _build(monetization_plan=_make_plan())
        md = render_markdown(report)
        assert "Recommended advisory (not realized)" in md
        assert "Recommended cumulative sell" in md
        assert "Estimated value to harvest" in md

    def test_markdown_unknown_gain_shows_label(self) -> None:
        """When gain is None, markdown shows 'unknown' in the table."""
        report = _build(monetization_plan=_make_plan(current_gain_pct=None))
        md = render_markdown(report)
        assert "unknown" in md

    def test_html_shows_recommended_table(self) -> None:
        """HTML includes the advisory table header and key labels."""
        report = _build(monetization_plan=_make_plan())
        html = render_html(report)
        assert "Recommended advisory (not realized)" in html
        assert "Recommended cumulative sell" in html
        assert "Estimated value to harvest" in html

    def test_html_placeholder_still_present(self) -> None:
        """Realized-label placeholder remains in HTML alongside advisory."""
        report = _build(monetization_plan=_make_plan())
        html = render_html(report)
        assert "not tracked" in html
        assert "realized-gains history" in html


# ── MonetizationSection without plan ─────────────────────────────────────


class TestMonetizationSectionWithoutPlan:
    """build_program_report without a plan preserves legacy behaviour."""

    def test_advisory_fields_are_none(self) -> None:
        """Without a plan, all three advisory fields are None."""
        report = _build()
        m = report.monetization
        assert m.current_gain_pct is None
        assert m.recommended_cumulative_sell_pct is None
        assert m.value_to_harvest is None

    def test_placeholder_renders_markdown(self) -> None:
        """Placeholder text still appears in markdown output."""
        md = render_markdown(_build())
        assert "not tracked" in md
        assert "realized-gains history" in md

    def test_placeholder_renders_html(self) -> None:
        """Placeholder text still appears in HTML output."""
        html = render_html(_build())
        assert "not tracked" in html
        assert "realized-gains history" in html

    def test_no_advisory_table_in_markdown(self) -> None:
        """Without a plan, the advisory table header is absent."""
        md = render_markdown(_build())
        assert "Recommended advisory (not realized)" not in md

    def test_no_advisory_table_in_html(self) -> None:
        """Without a plan, the advisory table header is absent."""
        html = render_html(_build())
        assert "Recommended advisory (not realized)" not in html


class TestConvexityDisplayNeverContradictsItsGrade:
    """The referee's display rule, on the program report's two surfaces (#434).

    A reading of 9.96% against a 10% floor is a FAIL, and must not be
    printed "10.0%" beside it.
    """

    def _row(self, convexity_pct: float) -> IpsComplianceRow:
        report = _build(convexity_pct=convexity_pct)
        return next(
            r
            for r in report.ips_compliance.rows
            if r.metric.startswith("Crash convexity")
        )

    def test_just_under_the_floor_shows_a_second_place(self) -> None:
        row = self._row(9.96)

        assert row.passes is False
        assert row.actual == "9.96%"

    def test_touching_the_floor_at_two_places_shows_a_strict_edge(self) -> None:
        row = self._row(9.999)

        assert row.passes is False
        assert row.actual == "<10.00%"

    def test_just_over_the_ceiling_shows_a_second_place(self) -> None:
        row = self._row(30.04)

        assert row.passes is False
        assert row.actual == "30.04%"

    def test_a_clear_reading_keeps_one_place(self) -> None:
        assert self._row(15.0).actual == "15.0%"
        assert self._row(10.0).actual == "10.0%"
        assert self._row(10.0).passes is True

    def test_the_protection_table_prints_the_same_figure(self) -> None:
        report = _build(convexity_pct=9.96)

        markdown = render_markdown(report)
        html = render_html_body(report)

        assert f"| {CONVEXITY_ROW_LABEL} | 9.96% |" in markdown
        assert "<td>9.96%</td>" in html


class TestConvexityRowLabelMatchesItsFigure:
    """The row is labelled for the figure behind it (#432).

    The protection table's convexity row used to read "Convexity (net P&L %
    of book)". The figure is ``crash_convexity_pct``, the hedge's own gain
    over book notional, which leaves the underlying's loss out. "Net" means
    ``hedge_gain + underlying_loss`` everywhere else in the program, so a
    reader taking the row for a net figure would be off by the whole equity
    loss. These pin the label to the figure's definition: they build a real
    book with an underlying, compute both candidates, and require the row to
    carry the hedge-only one under a label that says so.
    """

    @staticmethod
    def _real_book_report() -> tuple[ProgramReport, float, float]:
        """A report for a book holding an underlying and a long put.

        Returns the report, the hedge-only convexity and what a *net* figure
        would read for the same book at the IPS crash.
        """
        ips = _make_ips_config()
        book = _make_portfolio(underlying_quantity=100.0, spot_price=5_000.0)
        book.add_position(
            strike_price=4_000.0,
            maturity_date=book.valuation_date + datetime.timedelta(days=548),
            quantity=10,
            option_type=OptionType.PUT,
            exercise_style=ExerciseStyle.EUROPEAN,
        )
        shock = CrashShock.from_ips(ips.convexity)
        hedge_only = crash_convexity_pct(book, shock=shock)
        assert hedge_only is not None
        # The underlying loses exactly the crash depth, as a share of its
        # own notional, and the book notional *is* that underlying.
        net = hedge_only + ips.convexity.crash_scenario_pct
        market_env = _make_market_env(DataQuality.LIVE)
        report = build_program_report(
            portfolio=book,
            ips_config=ips,
            crash_result=compute_crash_convexity(
                book,
                shock=shock,
                ips_convexity=ips.convexity,
            ),
            carry_metrics=_make_carry_metrics(),
            vega_sufficiency_pct=2.5,
            crash_loss=grade_crash_loss(book, ips),
            market_env=market_env,
            provenance_ledger=_make_provenance_ledger(market_env),
            period_label="Q2 2026",
            as_of=_AS_OF,
        )
        return report, hedge_only, net

    def test_the_label_names_the_hedge_not_a_net_figure(self) -> None:
        assert CONVEXITY_ROW_LABEL == "Crash convexity (hedge gain % of book)"
        assert "net" not in CONVEXITY_ROW_LABEL.lower()

    def test_both_renderers_print_the_hedge_only_figure_under_it(self) -> None:
        report, hedge_only, net = self._real_book_report()
        convexity = _make_ips_config().convexity
        at = convexity.crash_scenario_pct
        hedge_text = grade_convexity(
            hedge_only,
            convexity,
            at_shock_pct=at,
        ).display(of=None)
        net_text = grade_convexity(net, convexity, at_shock_pct=at).display(
            of=None
        )
        # The two candidates are a whole equity loss apart, so a test that
        # matched either by accident could not pass for the other.
        assert hedge_text != net_text
        assert abs(hedge_only - net) == pytest.approx(25.0)

        markdown = render_markdown(report)
        html = render_html_body(report)

        assert f"| {CONVEXITY_ROW_LABEL} | {hedge_text} |" in markdown
        assert f"<td>{CONVEXITY_ROW_LABEL}</td><td>{hedge_text}</td>" in html
        assert f"| {CONVEXITY_ROW_LABEL} | {net_text} |" not in markdown

    def test_no_surface_calls_the_row_net(self) -> None:
        report, _, _ = self._real_book_report()

        assert "Convexity (net" not in render_markdown(report)
        assert "Convexity (net" not in render_html_body(report)


class TestAnUnmeasuredConvexityRendersAsUnmeasured:
    """#433: no reading is INCOMPLETE and "—", not a FAIL and not a PASS."""

    def _report(self) -> ProgramReport:
        return _build(convexity_pct=None)

    def test_the_row_is_unmeasured_and_the_section_incomplete(self) -> None:
        compliance = self._report().ips_compliance
        (row,) = (
            r for r in compliance.rows if r.metric.startswith("Crash convexity")
        )

        assert row.passes is None
        assert row.actual == "\u2014"
        assert compliance.standing.value == "INCOMPLETE"
        assert compliance.all_pass is False
        assert compliance.failing_metrics == ()

    def test_markdown_says_incomplete_and_names_the_gap(self) -> None:
        overall = next(
            line
            for line in render_markdown(self._report()).splitlines()
            if line.startswith("**Overall:")
        )

        assert overall == (
            "**Overall: \u2014 INCOMPLETE "
            "(not measured: Crash convexity (-25% shock))**"
        )

    def test_html_says_incomplete_and_never_pass_or_fail(self) -> None:
        html = render_html_body(self._report())
        overall = html.split("Overall:")[1].split("</p>")[0]

        assert "INCOMPLETE (not measured: Crash convexity" in overall
        assert "PASS" not in overall
        assert "FAIL" not in overall

    def test_the_decision_is_withheld_not_buy(self) -> None:
        decision = self._report().decision

        assert decision is not None
        assert decision.verdict == "INSUFFICIENT_DATA"
        assert "could not be measured" in decision.rationale
        # Not labelled "withheld: market readings": the readings are fine.
        assert decision.data_quality_note is None

    def test_a_breach_still_outranks_it(self) -> None:
        report = _build(convexity_pct=None, theta_annual=-20_000.0)

        assert report.ips_compliance.standing.value == "FAIL"
        assert report.ips_compliance.failing_metrics == ("Annual carry cost",)


class TestABandEdgeWithMoreThanOneDecimalIsNotRoundedAway:
    """A 10.04 floor prints as 10.04, not as the 10.0 it is not (#434)."""

    _IPS = IpsConvexity(
        crash_scenario_pct=-25.0,
        target_min_pct=10.04,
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
    )

    def _report(self) -> ProgramReport:
        return _build(ips_convexity=self._IPS, convexity_pct=10.0)

    def test_the_compliance_target_and_reading_agree(self) -> None:
        report = self._report()
        (row,) = (
            r
            for r in report.ips_compliance.rows
            if r.metric.startswith("Crash convexity")
        )

        assert row.target == "10.04\u201330.0% of book"
        assert row.passes is False
        # 10.0 sits under the 10.04 floor, and is printed as it is.
        assert row.actual == "10.0%"

    def test_the_protection_table_prints_the_exact_band(self) -> None:
        report = self._report()

        assert "| IPS convexity target | 10.04\u201330.0% of book |" in (
            render_markdown(report)
        )
        assert "10.04&ndash;30.0% of book" in render_html_body(report)
