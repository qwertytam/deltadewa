"""Tests for deltadewa.reporting.weekly_report."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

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
    evaluate_roll_status,
)
from deltadewa.app.import_portfolio import main as import_portfolio_main
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.ips_config import load_ips_config
from deltadewa.portfolio.position import OptionPosition
from deltadewa.reporting import weekly_report as weekly_report_module
from deltadewa.reporting.email_smtp import EmailDeliveryError
from deltadewa.reporting.program_report import (
    CostSection,
    DecisionSection,
    IpsComplianceRow,
    IpsComplianceSection,
    MarketContextSection,
    MonetizationSection,
    ProgramReport,
    ProtectionSection,
    ReportHeader,
    ReturnFramingSection,
    VegaSection,
)
from deltadewa.reporting.weekly_report import (
    _expired_leg_count,
    _footer_facts,
    _from_header,
    _headline,
    _linkify_urls,
    _monitor_url,
    _read_backup_heartbeat_warning,
    _worst_roll_record,
    _worst_roll_verdict,
    build_weekly_digest,
    load_snapshot_history,
    main,
    render_weekly_digest_html,
    render_weekly_digest_markdown,
)
from deltadewa.reporting.weekly_snapshot import (
    SnapshotChange,
    SnapshotDiff,
    WeeklySnapshot,
    _worst_roll_crossing,
)
from deltadewa.valuation import OptionValuation
from tests.clock_helpers import days_from_today
from tests.feed_fixtures import FedProvider, adopting_ips

_GOLDEN_PATH = Path(__file__).parent / "goldens" / "weekly_digest.md"
_EXAMPLE_IPS_YAML = (
    Path(__file__).parent.parent.parent / "config" / "ips.example.yaml"
)  # #245: real config/ips.yaml is gitignored; use the tracked example.
# Relative maturity_days (not an absolute maturity_date), so this fixture
# stays valid at any valuation date — including under make test-clockshift's
# forward-shifted clock. spx_protective_put.yaml's absolute 2027-06-17
# maturity would be expired under a large-enough forward shift, breaking
# the crash-skew wing solve on a position with no time value left; that's
# a real trap, not a hypothetical one — it's what this fixture avoids.
_EXAMPLE_PORTFOLIO = Path("examples/portfolios/spx_tail_20m.yaml")

_AS_OF = date(2026, 8, 5)
_PRIOR_AS_OF = date(2026, 7, 29)
_FIRST_AS_OF = date(2026, 7, 1)

# Test-local only: lets _make_report's needs_alarm default from
# data_quality the way the old (pre-#398) combined-quality check did, so
# every existing data_quality= call site below keeps exercising the same
# scenario without also passing needs_alarm explicitly. Real needs_alarm
# is computed by analysis.provenance.assess_freshness — see
# TestAgingHandEnteredDoesNotAlarm for the case this default can't
# represent (data_quality and needs_alarm diverging).
_DEFAULT_STALE_OR_WORSE = frozenset({"STALE", "STATIC", "UNAVAILABLE"})


def _make_decision(verdict: str = "MAINTAIN") -> DecisionSection:
    return DecisionSection(
        verdict=verdict,
        rationale="test rationale",
        entry_recommendation="test entry recommendation",
        should_enter=True,
        data_quality_note=None,
    )


def _make_report(
    *,
    data_quality: str = "CACHED",
    needs_alarm: bool | None = None,
    within_budget: bool = False,
    decision: DecisionSection | None = None,
) -> ProgramReport:
    if needs_alarm is None:
        needs_alarm = data_quality in _DEFAULT_STALE_OR_WORSE
    return ProgramReport(
        header=ReportHeader(
            program_name="SPX Tail Hedge",
            instrument="SPX",
            period_label="Week of 2026-08-05",
            as_of=_AS_OF,
        ),
        cost=CostSection(
            total_theta_annual=-73_000.0,
            book_notional=20_000_000.0,
            carry_pct_of_notional=1.15,
            budget_annual_pct=1.0,
            within_budget=within_budget,
        ),
        protection=ProtectionSection(
            payoff_vs_premium=8.5,
            convexity=ConvexityGrading(
                value_pct=19.0,
                min_pct=15.0,
                max_pct=25.0,
                shock_pct=-25.0,
                grade=ConvexityGrade.WITHIN,
            ),
            premium_paid=300_000.0,
            premium_basis="paid",
        ),
        vega=VegaSection(
            sufficiency_pct=2.5,
            floor_pct=1.5,
            ceiling_pct=4.0,
            meets_target=True,
        ),
        market_context=MarketContextSection(
            vix=22.0,
            regime_label="NORMAL",
            skew_percentile=0.45,
            hedge_cost_verdict="FAIR",
            data_quality=data_quality,
            needs_alarm=needs_alarm,
            skew_lookback_days=252,
        ),
        return_framing=ReturnFramingSection(carry_drag_annual_pct=1.15),
        monetization=MonetizationSection(
            realized_label="n/a — planned (C4)",
            schedule_steps=2,
        ),
        ips_compliance=IpsComplianceSection(
            rows=(
                IpsComplianceRow(
                    metric="Annual carry cost",
                    target="≤ 1.00% of notional",
                    actual="1.15%",
                    passes=within_budget,
                    action=(
                        None
                        if within_budget
                        else "Carry is above the IPS budget — trim size."
                    ),
                ),
                IpsComplianceRow(
                    metric="Crash convexity (-25% shock)",
                    target="15.0%\u201325.0% of book",
                    actual="19.0%",
                    passes=True,
                ),
                # The third standing band (#409). Passing, so this fixture
                # keeps exercising the single-metric BREACH headline the
                # carry row above drives, rather than silently switching
                # every test here to the "N IPS metrics" wording.
                IpsComplianceRow(
                    metric="Vega sufficiency",
                    target="1.5%\u20134.0% per +10 vol pts",
                    actual="2.5%",
                    passes=True,
                ),
            ),
            all_pass=within_budget,
        ),
        decision=decision if decision is not None else _make_decision(),
    )


def _prior_snapshot() -> WeeklySnapshot:
    return WeeklySnapshot(
        as_of=_PRIOR_AS_OF,
        first_as_of=_FIRST_AS_OF,
        data_quality="LIVE",
        data_quality_alarm=False,
        carry_pct_of_notional=1.0,
        within_budget=True,
        convexity_pct=18.0,
        payoff_vs_premium=8.3,
        meets_target=True,
        vix=18.0,
        skew_percentile=0.40,
        regime_label="NORMAL",
        hedge_cost_verdict="FAIR",
        decision_verdict="MAINTAIN",
        worst_roll_verdict="MONITOR",
        worst_roll_leg="PUT 4150",
        worst_roll_reason="30d to maturity — inside the 180d roll window",
        expired_leg_count=0,
        # A digest assembled without a rally reading reports
        # UNAVAILABLE, so the prior baseline says the same — otherwise
        # every unrelated test here would see a phantom OK -> UNAVAILABLE
        # crossing. Tests that exercise the rally trigger pass one in.
        rally_status="UNAVAILABLE",
        worst_rally_pct=None,
        ips_compliance_all_pass=True,
        ips_compliance_rows=(
            ("Annual carry cost", True),
            ("Crash convexity (-25% shock)", True),
        ),
        premium_paid_point_in_time=290_000.0,
        cumulative_carry_cost=1_400.0,
        skew_lookback_days=None,
        worst_roll_action=None,
        roll_now_legs=None,
    )


def _roll_record(
    verdict: RollVerdict,
    *,
    strike: float = 4150.0,
    reason: str = "30d to maturity — inside the 180d roll window",
    days_to_maturity: int = 30,
    maturity: datetime | None = None,
) -> RollStatusRecord:
    """A real RollStatusRecord — the reduction now reads more than .verdict.

    ``maturity`` defaults to the program clock (so the option prices), but
    the golden pins it: ``expired_reason`` renders the expiry *date*, and a
    clock-derived one would re-write the golden every day.
    """
    option = OptionValuation(
        spot_price=5000.0,
        strike_price=strike,
        maturity_date=(
            maturity
            if maturity is not None
            else days_from_today(days_to_maturity)
        ),
        volatility=0.2,
        risk_free_rate=0.04,
        dividend_yield=0.0,
        option_type=OptionType.PUT,
        exercise_style=ExerciseStyle.EUROPEAN,
    )
    trigger = TriggerReason(verdict, reason=reason)
    return RollStatusRecord(
        position=OptionPosition(
            option=option,
            quantity=10,
            exercise_style=ExerciseStyle.EUROPEAN,
        ),
        moneyness=MoneynessDrift(
            entry_otm_pct=16.0,
            current_otm_pct=16.0,
            drift_pct=0.0,
        ),
        days_to_maturity=days_to_maturity,
        roll_window_days=180,
        crash_convexity_pct=18.0,
        leg_convexity_contribution_pct=4.5,
        convexity_target_min_pct=10.0,
        convexity_target_max_pct=20.0,
        convexity=ConvexityGrading(
            value_pct=18.0,
            min_pct=10.0,
            max_pct=20.0,
            shock_pct=-25.0,
            grade=ConvexityGrade.WITHIN,
        ),
        verdict=verdict,
        estimated_roll_up_cost=None,
        time_trigger=trigger,
        convexity_trigger=trigger,
        rally_trigger=trigger,
    )


class TestWorstRollVerdict:
    """_worst_roll_verdict() — the local severity mirror of RollVerdict."""

    def test_no_records_is_not_applicable(self) -> None:
        assert _worst_roll_verdict(()) == "N/A"

    def test_picks_the_most_severe_verdict(self) -> None:
        records = [
            _roll_record(RollVerdict.HOLD),
            _roll_record(RollVerdict.ROLL),
            _roll_record(RollVerdict.MONITOR),
        ]

        assert _worst_roll_verdict(records) == "ROLL"

    def test_single_record_is_its_own_worst(self) -> None:
        """Degenerate case: one leg."""
        assert _worst_roll_verdict([_roll_record(RollVerdict.REVIEW)]) == (
            "REVIEW"
        )

    def test_all_identical_verdicts_reduce_to_that_verdict(self) -> None:
        """Degenerate case: nothing to choose between."""
        records = [_roll_record(RollVerdict.MONITOR) for _ in range(3)]

        assert _worst_roll_verdict(records) == "MONITOR"


class TestWorstRollRecordExcludesExpired:
    """#373/#374: EXPIRED has no severity, so it cannot win the reduction."""

    def test_expired_never_outranks_a_real_roll(self) -> None:
        records = [
            _roll_record(RollVerdict.EXPIRED, strike=234.0),
            _roll_record(RollVerdict.ROLL, strike=4150.0),
        ]

        worst = _worst_roll_record(records)

        assert worst is not None
        assert worst.verdict is RollVerdict.ROLL
        assert worst.position.option.strike_price == pytest.approx(4150.0)

    def test_expired_never_outranks_even_a_hold(self) -> None:
        records = [
            _roll_record(RollVerdict.EXPIRED),
            _roll_record(RollVerdict.HOLD),
        ]

        worst = _worst_roll_record(records)

        assert worst is not None
        assert worst.verdict is RollVerdict.HOLD

    def test_all_expired_book_has_no_gradable_verdict(self) -> None:
        """Degenerate case: nothing gradable left."""
        records = [_roll_record(RollVerdict.EXPIRED) for _ in range(2)]

        assert _worst_roll_record(records) is None
        assert _worst_roll_verdict(records) == "N/A"

    def test_expired_legs_are_counted_separately(self) -> None:
        records = [
            _roll_record(RollVerdict.EXPIRED),
            _roll_record(RollVerdict.EXPIRED),
            _roll_record(RollVerdict.HOLD),
        ]

        assert _expired_leg_count(records) == 2

    def test_empty_book_counts_no_expired_legs(self) -> None:
        """Degenerate case: empty."""
        assert _expired_leg_count(()) == 0

    def test_ties_break_on_portfolio_order(self) -> None:
        """Stability matters: a flapping winner is a phantom crossing."""
        records = [
            _roll_record(RollVerdict.ROLL, strike=4150.0),
            _roll_record(RollVerdict.ROLL, strike=3900.0),
        ]

        worst = _worst_roll_record(records)

        assert worst is not None
        assert worst.position.option.strike_price == pytest.approx(4150.0)


class TestTheDigestCarriesTheRollPlansAction:
    """#461: a REVIEW leg reads ROLL BY <date> here as it does on /design.

    The per-leg table and the worst leg's crossing carry the plan's own
    words, asked of ``roll_planner.leg_action_label`` so the digest cannot
    word an action, or its date, differently from the roll plan. The digest
    still *reduces* ``RollVerdict`` and never ranks an action: a dated leg
    beside a ROLL leg reports the ROLL.
    """

    _TRIGGERS = load_ips_config(_EXAMPLE_IPS_YAML).triggers

    @staticmethod
    def _real_records(
        monkeypatch: pytest.MonkeyPatch,
        *legs: OptionPosition,
    ) -> list[RollStatusRecord]:
        """Real roll status for real legs, at the example IPS's windows.

        ``tests.test_analysis.test_roll_by`` pins the same leg shapes
        against the planner; here they only need to be real records.
        """
        from ..test_analysis import test_roll_by as shapes

        shapes._convexity(monkeypatch, shapes._IN_BAND)
        return evaluate_roll_status(shapes._book(*legs), shapes._ips())

    def test_the_review_leg_reads_roll_by_its_window_date(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ..test_analysis import test_roll_by as shapes

        days = shapes._buffer_days()
        records = self._real_records(monkeypatch, shapes._put(days=days))
        opens = days_from_today(days).date() - timedelta(days=180)

        digest = build_weekly_digest(
            report=_make_report(),
            roll_records=records,
            as_of=_AS_OF,
            ips_triggers=shapes._ips().triggers,
        )

        (row,) = digest.roll_legs
        assert row.verdict == "REVIEW"
        assert row.action == f"ROLL BY {opens.isoformat()}"
        assert (
            "approaching the roll window (opens at 180d; review starts at 270d)"
        ) in row.reason
        markdown = render_weekly_digest_markdown(digest)
        html = render_weekly_digest_html(digest)
        assert f"| REVIEW | ROLL BY {opens.isoformat()} |" in markdown
        assert f"<td>ROLL BY {opens.isoformat()}</td>" in html
        assert digest.snapshot.worst_roll_action == row.action

    def test_a_dated_leg_beside_a_roll_leg_reports_the_roll(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The digest reduces verdicts; an action never outranks one."""
        from ..test_analysis import test_roll_by as shapes

        dated = shapes._put(days=233, strike=5_300.0)
        rolling = shapes._put(days=150, strike=5_700.0)
        prior = replace(_prior_snapshot(), worst_roll_verdict="HOLD")

        for legs in ((dated, rolling), (rolling, dated)):
            records = self._real_records(monkeypatch, *legs)
            digest = build_weekly_digest(
                report=_make_report(within_budget=True),
                roll_records=records,
                history=(prior,),
                as_of=_AS_OF,
                ips_triggers=shapes._ips().triggers,
            )

            crossing = _worst_roll_crossing(prior, digest.snapshot)
            assert digest.snapshot.worst_roll_verdict == "ROLL"
            assert digest.snapshot.worst_roll_leg == "PUT 5,700"
            assert digest.snapshot.worst_roll_action == "ROLL NOW"
            assert crossing is not None
            assert crossing.detail.startswith("HOLD \u2192 ROLL (PUT 5,700")
            assert "ROLL BY" not in crossing.detail
            # The headline names the roll leg, never the dated one. Since
            # #472 a leg standing at ROLL NOW is a headline state of its own
            # and outranks the crossing that used to carry it ("ACTION:
            # Worst roll verdict"); the crossing is still in the diff above.
            assert digest.headline == "ACTION: PUT 5,700 ROLL NOW (1st week)"
            assert "ROLL BY" not in digest.headline
            # Both legs are still listed, each with its own action.
            actions = {row.leg: row.action for row in digest.roll_legs}
            assert actions["PUT 5,700"] == "ROLL NOW"
            assert str(actions["PUT 5,300"]).startswith("ROLL BY")

    def test_two_review_legs_name_the_dated_one_whichever_is_listed_first(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A tie at one verdict goes to the more urgent action, not the order.

        A rally-only REVIEW with convexity in band is ``CHECKED`` (nothing to
        do); a time REVIEW is ``ROLL BY <date>``. Both are REVIEW, and the
        digest's worst leg used to be whichever came first in the book.
        """
        from ..test_analysis import test_roll_by as shapes

        checked = shapes._put(days=400, strike=4_500.0)
        dated = shapes._put(days=233, strike=5_300.0)
        prior = replace(_prior_snapshot(), worst_roll_verdict="HOLD")

        for legs in ((checked, dated), (dated, checked)):
            records = self._real_records(monkeypatch, *legs)
            assert {r.verdict.value for r in records} == {"REVIEW"}
            digest = build_weekly_digest(
                report=_make_report(within_budget=True),
                roll_records=records,
                history=(prior,),
                as_of=_AS_OF,
                ips_triggers=shapes._ips().triggers,
            )

            assert digest.snapshot.worst_roll_verdict == "REVIEW"
            assert digest.snapshot.worst_roll_leg == "PUT 5,300"
            assert str(digest.snapshot.worst_roll_action).startswith(
                "ROLL BY",
            )

    def test_without_the_ips_a_tie_is_left_to_portfolio_order(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ..test_analysis import test_roll_by as shapes

        records = self._real_records(
            monkeypatch,
            shapes._put(days=400, strike=4_500.0),
            shapes._put(days=233, strike=5_300.0),
        )

        digest = build_weekly_digest(
            report=_make_report(),
            roll_records=records,
            as_of=_AS_OF,
        )

        assert digest.snapshot.worst_roll_leg == "PUT 4,500"

    def test_a_digest_built_without_the_ips_carries_no_action(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ..test_analysis import test_roll_by as shapes

        records = self._real_records(monkeypatch, shapes._put(days=233))

        digest = build_weekly_digest(
            report=_make_report(),
            roll_records=records,
            as_of=_AS_OF,
        )

        assert digest.roll_legs[0].action is None
        assert digest.snapshot.worst_roll_action is None
        assert "| REVIEW | \u2014 |" in render_weekly_digest_markdown(digest)

    def test_a_hold_leg_and_an_expired_leg_carry_no_action(self) -> None:
        records = [
            _roll_record(RollVerdict.HOLD, strike=4150.0),
            _roll_record(RollVerdict.EXPIRED, strike=234.0),
        ]

        digest = build_weekly_digest(
            report=_make_report(),
            roll_records=records,
            as_of=_AS_OF,
            ips_triggers=self._TRIGGERS,
        )

        assert [row.action for row in digest.roll_legs] == [None, None]

    def test_the_production_path_passes_the_ips_to_the_builder(
        self,
        seeded_export_dir: _MainFixture,
    ) -> None:
        """build_and_render hands the builder the IPS triggers (#461).

        The seeded book has no leg in a REVIEW or ROLL state, so the rows
        cannot show it carrying an action; what must not regress is that the
        production caller asks at all. Without the argument every real digest
        would print "\u2014" in the Action column and nothing else would fail.
        """
        from deltadewa.analysis.roll_planner import leg_action_label
        from deltadewa.reporting.weekly_report import build_and_render
        from deltadewa.state import ProgramState

        state = ProgramState.load(
            seeded_export_dir.export_dir,
            ips_path=_EXAMPLE_IPS_YAML,
        )
        ips = state.ips_config
        assert ips is not None

        with patch.object(
            weekly_report_module,
            "build_weekly_digest",
            wraps=weekly_report_module.build_weekly_digest,
        ) as spy:
            rendered = build_and_render(
                state=state,
                ips_config=ips,
                as_of=_AS_OF,
                period_label="Week of 2026-08-05",
                export_dir=seeded_export_dir.export_dir,
            )

        assert spy.call_args.kwargs["ips_triggers"] == ips.triggers
        assert [row.action for row in rendered.digest.roll_legs] == [
            leg_action_label(record, ips_triggers=ips.triggers)
            for record in evaluate_roll_status(state.portfolio, ips)
        ]


class TestTheDigestsDataQualityLineNamesTheAlarm:
    """#462, rendered: a prior STALE with the alarm off, STALE with it on."""

    def test_the_rendered_line_does_not_read_stale_to_stale(self) -> None:
        prior = replace(
            _prior_snapshot(),
            data_quality="STALE",
            data_quality_alarm=False,
        )
        report = _make_report(
            data_quality="STALE",
            needs_alarm=True,
            within_budget=True,
        )

        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            history=(prior,),
            as_of=_AS_OF,
        )
        markdown = render_weekly_digest_markdown(digest)
        html = render_weekly_digest_html(digest)

        assert "- **Data quality:** alarm raised\n" in markdown
        assert "alarm raised" in html
        assert "STALE \u2192 STALE" not in markdown
        assert "STALE \u2192 STALE" not in html


class TestDigestNamesTheLegAndReason:
    """#374: the digest is the surface a partner reads — it must explain."""

    def test_crossing_names_the_worst_leg_and_reason(self) -> None:
        report = _make_report()
        records = [
            _roll_record(
                RollVerdict.ROLL,
                strike=4150.0,
                reason="28d to maturity — inside the 180d roll window",
            ),
        ]
        prior = replace(_prior_snapshot(), worst_roll_verdict="HOLD")

        digest = build_weekly_digest(
            report=report,
            roll_records=records,
            as_of=_AS_OF,
            history=(prior,),
        )
        rendered = render_weekly_digest_markdown(digest)

        crossing = next(
            c for c in digest.diff.crossings if c.label == "Worst roll verdict"
        )
        assert "PUT 4,150" in crossing.detail
        assert "28d to maturity" in crossing.detail
        assert "PUT 4,150" in rendered

    def test_per_leg_table_lists_every_leg(self) -> None:
        report = _make_report()
        records = [
            _roll_record(RollVerdict.HOLD, strike=4150.0),
            _roll_record(RollVerdict.EXPIRED, strike=234.0),
        ]

        digest = build_weekly_digest(
            report=report,
            roll_records=records,
            as_of=_AS_OF,
        )
        markdown = render_weekly_digest_markdown(digest)
        html = render_weekly_digest_html(digest)

        assert "Roll status by leg" in markdown
        assert "PUT 4,150" in markdown
        assert "PUT 234" in markdown
        assert "EXPIRED" in markdown
        assert "Roll status by leg" in html
        assert "PUT 234" in html

    def test_empty_book_renders_no_roll_table(self) -> None:
        """Degenerate case: nothing to tabulate, so no empty table."""
        digest = build_weekly_digest(
            report=_make_report(),
            roll_records=(),
            as_of=_AS_OF,
        )

        assert "Roll status by leg" not in render_weekly_digest_markdown(
            digest,
        )

    def test_reason_ticking_down_is_not_a_crossing(self) -> None:
        """The whole reason attribution is carried, not diffed.

        A day count moves every week. If it were part of the diffed field
        an unchanged book would report a threshold crossing every Monday.
        """
        report = _make_report()
        prior_digest = build_weekly_digest(
            report=report,
            roll_records=[
                _roll_record(RollVerdict.ROLL, reason="30d to maturity"),
            ],
            as_of=_AS_OF,
        )
        current = build_weekly_digest(
            report=report,
            roll_records=[
                _roll_record(RollVerdict.ROLL, reason="23d to maturity"),
            ],
            as_of=_AS_OF,
            history=(prior_digest.snapshot,),
        )

        labels = [c.label for c in current.diff.crossings]
        assert "Worst roll verdict" not in labels

    def test_a_leg_expiring_is_reported_as_its_own_crossing(self) -> None:
        """Otherwise ROLL -> N/A reads as the problem solving itself."""
        report = _make_report()
        prior_digest = build_weekly_digest(
            report=report,
            roll_records=[_roll_record(RollVerdict.ROLL)],
            as_of=_AS_OF,
        )
        current = build_weekly_digest(
            report=report,
            roll_records=[_roll_record(RollVerdict.EXPIRED)],
            as_of=_AS_OF,
            history=(prior_digest.snapshot,),
        )

        details = {c.label: c.detail for c in current.diff.crossings}
        assert details["Worst roll verdict"].endswith("ROLL → N/A")
        assert "0 → 1" in details["Expired legs"]


class TestBuildWeeklyDigest:
    """build_weekly_digest() — pure assembly."""

    def test_first_run_uses_nominal_week_and_zero_prior_cumulative(
        self,
    ) -> None:
        report = _make_report()

        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        assert digest.elapsed_days == 7
        assert digest.snapshot.first_as_of == _AS_OF
        assert digest.weekly_carry_cost == pytest.approx(
            digest.snapshot.cumulative_carry_cost,
        )
        assert digest.diff.is_first_run is True

    def test_subsequent_run_integrates_over_actual_elapsed_days(self) -> None:
        report = _make_report()
        prior = _prior_snapshot()

        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            history=(prior,),
            as_of=_AS_OF,
        )

        assert digest.elapsed_days == (_AS_OF - _PRIOR_AS_OF).days
        expected_weekly_cost = 73_000.0 / 365.0 * digest.elapsed_days
        assert digest.weekly_carry_cost == pytest.approx(expected_weekly_cost)
        assert digest.snapshot.cumulative_carry_cost == pytest.approx(
            prior.cumulative_carry_cost + expected_weekly_cost,
        )
        assert digest.snapshot.first_as_of == _FIRST_AS_OF

    def test_headline_no_action_when_no_crossings(self) -> None:
        report = _make_report(within_budget=True)
        prior = _prior_snapshot()

        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            history=(replace(prior, worst_roll_verdict="N/A"),),
            as_of=_AS_OF,
        )

        assert digest.headline == "NO ACTION"

    def test_headline_action_names_first_crossing(self) -> None:
        # Compliant on both sides (a BREACH would otherwise outrank this,
        # #296) — the crossing here is the decision verdict changing,
        # which prior's "MAINTAIN" doesn't match.
        report = _make_report(
            within_budget=True,
            decision=_make_decision("MONETIZE"),
        )

        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            history=(_prior_snapshot(),),
            as_of=_AS_OF,
        )

        assert digest.headline.startswith("ACTION: ")

    def test_headline_stale_prefix_when_data_quality_worse_than_cached(
        self,
    ) -> None:
        report = _make_report(data_quality="STALE", within_budget=True)

        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        assert digest.headline.startswith("STALE DATA — ")


def _snapshot_with_carry_failing(
    as_of: date, *, passes: bool
) -> WeeklySnapshot:
    """A hand-built WeeklySnapshot varying only the carry-cost row's pass."""
    return replace(
        _prior_snapshot(),
        as_of=as_of,
        within_budget=passes,
        ips_compliance_all_pass=passes,
        ips_compliance_rows=(
            ("Annual carry cost", passes),
            ("Crash convexity (-25% shock)", True),
        ),
    )


class TestStandingBreachHeadline:
    """#296: a compliance breach outranks a crossing and carries a count."""

    def test_keeps_announcing_with_no_crossings(self) -> None:
        report = _make_report(within_budget=False)
        history = (
            _snapshot_with_carry_failing(date(2026, 7, 22), passes=False),
            _snapshot_with_carry_failing(_PRIOR_AS_OF, passes=False),
        )

        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            history=history,
            as_of=_AS_OF,
        )

        assert digest.headline.startswith("BREACH")
        assert digest.headline != "NO ACTION"

    def test_count_tracks_the_run(self) -> None:
        report = _make_report(within_budget=False)

        one_week = (_snapshot_with_carry_failing(_PRIOR_AS_OF, passes=False),)
        digest_2nd = build_weekly_digest(
            report=report,
            roll_records=(),
            history=one_week,
            as_of=_AS_OF,
        )
        assert "2nd week" in digest_2nd.headline

        five_weeks = tuple(
            _snapshot_with_carry_failing(
                date(2026, 7, 1) + timedelta(days=7 * i),
                passes=False,
            )
            for i in range(4)
        )
        digest_5th = build_weekly_digest(
            report=report,
            roll_records=(),
            history=five_weeks,
            as_of=_AS_OF,
        )
        assert "5th week" in digest_5th.headline

    def test_a_passing_week_resets_the_count(self) -> None:
        report = _make_report(within_budget=False)
        history = (
            _snapshot_with_carry_failing(date(2026, 7, 15), passes=False),
            _snapshot_with_carry_failing(date(2026, 7, 22), passes=True),
            _snapshot_with_carry_failing(_PRIOR_AS_OF, passes=True),
        )

        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            history=history,
            as_of=_AS_OF,
        )

        assert "1st week" in digest.headline


class TestHeadlineMechanism:
    """_headline() directly — the invariant and the STALE-prefix compose."""

    def _snapshot(
        self,
        *,
        all_pass: bool,
        data_quality: str = "CACHED",
        needs_alarm: bool | None = None,
    ) -> WeeklySnapshot:
        if needs_alarm is None:
            needs_alarm = data_quality in _DEFAULT_STALE_OR_WORSE
        return replace(
            _prior_snapshot(),
            as_of=_AS_OF,
            data_quality=data_quality,
            data_quality_alarm=needs_alarm,
            ips_compliance_all_pass=all_pass,
            ips_compliance_rows=(
                ("Annual carry cost", all_pass),
                ("Crash convexity (-25% shock)", True),
            ),
        )

    def _compliance(self, *, all_pass: bool) -> IpsComplianceSection:
        return IpsComplianceSection(
            rows=(
                IpsComplianceRow(
                    metric="Annual carry cost",
                    target="≤ 1.00%",
                    actual="1.15%",
                    passes=all_pass,
                ),
                IpsComplianceRow(
                    metric="Crash convexity (-25% shock)",
                    target="15.0%\u201325.0%",
                    actual="19.0%",
                    passes=True,
                ),
            ),
            all_pass=all_pass,
        )

    @pytest.mark.parametrize(
        ("all_pass", "has_crossing"),
        [(True, False), (True, True), (False, False), (False, True)],
    )
    def test_no_action_implies_all_pass(
        self,
        all_pass: bool,
        has_crossing: bool,
    ) -> None:
        crossings = (
            (SnapshotChange(label="Decision verdict", detail="A → B"),)
            if has_crossing
            else ()
        )
        diff = SnapshotDiff(
            is_first_run=False,
            prior_as_of=_PRIOR_AS_OF,
            crossings=crossings,
            material_moves=(),
        )
        snapshot = self._snapshot(all_pass=all_pass)
        compliance = self._compliance(all_pass=all_pass)

        headline = _headline(diff, snapshot, compliance, ())

        if headline == "NO ACTION":
            assert all_pass is True

    @pytest.mark.parametrize(
        ("all_pass", "has_crossing"),
        [(True, False), (True, True), (False, False)],
    )
    def test_stale_prefix_composes_on_every_branch(
        self,
        all_pass: bool,
        has_crossing: bool,
    ) -> None:
        crossings = (
            (SnapshotChange(label="Decision verdict", detail="A → B"),)
            if has_crossing
            else ()
        )
        diff = SnapshotDiff(
            is_first_run=False,
            prior_as_of=_PRIOR_AS_OF,
            crossings=crossings,
            material_moves=(),
        )
        snapshot = self._snapshot(all_pass=all_pass, data_quality="STALE")
        compliance = self._compliance(all_pass=all_pass)

        headline = _headline(diff, snapshot, compliance, ())

        assert headline.startswith("STALE DATA — ")


class TestHeadlineForAnUnmeasuredMetric:
    """#433: nothing breached, one metric unmeasured: INCOMPLETE, not BREACH."""

    _CONVEXITY = "Crash convexity (-25% shock)"

    def _compliance(
        self,
        *,
        carry_passes: bool | None,
        convexity_passes: bool | None,
    ) -> IpsComplianceSection:
        rows = (
            IpsComplianceRow(
                metric="Annual carry cost",
                target="\u2264 1.00%",
                actual="0.50%",
                passes=carry_passes,
            ),
            IpsComplianceRow(
                metric=self._CONVEXITY,
                target="15.0%\u201325.0%",
                actual="\u2014",
                passes=convexity_passes,
            ),
        )
        return IpsComplianceSection(
            rows=rows,
            all_pass=all(r.passes is True for r in rows),
        )

    def _headline(
        self,
        compliance: IpsComplianceSection,
        *,
        crossings: tuple[SnapshotChange, ...] = (),
    ) -> str:
        snapshot = replace(
            _prior_snapshot(),
            as_of=_AS_OF,
            data_quality_alarm=False,
            ips_compliance_all_pass=compliance.all_pass,
            ips_compliance_rows=tuple(
                (r.metric, r.passes) for r in compliance.rows
            ),
        )
        diff = SnapshotDiff(
            is_first_run=False,
            prior_as_of=_PRIOR_AS_OF,
            crossings=crossings,
            material_moves=(),
        )
        return _headline(diff, snapshot, compliance, ())

    def test_nothing_failing_and_one_unmeasured_is_incomplete(self) -> None:
        headline = self._headline(
            self._compliance(carry_passes=True, convexity_passes=None),
        )

        assert headline == (
            f"INCOMPLETE: {self._CONVEXITY} could not be measured"
        )

    def test_incomplete_outranks_a_crossing_and_never_reads_no_action(
        self,
    ) -> None:
        headline = self._headline(
            self._compliance(carry_passes=True, convexity_passes=None),
            crossings=(SnapshotChange(label="Decision verdict", detail="A"),),
        )

        assert headline.startswith("INCOMPLETE")

    def test_a_breach_outranks_an_unmeasured_metric(self) -> None:
        headline = self._headline(
            self._compliance(carry_passes=False, convexity_passes=None),
        )

        assert headline.startswith("BREACH: Annual carry cost out of policy")


class TestMonitorUrl:
    """#319: the dashboard bookmark, built from BIND_ADDR (RUNBOOK §10)."""

    def test_unset_returns_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("BIND_ADDR", raising=False)

        assert _monitor_url() is None

    def test_blank_returns_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """An empty ``.env`` value reads as unset, not as a real address."""
        monkeypatch.setenv("BIND_ADDR", "")

        assert _monitor_url() is None

    def test_set_builds_the_monitor_link(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("BIND_ADDR", "198.51.100.1")

        assert _monitor_url() == "http://198.51.100.1:8050/monitor"


class TestFromHeader:
    """#319: a friendlier From display name, without changing the sender."""

    def test_default_display_name_when_unset(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("REPORT_EMAIL_FROM_NAME", raising=False)

        header = _from_header("hedge-program@example.com")

        assert header == "Weekly Hedge Digest <hedge-program@example.com>"

    def test_env_override(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("REPORT_EMAIL_FROM_NAME", "The Smith Family Hedge")

        header = _from_header("hedge-program@example.com")

        assert header == "The Smith Family Hedge <hedge-program@example.com>"

    def test_sending_address_itself_is_unchanged(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The relay must still see exactly the verified sender address —
        this only decorates what the recipient's inbox displays.
        """
        monkeypatch.delenv("REPORT_EMAIL_FROM_NAME", raising=False)

        header = _from_header("hedge-program@example.com")

        assert "hedge-program@example.com" in header


class TestFooterFacts:
    """#319: the digest footer for the non-technical reader."""

    def test_always_includes_version(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("BIND_ADDR", raising=False)

        facts = _footer_facts()

        assert any(fact.startswith("Running v") for fact in facts)

    def test_dashboard_fact_falls_back_without_bind_addr(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("BIND_ADDR", raising=False)

        facts = _footer_facts()

        dashboard_facts = [f for f in facts if f.startswith("Dashboard:")]
        assert len(dashboard_facts) == 1
        assert "http://" not in dashboard_facts[0]

    def test_dashboard_fact_links_when_bind_addr_set(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("BIND_ADDR", "198.51.100.1")

        facts = _footer_facts()

        assert "Dashboard: http://198.51.100.1:8050/monitor" in facts

    def test_continuity_line_names_the_two_week_signal(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("BIND_ADDR", raising=False)

        facts = _footer_facts()

        continuity_facts = [f for f in facts if "two weeks" in f]
        assert len(continuity_facts) == 1
        assert "continuity-planning" in continuity_facts[0]

    def test_glossary_covers_theta_convexity_and_ips(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Exactly the terms tied to sections that render on every
        digest (Cost, Protection, IPS Compliance) — see _GLOSSARY.
        """
        monkeypatch.delenv("BIND_ADDR", raising=False)

        facts = _footer_facts()

        assert any(f.startswith("Theta:") for f in facts)
        assert any(f.startswith("Convexity:") for f in facts)
        assert any(f.startswith("IPS:") for f in facts)


class TestLinkifyUrls:
    """#319 field test: a footer fact's bare URL must render as a real
    <a href> in HTML — plain text is invisible as a link the moment the
    digest is opened as a raw .html file, not viewed through a mail
    client's own auto-linkify pass.
    """

    def test_wraps_a_bare_url(self) -> None:
        text = "Dashboard: http://198.51.100.1:8050/monitor"

        result = _linkify_urls(text)

        assert result == (
            "Dashboard: "
            '<a href="http://198.51.100.1:8050/monitor">'
            "http://198.51.100.1:8050/monitor</a>"
        )

    def test_text_with_no_url_is_unchanged(self) -> None:
        text = "Theta: the ongoing daily cost of holding this hedge."

        assert _linkify_urls(text) == text

    def test_wraps_every_url_when_more_than_one(self) -> None:
        text = "See http://a.example.com and http://b.example.com too."

        result = _linkify_urls(text)

        assert result.count("<a href=") == 2


class TestGoldenMarkdown:
    """Byte-for-byte regression on a pinned, fully-injected digest."""

    def test_matches_golden_file(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # #319's footer reads BIND_ADDR/REPORT_EMAIL_FROM_NAME from the
        # environment — stripped here so this byte-for-byte comparison
        # can't depend on whatever a developer's or CI's ambient shell
        # happens to have set (the same reasoning
        # tests/test_ops/test_backup_exports.py's _run() strips
        # BACKUP_REMOTE/BACKUP_HEARTBEAT_URL for).
        monkeypatch.delenv("BIND_ADDR", raising=False)
        monkeypatch.delenv("REPORT_EMAIL_FROM_NAME", raising=False)
        report = _make_report()
        # Real roll records, not (): the per-leg roll table and the
        # attributed worst-roll crossing (#374) are digest output, so the
        # byte-goldened document has to contain them. Every rendered
        # string here is pinned by the fixture — the reasons are passed in
        # rather than derived — so this stays deterministic under the
        # clock-shift probe.
        digest = build_weekly_digest(
            report=report,
            roll_records=(
                _roll_record(
                    RollVerdict.ROLL,
                    strike=4150.0,
                    reason="28d to maturity — inside the 180d roll window",
                ),
                _roll_record(
                    RollVerdict.EXPIRED,
                    strike=234.0,
                    days_to_maturity=-30,
                    maturity=datetime(2026, 7, 28, tzinfo=UTC),
                ),
            ),
            history=(_prior_snapshot(),),
            as_of=_AS_OF,
            # The shipped example's triggers: the golden shows the plan's
            # action for the ROLL leg (#461), where the roll window is the
            # same 180 days the fixture's reason says.
            ips_triggers=load_ips_config(_EXAMPLE_IPS_YAML).triggers,
        )

        rendered = render_weekly_digest_markdown(digest)

        assert rendered == _GOLDEN_PATH.read_text(encoding="utf-8")


class TestRenderWeeklyDigestHtml:
    """render_weekly_digest_html() — smoke-tested, not byte-goldened."""

    def _digest(self, **report_kwargs: object):
        report = _make_report(**report_kwargs)  # type: ignore[arg-type]
        return build_weekly_digest(
            report=report,
            roll_records=(),
            history=(_prior_snapshot(),),
            as_of=_AS_OF,
        )

    def test_is_one_self_contained_document(self) -> None:
        html = render_weekly_digest_html(self._digest())

        assert html.startswith("<!DOCTYPE html>")
        assert html.count("<html") == 1
        assert html.count("</html>") == 1
        assert html.count("<body>") == 1

    def test_contains_headline_and_report_sections(self) -> None:
        # Default fixture is within_budget=False vs prior's True — a
        # compliance breach, which outranks a plain crossing (#296).
        html = render_weekly_digest_html(self._digest())

        assert "BREACH: Annual carry cost out of policy" in html
        assert "<h2>3. Market Context</h2>" in html
        assert "<h2>6. IPS Compliance</h2>" in html
        assert "<h2>7. Decision &amp; entry timing</h2>" in html

    def test_footer_renders_with_glossary_and_continuity_note(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """#319: the footer is real HTML markup, not silently dropped."""
        monkeypatch.delenv("BIND_ADDR", raising=False)

        html = render_weekly_digest_html(self._digest())

        assert "<footer>" in html
        assert "</footer>" in html
        assert 'class="note"' in html
        assert "Theta:" in html
        assert "two weeks" in html

    def test_continuity_annex_url_is_a_real_link(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Always present regardless of BIND_ADDR — must be clickable."""
        monkeypatch.delenv("BIND_ADDR", raising=False)

        html = render_weekly_digest_html(self._digest())

        assert (
            '<a href="https://qwertytam.github.io/deltadewa-handbook/'
            'part-7/continuity-planning/">' in html
        )

    def test_dashboard_url_is_a_real_link_when_bind_addr_set(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """#319 field test: a bare URL in a <p> is invisible as a link
        the moment the digest is opened as a raw .html file rather than
        a mail client that auto-linkifies plain text.
        """
        monkeypatch.setenv("BIND_ADDR", "198.51.100.1")

        html = render_weekly_digest_html(self._digest())

        assert (
            '<a href="http://198.51.100.1:8050/monitor">'
            "http://198.51.100.1:8050/monitor</a>" in html
        )


class TestStaleBanner:
    """The staleness banner fires on worse-than-CACHED, in both formats."""

    def test_markdown_caveat_absent_when_cached(self) -> None:
        report = _make_report(data_quality="CACHED", within_budget=True)
        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        md = render_weekly_digest_markdown(digest)

        assert "DATA QUALITY" not in md

    def test_markdown_caveat_present_when_stale(self) -> None:
        report = _make_report(data_quality="STALE", within_budget=True)
        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        md = render_weekly_digest_markdown(digest)

        assert "DATA QUALITY: STALE" in md

    def test_markdown_caveat_present_when_unavailable(self) -> None:
        report = _make_report(data_quality="UNAVAILABLE", within_budget=True)
        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        md = render_weekly_digest_markdown(digest)

        assert "DATA QUALITY: UNAVAILABLE" in md

    def test_html_caveat_present_when_stale(self) -> None:
        report = _make_report(data_quality="STALE", within_budget=True)
        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        html = render_weekly_digest_html(digest)

        assert 'class="caveat"' in html
        assert "STALE" in html

    def test_html_caveat_absent_when_cached(self) -> None:
        report = _make_report(data_quality="CACHED", within_budget=True)
        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        html = render_weekly_digest_html(digest)

        assert 'class="caveat"' not in html


class TestAgingHandEnteredDoesNotAlarm:
    """#398: a merely-AGING hand-entered input must not cry STALE DATA.

    ``combined_quality`` maps a hand-entered ``AGING`` input onto
    ``DataQuality.STALE`` (the same string a genuinely dead fetched feed
    produces), so these tests pin the case that string alone cannot
    distinguish: ``data_quality="STALE"`` with ``needs_alarm=False`` —
    the shape a real digest would build via
    ``analysis.provenance.assess_freshness`` when the fetched market
    data is healthy but a spot/rate/dividend/IV stamp is merely overdue.
    """

    def test_headline_carries_no_stale_prefix(self) -> None:
        report = _make_report(
            data_quality="STALE",
            needs_alarm=False,
            within_budget=True,
        )

        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        assert not digest.headline.startswith("STALE DATA — ")

    def test_markdown_caveat_is_absent(self) -> None:
        report = _make_report(
            data_quality="STALE",
            needs_alarm=False,
            within_budget=True,
        )
        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        md = render_weekly_digest_markdown(digest)

        assert "DATA QUALITY" not in md
        # Still shown in the embedded report's own table row — but
        # qualified, not a bare "STALE" that would itself read as an
        # alarm word (the false-green-auditor's finding on #398).
        assert "| Data quality | STALE (hand-entered input" in md

    def test_html_caveat_is_absent(self) -> None:
        report = _make_report(
            data_quality="STALE",
            needs_alarm=False,
            within_budget=True,
        )
        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        html = render_weekly_digest_html(digest)

        assert 'class="caveat"' not in html


class TestBackupHeartbeatCaveat:
    """The #252 backup-heartbeat caveat: rendered only when
    ``backup_heartbeat_warning`` is set, in both formats — same pattern
    as ``TestStaleBanner``'s DATA QUALITY banner.
    """

    def test_markdown_caveat_absent_by_default(self) -> None:
        report = _make_report(within_budget=True)
        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        md = render_weekly_digest_markdown(digest)

        assert "backup" not in md.lower()

    def test_markdown_caveat_present_when_warning_set(self) -> None:
        report = _make_report(within_budget=True)
        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
            backup_heartbeat_warning="Offsite backup heartbeat ping "
            "failed as of 2026-08-04T03:00:12Z",
        )

        md = render_weekly_digest_markdown(digest)

        assert (
            "Offsite backup heartbeat ping failed as of "
            "2026-08-04T03:00:12Z" in md
        )

    def test_html_caveat_absent_by_default(self) -> None:
        report = _make_report(within_budget=True)
        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        html = render_weekly_digest_html(digest)

        assert "backup" not in html.lower()

    def test_html_caveat_present_when_warning_set(self) -> None:
        report = _make_report(within_budget=True)
        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
            backup_heartbeat_warning="Offsite backup heartbeat ping failed",
        )

        html = render_weekly_digest_html(digest)

        assert html.count('class="caveat"') == 1
        assert "Offsite backup heartbeat ping failed" in html

    def test_both_caveats_can_render_together(self) -> None:
        report = _make_report(data_quality="STALE", within_budget=True)
        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
            backup_heartbeat_warning="Offsite backup heartbeat ping failed",
        )

        html = render_weekly_digest_html(digest)

        # program_report's own body also uses class="caveat" elsewhere
        # (unrelated to either banner), so assert both banners' own text
        # is present rather than an exact, brittle site-wide count.
        assert "DATA QUALITY: STALE" in html
        assert "Offsite backup heartbeat ping failed" in html


class TestReadBackupHeartbeatWarning:
    """_read_backup_heartbeat_warning() — the #252 status-file reader."""

    def test_missing_file_returns_none(self, tmp_path: Path) -> None:
        assert _read_backup_heartbeat_warning(tmp_path) is None

    def test_present_and_valid_returns_a_warning(
        self,
        tmp_path: Path,
    ) -> None:
        (tmp_path / ".backup-heartbeat-status.json").write_text(
            json.dumps(
                {
                    "failed_at": "2026-08-04T03:00:12Z",
                    "url_var": "BACKUP_HEARTBEAT_URL",
                },
            ),
        )

        warning = _read_backup_heartbeat_warning(tmp_path)

        assert warning is not None
        assert "2026-08-04T03:00:12Z" in warning
        assert "ops/backup-exports.sh" in warning

    def test_corrupt_file_returns_none(self, tmp_path: Path) -> None:
        (tmp_path / ".backup-heartbeat-status.json").write_text("not json")

        assert _read_backup_heartbeat_warning(tmp_path) is None

    def test_missing_expected_key_returns_none(self, tmp_path: Path) -> None:
        (tmp_path / ".backup-heartbeat-status.json").write_text(
            json.dumps({"unexpected": "shape"}),
        )

        assert _read_backup_heartbeat_warning(tmp_path) is None


class TestFirstRunRendering:
    """A first run states there's no baseline, in both formats."""

    def test_markdown_states_first_snapshot(self) -> None:
        report = _make_report(within_budget=True)
        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        md = render_weekly_digest_markdown(digest)

        assert "first snapshot" in md
        assert "Threshold crossings" not in md

    def test_html_states_first_snapshot(self) -> None:
        report = _make_report(within_budget=True)
        digest = build_weekly_digest(
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        html = render_weekly_digest_html(digest)

        assert "first snapshot" in html


class TestLoadSnapshotHistory:
    """load_snapshot_history() — every prior snapshot, oldest first."""

    def test_missing_dir_returns_empty(self, tmp_path: Path) -> None:
        assert load_snapshot_history(tmp_path, before=_AS_OF) == ()

    def test_returns_every_prior_oldest_first(self, tmp_path: Path) -> None:
        weekly_dir = tmp_path / "reports" / "weekly"
        weekly_dir.mkdir(parents=True)
        older = _prior_snapshot()
        newer = replace(older, as_of=date(2026, 8, 1))
        (weekly_dir / "snapshot-a.json").write_text(
            json.dumps(older.to_json_dict()),
        )
        (weekly_dir / "snapshot-b.json").write_text(
            json.dumps(newer.to_json_dict()),
        )

        result = load_snapshot_history(tmp_path, before=_AS_OF)

        assert [snap.as_of for snap in result] == [older.as_of, newer.as_of]

    def test_ignores_snapshots_on_or_after_before(self, tmp_path: Path) -> None:
        weekly_dir = tmp_path / "reports" / "weekly"
        weekly_dir.mkdir(parents=True)
        same_day = replace(_prior_snapshot(), as_of=_AS_OF)
        (weekly_dir / "snapshot-same.json").write_text(
            json.dumps(same_day.to_json_dict()),
        )

        assert load_snapshot_history(tmp_path, before=_AS_OF) == ()

    def test_skips_unreadable_files(self, tmp_path: Path) -> None:
        weekly_dir = tmp_path / "reports" / "weekly"
        weekly_dir.mkdir(parents=True)
        (weekly_dir / "snapshot-bad.json").write_text("not json")
        good = _prior_snapshot()
        (weekly_dir / "snapshot-good.json").write_text(
            json.dumps(good.to_json_dict()),
        )

        result = load_snapshot_history(tmp_path, before=_AS_OF)

        assert [snap.as_of for snap in result] == [good.as_of]


@dataclass
class _MainFixture:
    export_dir: Path


@pytest.fixture
def seeded_export_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> _MainFixture:
    """A tmp export dir with a real portfolio loaded, and an empty cache."""
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))
    exit_code = import_portfolio_main(
        [
            str(_EXAMPLE_PORTFOLIO),
            "--export-dir",
            str(tmp_path),
            "--ips-path",
            str(_EXAMPLE_IPS_YAML),
        ],
    )
    assert exit_code == 0
    return _MainFixture(export_dir=tmp_path)


class TestMainCli:
    """main() — refuses without policy/positions; writes + reuses snapshots."""

    def test_refuses_when_ips_missing(self, tmp_path: Path) -> None:
        exit_code = import_portfolio_main(
            [
                str(_EXAMPLE_PORTFOLIO),
                "--export-dir",
                str(tmp_path),
                "--ips-path",
                str(tmp_path / "does-not-exist-ips.yaml"),
            ],
        )
        assert exit_code == 0

        result = main(
            [
                "--export-dir",
                str(tmp_path),
                "--ips-path",
                str(tmp_path / "does-not-exist-ips.yaml"),
                "--as-of",
                "2026-08-05",
            ],
        )

        assert result == 1
        assert not (tmp_path / "reports" / "weekly").exists()

    def test_refuses_when_portfolio_empty(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))

        result = main(
            [
                "--export-dir",
                str(tmp_path),
                "--ips-path",
                str(_EXAMPLE_IPS_YAML),
                "--as-of",
                "2026-08-05",
            ],
        )

        assert result == 1
        assert not (tmp_path / "reports" / "weekly").exists()

    def test_writes_three_files_and_a_second_run_finds_the_prior(
        self,
        seeded_export_dir: _MainFixture,
    ) -> None:
        export_dir = seeded_export_dir.export_dir

        first_exit = main(
            [
                "--export-dir",
                str(export_dir),
                "--ips-path",
                str(_EXAMPLE_IPS_YAML),
                "--as-of",
                "2026-08-05",
            ],
        )
        assert first_exit == 0

        weekly_dir = export_dir / "reports" / "weekly"
        written = sorted(p.name for p in weekly_dir.iterdir())
        assert written == [
            "digest-2026-08-05.html",
            "digest-2026-08-05.md",
            "snapshot-2026-08-05.json",
        ]

        second_exit = main(
            [
                "--export-dir",
                str(export_dir),
                "--ips-path",
                str(_EXAMPLE_IPS_YAML),
                "--as-of",
                "2026-08-12",
            ],
        )
        assert second_exit == 0

        second_digest_md = (weekly_dir / "digest-2026-08-12.md").read_text(
            encoding="utf-8",
        )
        # A real prior was found — not the first-run message.
        assert "first snapshot" not in second_digest_md
        assert "Compared against the snapshot from 2026-08-05" in (
            second_digest_md
        )

    def test_surfaces_a_backup_heartbeat_failure_marker(
        self,
        seeded_export_dir: _MainFixture,
    ) -> None:
        """#252: main() reads ops/backup-exports.sh's status file and
        surfaces it in the written digest — the end-to-end path from a
        root cron failure to something a reader of the digest sees.
        """
        export_dir = seeded_export_dir.export_dir
        (export_dir / ".backup-heartbeat-status.json").write_text(
            json.dumps(
                {
                    "failed_at": "2026-08-04T03:00:12Z",
                    "url_var": "BACKUP_HEARTBEAT_URL",
                },
            ),
        )

        exit_code = main(
            [
                "--export-dir",
                str(export_dir),
                "--ips-path",
                str(_EXAMPLE_IPS_YAML),
                "--as-of",
                "2026-08-05",
            ],
        )
        assert exit_code == 0

        digest_md = (
            export_dir / "reports" / "weekly" / "digest-2026-08-05.md"
        ).read_text(encoding="utf-8")
        assert "Offsite backup heartbeat ping failed" in digest_md
        assert "2026-08-04T03:00:12Z" in digest_md


class TestMainSendEmail:
    """--send-email: opt-in delivery, exit 2 on any failure, ping on send."""

    def test_without_flag_never_sends_or_pings(
        self,
        seeded_export_dir: _MainFixture,
    ) -> None:
        """The existing (no --send-email) tests' behaviour, made explicit."""
        with (
            patch.object(weekly_report_module, "send_email") as mock_send,
            patch.object(weekly_report_module, "ping") as mock_ping,
        ):
            exit_code = main(
                [
                    "--export-dir",
                    str(seeded_export_dir.export_dir),
                    "--ips-path",
                    str(_EXAMPLE_IPS_YAML),
                    "--as-of",
                    "2026-08-05",
                ],
            )

        assert exit_code == 0
        mock_send.assert_not_called()
        mock_ping.assert_not_called()

    def test_missing_env_vars_exits_two_without_sending(
        self,
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("SMTP_HOST", raising=False)
        monkeypatch.delenv("SMTP_PORT", raising=False)
        monkeypatch.delenv("SMTP_USERNAME", raising=False)
        monkeypatch.delenv("SMTP_PASSWORD", raising=False)
        monkeypatch.delenv("REPORT_EMAIL_TO", raising=False)
        monkeypatch.delenv("REPORT_EMAIL_FROM", raising=False)

        with patch.object(weekly_report_module, "send_email") as mock_send:
            exit_code = main(
                [
                    "--export-dir",
                    str(seeded_export_dir.export_dir),
                    "--ips-path",
                    str(_EXAMPLE_IPS_YAML),
                    "--as-of",
                    "2026-08-05",
                    "--send-email",
                ],
            )

        assert exit_code == 2
        mock_send.assert_not_called()
        # The digest itself was still written — only delivery is missing.
        weekly_dir = seeded_export_dir.export_dir / "reports" / "weekly"
        assert (weekly_dir / "digest-2026-08-05.md").exists()

    def test_send_failure_exits_two_without_pinging(
        self,
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
        monkeypatch.setenv("SMTP_PORT", "587")
        monkeypatch.setenv("SMTP_USERNAME", "hedge-program@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "fake-smtp-password")
        monkeypatch.setenv("REPORT_EMAIL_TO", "ic@example.com")
        monkeypatch.setenv("REPORT_EMAIL_FROM", "hedge-program@example.com")
        monkeypatch.setenv("DIGEST_HEARTBEAT_URL", "https://hc-ping.com/x")

        with (
            patch.object(
                weekly_report_module,
                "send_email",
                side_effect=EmailDeliveryError("SMTP relay rejected the send"),
            ),
            patch.object(weekly_report_module, "ping") as mock_ping,
        ):
            exit_code = main(
                [
                    "--export-dir",
                    str(seeded_export_dir.export_dir),
                    "--ips-path",
                    str(_EXAMPLE_IPS_YAML),
                    "--as-of",
                    "2026-08-05",
                    "--send-email",
                ],
            )

        assert exit_code == 2
        mock_ping.assert_not_called()

    def test_successful_send_pings_the_digest_heartbeat(
        self,
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
        monkeypatch.setenv("SMTP_PORT", "587")
        monkeypatch.setenv("SMTP_USERNAME", "hedge-program@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "fake-smtp-password")
        monkeypatch.setenv("REPORT_EMAIL_TO", "ic@example.com")
        monkeypatch.setenv("REPORT_EMAIL_FROM", "hedge-program@example.com")
        monkeypatch.setenv("DIGEST_HEARTBEAT_URL", "https://hc-ping.com/x")

        with (
            patch.object(weekly_report_module, "send_email") as mock_send,
            patch.object(weekly_report_module, "ping") as mock_ping,
        ):
            exit_code = main(
                [
                    "--export-dir",
                    str(seeded_export_dir.export_dir),
                    "--ips-path",
                    str(_EXAMPLE_IPS_YAML),
                    "--as-of",
                    "2026-08-05",
                    "--send-email",
                ],
            )

        assert exit_code == 0
        mock_send.assert_called_once()
        message = mock_send.call_args.args[0]
        assert message.to_addr == "ic@example.com"
        # #319: the sending address is unchanged, wrapped with a
        # friendlier display name — see TestFromHeader for the helper
        # itself.
        assert message.from_addr == (
            "Weekly Hedge Digest <hedge-program@example.com>"
        )
        mock_ping.assert_called_once_with(
            "https://hc-ping.com/x",
            label="digest",
        )


class TestMainWithAFailingFeed:
    """9b: a fault reading or resolving the feed never costs the digest."""

    @staticmethod
    def _send_env(monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
        monkeypatch.setenv("SMTP_PORT", "587")
        monkeypatch.setenv("SMTP_USERNAME", "hedge-program@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "fake-smtp-password")
        monkeypatch.setenv("REPORT_EMAIL_TO", "ic@example.com")
        monkeypatch.setenv("REPORT_EMAIL_FROM", "hedge-program@example.com")
        monkeypatch.setenv("DIGEST_HEARTBEAT_URL", "https://hc-ping.com/x")

    def _run(
        self,
        seeded_export_dir: _MainFixture,
        ips_path: Path,
    ) -> tuple[int, object, object]:
        with (
            patch.object(weekly_report_module, "send_email") as mock_send,
            patch.object(weekly_report_module, "ping") as mock_ping,
        ):
            exit_code = main(
                [
                    "--export-dir",
                    str(seeded_export_dir.export_dir),
                    "--ips-path",
                    str(ips_path),
                    "--as-of",
                    "2026-08-05",
                    "--send-email",
                ],
            )
        return exit_code, mock_send, mock_ping

    def test_a_resolver_that_raises_still_sends_and_pings(
        self,
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._send_env(monkeypatch)
        ips = adopting_ips(seeded_export_dir.export_dir)

        def boom(**_kwargs: object) -> object:
            raise RuntimeError("resolver fault")

        monkeypatch.setattr("deltadewa.state.resolve_pricing_inputs", boom)
        monkeypatch.setattr(
            weekly_report_module,
            "read_only_provider_for",
            lambda _ips: FedProvider(),
        )

        exit_code, mock_send, mock_ping = self._run(seeded_export_dir, ips)

        assert exit_code == 0
        mock_send.assert_called_once()  # type: ignore[attr-defined]
        mock_ping.assert_called_once()  # type: ignore[attr-defined]

    def test_a_provider_that_cannot_be_built_still_sends_and_pings(
        self,
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._send_env(monkeypatch)
        ips = adopting_ips(seeded_export_dir.export_dir)
        calls: list[object] = []

        def broken(ips_config: object) -> object:
            # load() asks once and is refused; the build below must not
            # then depend on a provider that never existed.
            calls.append(ips_config)
            if len(calls) == 1:
                raise RuntimeError("cache directory unreadable")
            return FedProvider()

        monkeypatch.setattr(
            weekly_report_module,
            "read_only_provider_for",
            broken,
        )

        exit_code, mock_send, mock_ping = self._run(seeded_export_dir, ips)

        assert exit_code == 0
        mock_send.assert_called_once()  # type: ignore[attr-defined]
        mock_ping.assert_called_once()  # type: ignore[attr-defined]


class TestMainBuildFailure:
    """#364: build_and_render() raising exits 3, writes nothing, never pings."""

    def test_returns_three_and_writes_no_files(
        self,
        seeded_export_dir: _MainFixture,
    ) -> None:
        export_dir = seeded_export_dir.export_dir

        with (
            patch.object(
                weekly_report_module,
                "build_and_render",
                side_effect=RuntimeError("synthetic build failure"),
            ),
            patch.object(weekly_report_module, "ping") as mock_ping,
        ):
            exit_code = main(
                [
                    "--export-dir",
                    str(export_dir),
                    "--ips-path",
                    str(_EXAMPLE_IPS_YAML),
                    "--as-of",
                    "2026-08-05",
                ],
            )

        assert exit_code == 3
        weekly_dir = export_dir / "reports" / "weekly"
        # No digest md/html, and critically no snapshot — next week's
        # digest must still compare against last week's real snapshot.
        assert not weekly_dir.exists() or not any(weekly_dir.iterdir())
        mock_ping.assert_not_called()

    def test_send_email_sends_a_failure_alert(
        self,
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
        monkeypatch.setenv("SMTP_PORT", "587")
        monkeypatch.setenv("SMTP_USERNAME", "hedge-program@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "fake-smtp-password")
        monkeypatch.setenv("REPORT_EMAIL_TO", "ic@example.com")
        monkeypatch.setenv("REPORT_EMAIL_FROM", "hedge-program@example.com")
        monkeypatch.setenv("DIGEST_HEARTBEAT_URL", "https://hc-ping.com/x")

        with (
            patch.object(
                weekly_report_module,
                "build_and_render",
                side_effect=RuntimeError("synthetic build failure"),
            ),
            patch.object(weekly_report_module, "send_email") as mock_send,
            patch.object(weekly_report_module, "ping") as mock_ping,
        ):
            exit_code = main(
                [
                    "--export-dir",
                    str(seeded_export_dir.export_dir),
                    "--ips-path",
                    str(_EXAMPLE_IPS_YAML),
                    "--as-of",
                    "2026-08-05",
                    "--send-email",
                ],
            )

        assert exit_code == 3
        mock_send.assert_called_once()
        message = mock_send.call_args.args[0]
        assert "FAILED to build" in message.subject
        mock_ping.assert_not_called()

    def test_without_send_email_sends_no_alert(
        self,
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
        monkeypatch.setenv("SMTP_PORT", "587")
        monkeypatch.setenv("SMTP_USERNAME", "hedge-program@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "fake-smtp-password")
        monkeypatch.setenv("REPORT_EMAIL_TO", "ic@example.com")
        monkeypatch.setenv("REPORT_EMAIL_FROM", "hedge-program@example.com")

        with (
            patch.object(
                weekly_report_module,
                "build_and_render",
                side_effect=RuntimeError("synthetic build failure"),
            ),
            patch.object(weekly_report_module, "send_email") as mock_send,
            patch.object(weekly_report_module, "ping") as mock_ping,
        ):
            exit_code = main(
                [
                    "--export-dir",
                    str(seeded_export_dir.export_dir),
                    "--ips-path",
                    str(_EXAMPLE_IPS_YAML),
                    "--as-of",
                    "2026-08-05",
                ],
            )

        assert exit_code == 3
        mock_send.assert_not_called()
        mock_ping.assert_not_called()


class TestMainStateLoadFailure:
    """R-a.3: ProgramState.load() raising is guarded the same as #364.

    A blast-radius audit found ``ProgramState.load()`` sitting ahead of
    #364's guard, unwrapped — a raise there exited with Python's bare
    default (1), indistinguishable from ``_EXIT_REFUSED``'s documented
    meaning of a clean, expected refusal. These pin the widened guard:
    same exit code (3), same no-files/no-ping contract, same alert email
    as a ``build_and_render`` failure — not merely "no traceback escapes."
    """

    def test_returns_three_and_writes_no_files(
        self,
        seeded_export_dir: _MainFixture,
    ) -> None:
        export_dir = seeded_export_dir.export_dir

        with (
            patch.object(
                weekly_report_module.ProgramState,
                "load",
                side_effect=RuntimeError("synthetic state-load failure"),
            ),
            patch.object(weekly_report_module, "ping") as mock_ping,
        ):
            exit_code = main(
                [
                    "--export-dir",
                    str(export_dir),
                    "--ips-path",
                    str(_EXAMPLE_IPS_YAML),
                    "--as-of",
                    "2026-08-05",
                ],
            )

        assert exit_code == 3
        weekly_dir = export_dir / "reports" / "weekly"
        assert not weekly_dir.exists() or not any(weekly_dir.iterdir())
        mock_ping.assert_not_called()

    def test_send_email_sends_a_failure_alert(
        self,
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
        monkeypatch.setenv("SMTP_PORT", "587")
        monkeypatch.setenv("SMTP_USERNAME", "hedge-program@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "fake-smtp-password")
        monkeypatch.setenv("REPORT_EMAIL_TO", "ic@example.com")
        monkeypatch.setenv("REPORT_EMAIL_FROM", "hedge-program@example.com")
        monkeypatch.setenv("DIGEST_HEARTBEAT_URL", "https://hc-ping.com/x")

        with (
            patch.object(
                weekly_report_module.ProgramState,
                "load",
                side_effect=RuntimeError("synthetic state-load failure"),
            ),
            patch.object(weekly_report_module, "send_email") as mock_send,
            patch.object(weekly_report_module, "ping") as mock_ping,
        ):
            exit_code = main(
                [
                    "--export-dir",
                    str(seeded_export_dir.export_dir),
                    "--ips-path",
                    str(_EXAMPLE_IPS_YAML),
                    # No --as-of: state loading fails before as_of would
                    # normally be computed, so the alert must fall back to
                    # a default-timezone resolution rather than crashing.
                    "--send-email",
                ],
            )

        assert exit_code == 3
        mock_send.assert_called_once()
        message = mock_send.call_args.args[0]
        assert "FAILED to build" in message.subject
        mock_ping.assert_not_called()


class TestTheDigestGradesWhatTheStripGrades:
    """§6 of the digest and the /monitor strip are one verdict on one book.

    The digest assembles its own crash, carry and vega inputs in
    ``build_and_render`` (``reporting/`` may not import ``app/``), while the
    strip builds them in ``app/compliance.compliance_sections_at_ips_anchor``.
    ``compliance.py`` warns that a second copy of that glue is the drift it
    exists to prevent, and nothing compared them. This does, on the §4 golden
    book and on variants that change what each path has to handle (no
    underlying, a short leg, a doubled underlying), with the real IPS,
    through the digest's real build path.
    """

    @staticmethod
    def _flatten_underlying(state: object) -> None:
        state.portfolio.underlying_quantity = 0.0  # type: ignore[attr-defined]

    @staticmethod
    def _short_the_first_leg(state: object) -> None:
        leg = state.portfolio.positions[0]  # type: ignore[attr-defined]
        leg.quantity = -abs(leg.quantity)

    @staticmethod
    def _double_the_underlying(state: object) -> None:
        portfolio = state.portfolio  # type: ignore[attr-defined]
        portfolio.underlying_quantity = portfolio.underlying_quantity * 2.0

    @pytest.mark.parametrize(
        "variant",
        [
            None,
            "_flatten_underlying",
            "_short_the_first_leg",
            "_double_the_underlying",
        ],
        ids=["golden", "no-underlying", "short-leg", "double-underlying"],
    )
    def test_the_digests_compliance_rows_equal_the_strips(
        self,
        seeded_export_dir: _MainFixture,
        variant: str | None,
    ) -> None:
        from deltadewa.app.compliance import compliance_sections_at_ips_anchor
        from deltadewa.reporting.program_report import build_ips_compliance
        from deltadewa.reporting.weekly_report import build_and_render
        from deltadewa.state import ProgramState

        export_dir = seeded_export_dir.export_dir
        state = ProgramState.load(export_dir, ips_path=_EXAMPLE_IPS_YAML)
        ips = state.ips_config
        assert ips is not None
        if variant is not None:
            getattr(self, variant)(state)

        rendered = build_and_render(
            state=state,
            ips_config=ips,
            as_of=_AS_OF,
            period_label="Week of 2026-08-05",
            export_dir=export_dir,
        )
        strip = build_ips_compliance(
            *compliance_sections_at_ips_anchor(state.portfolio, ips),
        )

        digest_compliance = rendered.digest.report.ips_compliance
        assert digest_compliance.rows == strip.rows
        assert digest_compliance.standing is strip.standing
        assert digest_compliance.all_pass is strip.all_pass
