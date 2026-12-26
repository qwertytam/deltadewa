"""Tests for deltadewa.reporting.weekly_report."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from html import escape
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from deltadewa.analysis.book_changes import PeriodTrades, RollTotal
from deltadewa.analysis.breach_text import CARRY_BUDGET_KEY
from deltadewa.analysis.compliance import (
    ComplianceStanding,
    HedgeDirection,
    IpsComplianceRow,
    IpsComplianceSection,
)
from deltadewa.analysis.convexity_band import (
    ConvexityGrade,
    ConvexityGrading,
)
from deltadewa.analysis.decision_matrix import DecisionVerdict
from deltadewa.analysis.hedge_efficiency import EfficiencyVerdict
from deltadewa.analysis.market_environment import (
    HedgeCostVerdict,
    RegimeLabel,
    TermShape,
    VixBand,
)
from deltadewa.analysis.pricing_resolution import FeedAlarm
from deltadewa.analysis.queue_items import ItemSource, Level
from deltadewa.analysis.roll_status import (
    MoneynessDrift,
    RollStatusRecord,
    RollVerdict,
    TriggerReason,
    evaluate_roll_status,
)
from deltadewa.analysis.runs import roll_key
from deltadewa.app.import_portfolio import main as import_portfolio_main
from deltadewa.clock import describe_stamp, program_now
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.formatters.values import format_date
from deltadewa.ips_config import load_ips_config
from deltadewa.portfolio.position import OptionPosition
from deltadewa.reporting import queue_inputs as queue_inputs_module
from deltadewa.reporting import queue_render as queue_render_module
from deltadewa.reporting import weekly_report as weekly_report_module
from deltadewa.reporting.digest_glance import Glance
from deltadewa.reporting.email_smtp import EmailDeliveryError
from deltadewa.reporting.headline_numbers import HeadlineNumber
from deltadewa.reporting.program_report import (
    MARKET_TIMING_TITLE,
    CostSection,
    DecisionSection,
    MarketContextSection,
    MonetizationSection,
    ProgramReport,
    ProtectionSection,
    RealizedCarrySection,
    RealizedStatus,
    ReportHeader,
    ReturnFramingSection,
    VegaSection,
)
from deltadewa.reporting.readings import Reading
from deltadewa.reporting.weekly_report import (
    WeeklyDigest,
    _expired_leg_count,
    _footer_facts,
    _from_header,
    _linkify_urls,
    _monitor_url,
    _no_verdict_word,
    _read_backup_heartbeat_warning,
    _worst_roll_record,
    build_weekly_digest,
    main,
    render_weekly_digest_html,
    render_weekly_digest_markdown,
    render_weekly_report_html,
    render_weekly_report_markdown,
)
from deltadewa.reporting.weekly_snapshot import (
    SnapshotDiff,
    WeeklySnapshot,
    _worst_roll_crossing,
    load_snapshot_history,
)
from deltadewa.valuation import OptionValuation
from tests.clock_helpers import days_from_today, program_date
from tests.feed_fixtures import FedProvider, feed_ips
from tests.queue_helpers import (
    CARRY,
    NO_QUEUE,
    feed_down,
    ledger,
    queue_of,
    row,
)
from tests.state_helpers import FlatFeedState, patch_flat_state

if TYPE_CHECKING:
    from deltadewa.analysis.queue_items import QueueOutcome

_NEW_YORK = ZoneInfo("America/New_York")
_GOLDEN_PATH = Path(__file__).parent / "goldens" / "weekly_digest.md"
_REPORT_GOLDEN_PATH = Path(__file__).parent / "goldens" / "weekly_report.md"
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

#: The one instant this module's crafted dates hang from (#600). Pinned, so
#: the golden does not move; every date is read from it through
#: ``tests/clock_helpers.py``, so none is set beside a reading of the real
#: clock. A test that prices on today instead takes all its dates from today.
_NOW = datetime(2026, 8, 5, 16, tzinfo=UTC)


def _day(offset: int = 0) -> date:
    """Return the crafted report day, moved by *offset* days."""
    return days_from_today(offset, now=_NOW).date()


def _today(offset: int = 0) -> date:
    """Return the program's real day, moved by *offset* days."""
    return days_from_today(offset).date()


_AS_OF = _day()
_PRIOR_AS_OF = _day(-7)
_FIRST_AS_OF = _day(-35)

#: The feed alarm a stale report carries: four sessions past the limit.
_FEED_DOWN = FeedAlarm(priced=True, sessions=4, session=_day(-6))
_FEED_DOWN_PREFIX = "PRICING FEED DOWN (4 sessions old) — "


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
    feed_down: bool = False,
    within_budget: bool = False,
    decision: DecisionSection | None = None,
) -> ProgramReport:
    return ProgramReport(
        header=ReportHeader(
            program_name="SPX Tail Hedge",
            instrument="SPX",
            period_label=f"Week of {_AS_OF}",
            as_of=_AS_OF,
        ),
        cost=CostSection(
            total_theta_annual=-73_000.0,
            book_notional=20_000_000.0,
            carry_pct_of_notional=1.15,
            budget_annual_pct=1.0,
            within_budget=within_budget,
            unpriced_lots=0,
            earned_pct_of_notional=0.0,
            long_theta_annual=-73_000.0,
            short_theta_annual=0.0,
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
            market_readings_quality="CACHED",
            alarm=_FEED_DOWN if feed_down else None,
            freshness=(
                _FEED_DOWN.sentence
                if feed_down
                else f"Prices from the {_day(-1)} close."
            ),
            skew_lookback_days=252,
            priced_session=_day(-1),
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
                    band_key="budget.annual_carry_pct",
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
        carry_since=_FIRST_AS_OF,
        market_readings_quality="LIVE",
        feed_alarm=False,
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
        roll_now_keys=None,
        unpriced_lots=0,
    )


def _read_golden(path: Path) -> str:
    """Read a golden document, or fail naming what to regenerate."""
    return path.read_text(encoding="utf-8")


def _golden_glance() -> Glance:
    """Return invented zone-2 readings, last week's values beside them.

    The real readings are built from a book in ``test_digest_glance``; here
    the figures are pinned by hand so the golden holds only the layout.
    """
    fail, passed = ComplianceStanding.FAIL, ComplianceStanding.PASS
    cards = (
        Reading(
            "carry",
            "Carry",
            "t",
            "1.15%",
            1.15,
            fail,
            "\u2264 1.00% of notional a year",
            metric="Annual carry cost",
            edge=1.0,
        ),
        Reading(
            "convexity",
            "Convexity",
            "t",
            "19%",
            19.0,
            passed,
            "15.0\u201325.0% of book",
            metric="Crash convexity",
            edge=15.0,
        ),
        Reading(
            "vega",
            "Vega sufficiency",
            "t",
            "2.5%",
            2.5,
            passed,
            "1.5\u20134.0% per +10 vol pts",
            metric="Vega sufficiency",
            edge=1.5,
        ),
        Reading(
            "efficiency",
            "Efficiency",
            "t",
            "4.2\u00d7",
            4.2,
            EfficiencyVerdict.ACCEPTABLE,
            "3\u20136\u00d7",
            edge=3.0,
        ),
        Reading(
            "net-loss",
            "Net loss",
            "t",
            "6.0%",
            6.0,
            passed,
            "\u2264 15% of book",
            metric="Net loss",
            edge=15.0,
        ),
    )
    market = (
        Reading("vix", "VIX regime", "t", "22.0", 22.0, VixBand.INSIDE, ""),
        Reading(
            "skew",
            "Skew",
            "t",
            "45th percentile (trailing 1 year)",
            0.45,
            RegimeLabel.NORMAL,
            "",
        ),
        Reading(
            "term", "Forward volatility", "t", "", 20.0, TermShape.CONTANGO, ""
        ),
        Reading(
            "cost",
            "Price of protection now",
            "t",
            "",
            None,
            HedgeCostVerdict.FAIR,
            "",
        ),
        Reading(
            "timing",
            "Market timing",
            "t",
            "",
            None,
            DecisionVerdict.MAINTAIN,
            "",
        ),
    )
    return Glance(
        cards=cards,
        market=market,
        priors={
            "carry": "1.0%",
            "convexity": "18%",
            "vix": "NORMAL",
            "skew": "40th",
            "cost": "FAIR",
            "timing": "MAINTAIN",
        },
        first_run=False,
        answer="4 of 5 inside their bands. Outside: carry.",
    )


def _golden_trades() -> PeriodTrades:
    """Return one invented roll and one invented purchase."""
    return PeriodTrades(
        rolls=(
            RollTotal(
                roll_id="r1",
                when=_AS_OF - timedelta(days=2),
                recorded_at=datetime(2026, 8, 3, 15, 0, tzinfo=UTC),
                paid=5_000.0,
                received=3_000.0,
                fees=20.0,
                net=-2_020.0,
                since_last_mark=False,
            ),
        ),
        others=("Bought 1 contract of PUT 4,000 at $12.00, fees $2.00",),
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

    Valued on the module's crafted day, with ``maturity`` *days_to_maturity*
    from it unless given. ``expired_reason`` renders the expiry *date*, so
    one read from the real clock would re-write the golden every day.
    """
    option = OptionValuation(
        spot_price=5000.0,
        strike_price=strike,
        maturity_date=(
            maturity
            if maturity is not None
            else days_from_today(days_to_maturity, now=_NOW)
        ),
        valuation_date=program_date(now=_NOW),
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
        time_trigger=trigger,
        # Convexity is within its band below, so its trigger cannot have
        # fired; an expired leg's three are un-run alike.
        convexity_trigger=(
            trigger
            if verdict is RollVerdict.EXPIRED
            else TriggerReason(
                RollVerdict.HOLD,
                reason="18.0% convexity vs 10-20% band",
            )
        ),
        rally_trigger=trigger,
    )


class TestWorstRollRecordExcludesExpired:
    """#373/#374: EXPIRED has no severity, so it cannot win the reduction."""

    def test_expired_never_outranks_a_real_roll(self) -> None:
        records = [
            _roll_record(RollVerdict.EXPIRED, strike=150.0),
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

    @pytest.mark.parametrize(
        ("records", "unpriced", "word"),
        [
            ([], 0, "no positions"),
            ([_roll_record(RollVerdict.EXPIRED)] * 2, 0, "all legs expired"),
            ([], 3, "nothing priced"),
        ],
    )
    def test_each_reason_for_no_verdict_has_its_own_word(
        self,
        records: list,
        unpriced: int,
        word: str,
    ) -> None:
        """One stored word per reason, never one word for three states."""
        assert _no_verdict_word(records, unpriced) == word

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

    def test_the_snapshot_records_the_roll_now_keys(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The run counter's input is the queue's own reading of ROLL NOW."""
        from ..test_analysis import test_roll_by as shapes

        rolling = shapes._put(days=150, strike=5_700.0)
        records = self._real_records(monkeypatch, rolling)
        queue = queue_of(shapes._ips(), records=records)

        digest = build_weekly_digest(
            queue=queue,
            report=_make_report(within_budget=True),
            roll_records=records,
            as_of=_today(),
            ips_triggers=shapes._ips().triggers,
        )

        # Two routes to "which legs are at ROLL NOW": the queue's Do-this roll
        # items, and the snapshot's keys. Referee: they are the same set.
        queued = tuple(
            item.key
            for item in queue.top(Level.DO)
            if item.source is ItemSource.ROLL
        )
        assert queued
        assert digest.snapshot.roll_now_keys == queued
        assert digest.snapshot.roll_now_keys == (
            roll_key(None, rolling.position_id),
        )

    def test_the_review_leg_reads_roll_by_its_window_date(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ..test_analysis import test_roll_by as shapes

        days = shapes._buffer_days()
        records = self._real_records(monkeypatch, shapes._put(days=days))
        opens = shapes._opens(days)

        digest = build_weekly_digest(
            queue=NO_QUEUE,
            report=_make_report(),
            roll_records=records,
            as_of=_today(),
            ips_triggers=shapes._ips().triggers,
        )

        (row,) = digest.roll_legs
        assert row.word == f"ROLL BY {format_date(opens)}"
        assert row.action == f"ROLL BY {format_date(opens)}"
        assert (
            f"approaching the roll window ({shapes._window_sentence(days)})"
        ) in row.reason
        markdown = render_weekly_report_markdown(digest)
        html = render_weekly_report_html(digest)
        assert f"| ROLL BY {format_date(opens)} | PUT " in markdown
        assert f"<td>ROLL BY {format_date(opens)}</td>" in html
        assert digest.snapshot.worst_roll_action == row.action

    def test_a_dated_leg_beside_a_roll_leg_reports_the_roll(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The digest reduces verdicts; an action never outranks one."""
        from ..test_analysis import test_roll_by as shapes

        dated = shapes._put(days=233, strike=5_300.0)
        rolling = shapes._put(days=150, strike=5_700.0)
        prior = replace(
            _prior_snapshot(),
            as_of=_today(-7),
            carry_since=_today(-35),
            worst_roll_verdict="HOLD",
        )

        for legs in ((dated, rolling), (rolling, dated)):
            records = self._real_records(monkeypatch, *legs)
            digest = build_weekly_digest(
                queue=NO_QUEUE,
                report=_make_report(within_budget=True),
                roll_records=records,
                history=(prior,),
                as_of=_today(),
                ips_triggers=shapes._ips().triggers,
            )

            crossing = _worst_roll_crossing(prior, digest.snapshot)
            assert digest.snapshot.worst_roll_verdict == "ROLL"
            assert digest.snapshot.worst_roll_leg == "PUT 5,700"
            assert digest.snapshot.worst_roll_action == "ROLL NOW"
            assert crossing is not None
            assert crossing.label == "Worst leg's plan action"
            assert crossing.detail.endswith(")")
            assert crossing.detail.split(" (")[0].endswith("→ ROLL NOW")
            assert "ROLL BY" not in crossing.detail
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
        prior = replace(
            _prior_snapshot(),
            as_of=_today(-7),
            carry_since=_today(-35),
            worst_roll_verdict="HOLD",
        )

        for legs in ((checked, dated), (dated, checked)):
            records = self._real_records(monkeypatch, *legs)
            assert {r.verdict.value for r in records} == {"REVIEW"}
            digest = build_weekly_digest(
                queue=NO_QUEUE,
                report=_make_report(within_budget=True),
                roll_records=records,
                history=(prior,),
                as_of=_today(),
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
            queue=NO_QUEUE,
            report=_make_report(),
            roll_records=records,
            as_of=_today(),
        )

        assert digest.snapshot.worst_roll_leg == "PUT 4,500"

    def test_a_digest_built_without_the_ips_carries_no_action(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ..test_analysis import test_roll_by as shapes

        records = self._real_records(monkeypatch, shapes._put(days=233))

        digest = build_weekly_digest(
            queue=NO_QUEUE,
            report=_make_report(),
            roll_records=records,
            as_of=_today(),
        )

        assert digest.roll_legs[0].action is None
        assert digest.snapshot.worst_roll_action is None
        assert "| \u2014 | PUT " in render_weekly_report_markdown(digest)

    def test_a_hold_leg_and_an_expired_leg_carry_no_action(self) -> None:
        records = [
            _roll_record(RollVerdict.HOLD, strike=4150.0),
            _roll_record(RollVerdict.EXPIRED, strike=150.0),
        ]

        digest = build_weekly_digest(
            queue=NO_QUEUE,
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

        state = FlatFeedState.load(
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
                period_label=f"Week of {_AS_OF}",
                export_dir=seeded_export_dir.export_dir,
            )

        assert spy.call_args.kwargs["ips_triggers"] == ips.triggers
        assert [row.action for row in rendered.digest.roll_legs] == [
            leg_action_label(record, ips_triggers=ips.triggers)
            for record in evaluate_roll_status(state.portfolio, ips)
        ]


class TestTheFeedAlarmIsACrossing:
    """The feed going down since last week is a crossing; staying is not."""

    def test_going_down_is_named_in_both_formats(self) -> None:
        digest = build_weekly_digest(
            queue=NO_QUEUE,
            report=_make_report(feed_down=True, within_budget=True),
            roll_records=(),
            history=(_prior_snapshot(),),
            as_of=_AS_OF,
        )
        markdown = render_weekly_digest_markdown(digest)

        assert "- **Pricing feed:** current → down\n" in markdown
        assert "current → down" in render_weekly_digest_html(digest)

    def test_an_unrecorded_prior_alarm_is_not_a_crossing(self) -> None:
        """A snapshot converted from 2.x recorded no feed alarm."""
        digest = build_weekly_digest(
            queue=NO_QUEUE,
            report=_make_report(feed_down=True, within_budget=True),
            roll_records=(),
            history=(replace(_prior_snapshot(), feed_alarm=None),),
            as_of=_AS_OF,
        )

        assert not any(c.label == "Pricing feed" for c in digest.diff.crossings)


class TestDigestNamesTheLegAndReason:
    """#374: the digest is the surface a partner reads — it must explain."""

    def test_crossing_names_the_worst_leg_and_reason(self) -> None:
        report = _make_report()
        records = [
            _roll_record(
                RollVerdict.ROLL,
                strike=4150.0,
                reason="28d to maturity — inside the 180d roll window",
                maturity=days_from_today(148, now=_NOW),
            ),
        ]
        prior = replace(_prior_snapshot(), worst_roll_verdict="HOLD")

        digest = build_weekly_digest(
            queue=NO_QUEUE,
            report=report,
            roll_records=records,
            as_of=_AS_OF,
            history=(prior,),
        )
        rendered = render_weekly_digest_markdown(digest)

        crossing = next(
            c
            for c in digest.diff.crossings
            if c.label == "Worst leg's plan action"
        )
        assert "PUT 4,150" in crossing.detail
        assert "28d to maturity" in crossing.detail
        assert "PUT 4,150" in rendered

    def test_per_leg_table_lists_every_leg(self) -> None:
        report = _make_report()
        records = [
            _roll_record(RollVerdict.HOLD, strike=4150.0),
            _roll_record(RollVerdict.EXPIRED, strike=150.0),
        ]

        digest = build_weekly_digest(
            queue=NO_QUEUE,
            report=report,
            roll_records=records,
            as_of=_AS_OF,
        )
        markdown = render_weekly_report_markdown(digest)
        html = render_weekly_report_html(digest)

        assert "Roll status by leg" in markdown
        assert "PUT 4,150" in markdown
        assert "PUT 150" in markdown
        assert "EXPIRED" in markdown
        assert "Roll status by leg" in html
        assert "PUT 150" in html

    def test_empty_book_renders_no_roll_table(self) -> None:
        """Degenerate case: nothing to tabulate, so no empty table."""
        digest = build_weekly_digest(
            queue=NO_QUEUE,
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
            queue=NO_QUEUE,
            report=report,
            roll_records=[
                _roll_record(RollVerdict.ROLL, reason="30d to maturity"),
            ],
            as_of=_AS_OF,
        )
        current = build_weekly_digest(
            queue=NO_QUEUE,
            report=report,
            roll_records=[
                _roll_record(RollVerdict.ROLL, reason="23d to maturity"),
            ],
            as_of=_AS_OF,
            history=(prior_digest.snapshot,),
        )

        labels = [c.label for c in current.diff.crossings]
        assert "Worst leg's plan action" not in labels

    def test_a_leg_expiring_is_reported_as_its_own_crossing(self) -> None:
        """Otherwise ROLL -> all legs expired reads as the problem solving."""
        report = _make_report()
        prior_digest = build_weekly_digest(
            queue=NO_QUEUE,
            report=report,
            roll_records=[_roll_record(RollVerdict.ROLL)],
            as_of=_AS_OF,
        )
        prior = replace(prior_digest.snapshot, worst_roll_action="ROLL NOW")
        current = build_weekly_digest(
            queue=NO_QUEUE,
            report=report,
            roll_records=[_roll_record(RollVerdict.EXPIRED)],
            as_of=_AS_OF,
            history=(prior,),
        )

        details = {c.label: c.detail for c in current.diff.crossings}
        assert details["Worst leg's plan action"] == "ROLL NOW → no plan action"
        assert "0 legs → 1 leg" in details["Expired legs"]


class TestBuildWeeklyDigest:
    """build_weekly_digest() — pure assembly."""

    def test_first_run_uses_nominal_week_and_zero_prior_cumulative(
        self,
    ) -> None:
        report = _make_report()

        digest = build_weekly_digest(
            queue=NO_QUEUE,
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        assert digest.elapsed_days == 7
        # The nominal week is in the total, so the date names its start.
        assert digest.snapshot.carry_since == _AS_OF - timedelta(days=7)
        assert (
            f"carry cost since {format_date(_AS_OF - timedelta(days=7))}"
            in (render_weekly_report_markdown(digest))
        )
        assert digest.weekly_carry_cost == pytest.approx(
            digest.snapshot.cumulative_carry_cost,
        )
        assert digest.diff.is_first_run is True

    @pytest.mark.parametrize(
        ("days_of_history", "expected"),
        [(2, 2), (7, 7), (30, 7), (0, 0)],
    )
    def test_first_run_does_not_count_days_before_the_history(
        self,
        days_of_history: int,
        expected: int,
    ) -> None:
        # Nothing was held before the first mark, so no theta was spent.
        realized = RealizedCarrySection(
            status=RealizedStatus.ONE_MARK,
            history_start=_AS_OF - timedelta(days=days_of_history),
        )

        digest = build_weekly_digest(
            queue=NO_QUEUE,
            report=_make_report(),
            roll_records=(),
            as_of=_AS_OF,
            realized=realized,
        )

        assert digest.elapsed_days == expected
        assert digest.snapshot.carry_since == _AS_OF - timedelta(
            days=expected,
        )

    def test_subsequent_run_integrates_over_actual_elapsed_days(self) -> None:
        report = _make_report()
        prior = _prior_snapshot()

        digest = build_weekly_digest(
            queue=NO_QUEUE,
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
        assert digest.snapshot.carry_since == _FIRST_AS_OF

    def test_a_week_that_earned_theta_adds_no_cost(self) -> None:
        """Only a cost is consumed against the budget (#588)."""
        report = _make_report()
        earning = replace(
            report,
            cost=replace(report.cost, total_theta_annual=40_000.0),
        )
        prior = _prior_snapshot()

        digest = build_weekly_digest(
            queue=NO_QUEUE,
            report=earning,
            roll_records=(),
            history=(prior,),
            as_of=_AS_OF,
        )

        assert digest.weekly_carry_cost == pytest.approx(0.0)
        assert digest.snapshot.cumulative_carry_cost == pytest.approx(
            prior.cumulative_carry_cost,
        )

    def test_the_headline_is_the_queues_and_never_no_action(self) -> None:
        """The subject is the queue's headline (#494); NO ACTION is retired."""
        digest = build_weekly_digest(
            queue=NO_QUEUE,
            report=_make_report(within_budget=True),
            roll_records=(),
            history=(_prior_snapshot(),),
            as_of=_AS_OF,
        )

        assert digest.headline == NO_QUEUE.headline()
        assert digest.headline == "NOTHING NEEDS YOU"
        assert "NO ACTION" not in digest.headline

    def test_a_queue_with_items_sets_the_headline(self) -> None:
        queue = queue_of(
            load_ips_config(_EXAMPLE_IPS_YAML),
            rows=[row(CARRY, False, HedgeDirection.REDUCE)],
        )

        digest = build_weekly_digest(
            queue=queue,
            report=_make_report(),
            roll_records=(),
            history=(_prior_snapshot(),),
            as_of=_AS_OF,
        )

        assert digest.headline == queue.headline()
        assert digest.headline.startswith("DO THIS: Reduce the hedge")

    def test_the_headline_carries_the_feed_alarm_prefix(self) -> None:
        queue = queue_of(
            load_ips_config(_EXAMPLE_IPS_YAML),
            ledger_=ledger(alarm=feed_down(4)),
        )

        digest = build_weekly_digest(
            queue=queue,
            report=_make_report(feed_down=True, within_budget=True),
            roll_records=(),
            as_of=_AS_OF,
        )

        assert digest.headline.startswith(_FEED_DOWN_PREFIX)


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
        """The terms tied to sections that render on every digest (Cost,
        Protection, IPS Compliance), glossed when the digest prints them.
        """
        monkeypatch.delenv("BIND_ADDR", raising=False)

        facts = _footer_facts(printed="theta, convexity and the IPS")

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


class TestTheGlossaryIsTheWordsPrinted:
    """B10 PR 4: the footer glosses the registry words the digest printed."""

    def test_a_printed_word_is_glossed_in_the_registrys_words(self) -> None:
        facts = _footer_facts(printed="Carry budget: PASS \u2192 FAIL")

        assert any(f.startswith("FAIL: outside policy") for f in facts)
        assert any(f.startswith("PASS: inside policy") for f in facts)

    def test_a_longer_word_does_not_also_gloss_its_prefix(self) -> None:
        facts = _footer_facts(printed="HOLD \u2192 ROLL NOW (a leg)")

        assert any(f.startswith("ROLL NOW: ") for f in facts)
        assert not any(f.startswith("ROLL: ") for f in facts)

    def test_a_word_not_printed_is_not_glossed(self) -> None:
        facts = _footer_facts(printed="nothing here")

        assert not any(f.startswith(("FAIL: ", "ROLL NOW: ")) for f in facts)

    def test_a_message_with_no_sections_glosses_nothing(self) -> None:
        facts = _footer_facts(glossary=False, printed="FAIL PASS")

        assert not any(f.startswith("FAIL: ") for f in facts)

    def test_the_weekly_mark_and_the_run_count_are_glossed(self) -> None:
        facts = _footer_facts(
            printed="since the 5 Oct weekly mark; (3rd week) beside it",
        )

        assert any(f.startswith("Weekly mark: ") for f in facts)
        assert any(f.startswith("(Nth week): ") for f in facts)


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
        records = (
            _roll_record(
                RollVerdict.ROLL,
                strike=4150.0,
                reason="28d to maturity — inside the 180d roll window",
                maturity=days_from_today(148, now=_NOW),
            ),
            _roll_record(
                RollVerdict.EXPIRED,
                strike=150.0,
                days_to_maturity=-30,
                maturity=days_from_today(-30, now=_NOW),
            ),
        )
        # A real queue over the same records and a breached carry row, so
        # the golden pins the queue section's layout (9c.4) as well.
        queue = queue_of(
            load_ips_config(_EXAMPLE_IPS_YAML),
            rows=[
                replace(
                    row(CARRY, False, HedgeDirection.REDUCE),
                    # Production rows always name their band's key.
                    band_key=CARRY_BUDGET_KEY,
                ),
            ],
            records=records,
            as_of=_AS_OF,
        )
        digest = build_weekly_digest(
            queue=queue,
            report=report,
            roll_records=records,
            history=(replace(_prior_snapshot(), worst_roll_action="HOLD"),),
            as_of=_AS_OF,
            # The shipped example's triggers: the golden shows the plan's
            # action for the ROLL leg (#461), where the roll window is the
            # same 180 days the fixture's reason says.
            ips_triggers=load_ips_config(_EXAMPLE_IPS_YAML).triggers,
            # Invented figures: the golden pins where the five numbers sit.
            numbers=(
                HeadlineNumber("hedge-gain", "Hedge gain", "+$1,000", "a"),
                HeadlineNumber("next-roll", "Next roll date", "now"),
            ),
            glance=_golden_glance(),
            trades=_golden_trades(),
        )

        assert render_weekly_digest_markdown(digest) == _read_golden(
            _GOLDEN_PATH,
        )
        assert render_weekly_report_markdown(digest) == _read_golden(
            _REPORT_GOLDEN_PATH,
        )


class TestRenderWeeklyDigestHtml:
    """render_weekly_digest_html() — smoke-tested, not byte-goldened."""

    def _digest(self, queue: QueueOutcome = NO_QUEUE, **report_kwargs: object):
        report = _make_report(**report_kwargs)  # type: ignore[arg-type]
        return build_weekly_digest(
            queue=queue,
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
        # The subject is the queue's headline, and the queue is the first
        # section under it, ahead of "What changed".
        queue = queue_of(
            load_ips_config(_EXAMPLE_IPS_YAML),
            rows=[row(CARRY, False, HedgeDirection.REDUCE)],
        )
        digest = self._digest(queue)
        html = render_weekly_digest_html(digest)
        report = render_weekly_report_html(digest)

        # The digest is the four zones: the queue first, ahead of the rest.
        assert escape(queue.headline()) in html
        assert "<h2>Does anything need doing?</h2>" in html
        assert html.index("Does anything need doing?") < html.index(
            "What changed",
        )
        assert "<h2>3. Market Context</h2>" not in html
        # The sections are one link away, in the full report.
        assert "<h2>The action queue</h2>" in report
        assert "<h2>3. Market Context</h2>" in report
        assert "<h2>6. IPS Compliance</h2>" in report
        assert f"<h2>7. {escape(MARKET_TIMING_TITLE)}</h2>" in report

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
        assert "IPS:" in html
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


class TestFeedAlarmBanner:
    """The feed-down caveat and stale marks, in both formats."""

    @staticmethod
    def _digest(*, feed_down: bool) -> WeeklyDigest:
        return build_weekly_digest(
            queue=NO_QUEUE,
            report=_make_report(feed_down=feed_down, within_budget=True),
            roll_records=(),
            as_of=_AS_OF,
        )

    def test_a_current_feed_raises_no_caveat_or_mark(self) -> None:
        digest = self._digest(feed_down=False)
        md = render_weekly_digest_markdown(digest)
        html = render_weekly_digest_html(digest)

        assert "PRICING FEED DOWN" not in md
        assert "on prices" not in md
        assert "PRICING FEED DOWN" not in html

    def test_a_down_feed_is_said_and_marks_both_verdicts(self) -> None:
        digest = self._digest(feed_down=True)
        md = render_weekly_digest_markdown(digest)
        report = render_weekly_report_markdown(digest)

        assert _FEED_DOWN.sentence in md
        assert _FEED_DOWN.sentence in report
        assert "## 6. IPS Compliance (on prices 4 sessions old)" in report
        assert (
            f"## 7. {MARKET_TIMING_TITLE} (on prices 4 sessions old)" in report
        )

    def test_the_html_says_and_marks_it_too(self) -> None:
        digest = self._digest(feed_down=True)
        html = render_weekly_digest_html(digest)
        report = render_weekly_report_html(digest)

        assert 'class="caveat"' in html
        assert "PRICING FEED DOWN" in html
        assert "(on prices 4 sessions old)</h2>" in report


class TestBackupHeartbeatCaveat:
    """The #252 backup-heartbeat caveat: rendered only when
    ``backup_heartbeat_warning`` is set, in both formats — same pattern
    as ``TestFeedAlarmBanner``'s caveat.
    """

    def test_markdown_caveat_absent_by_default(self) -> None:
        report = _make_report(within_budget=True)
        digest = build_weekly_digest(
            queue=NO_QUEUE,
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        md = render_weekly_digest_markdown(digest)

        assert "backup" not in md.lower()

    def test_markdown_caveat_present_when_warning_set(self) -> None:
        report = _make_report(within_budget=True)
        digest = build_weekly_digest(
            queue=NO_QUEUE,
            report=report,
            roll_records=(),
            as_of=_AS_OF,
            backup_heartbeat_warning="Offsite backup heartbeat ping "
            f"failed as of {_day(-1)}T03:00:12Z",
        )

        md = render_weekly_digest_markdown(digest)

        assert (
            "Offsite backup heartbeat ping failed as of "
            f"{_day(-1)}T03:00:12Z" in md
        )

    def test_html_caveat_absent_by_default(self) -> None:
        report = _make_report(within_budget=True)
        digest = build_weekly_digest(
            queue=NO_QUEUE,
            report=report,
            roll_records=(),
            as_of=_AS_OF,
        )

        html = render_weekly_digest_html(digest)

        assert "backup" not in html.lower()

    def test_html_caveat_present_when_warning_set(self) -> None:
        report = _make_report(within_budget=True)
        digest = build_weekly_digest(
            queue=NO_QUEUE,
            report=report,
            roll_records=(),
            as_of=_AS_OF,
            backup_heartbeat_warning="Offsite backup heartbeat ping failed",
        )

        html = render_weekly_digest_html(digest)

        assert html.count("Offsite backup heartbeat ping failed") == 1
        assert "Offsite backup heartbeat ping failed" in html

    def test_both_caveats_can_render_together(self) -> None:
        report = _make_report(feed_down=True, within_budget=True)
        digest = build_weekly_digest(
            queue=NO_QUEUE,
            report=report,
            roll_records=(),
            as_of=_AS_OF,
            backup_heartbeat_warning="Offsite backup heartbeat ping failed",
        )

        html = render_weekly_digest_html(digest)

        # program_report's own body also uses class="caveat" elsewhere
        # (unrelated to either banner), so assert both banners' own text
        # is present rather than an exact, brittle site-wide count.
        assert "PRICING FEED DOWN" in html
        assert "Offsite backup heartbeat ping failed" in html


def _said_failure_day(offset: int) -> str:
    """The backup script's 03:00:12 UTC stamp, said as the digest says it."""
    day = _day(offset)
    stamp = datetime.fromisoformat(f"{day}T03:00:12+00:00")
    return describe_stamp(stamp, program_now().tzinfo)


class TestReadBackupHeartbeatWarning:
    """_read_backup_heartbeat_warning() — the #252 status-file reader."""

    def test_missing_file_returns_none(self, tmp_path: Path) -> None:
        assert _read_backup_heartbeat_warning(tmp_path, _NEW_YORK) is None

    def test_present_and_valid_returns_a_warning(
        self,
        tmp_path: Path,
    ) -> None:
        (tmp_path / ".backup-heartbeat-status.json").write_text(
            json.dumps(
                {
                    "failed_at": f"{_day(-1)}T03:00:12Z",
                    "url_var": "BACKUP_HEARTBEAT_URL",
                },
            ),
        )

        warning = _read_backup_heartbeat_warning(tmp_path, _NEW_YORK)

        assert warning is not None
        assert _said_failure_day(-1) in warning
        assert "ops/backup-exports.sh" in warning

    def test_corrupt_file_returns_none(self, tmp_path: Path) -> None:
        (tmp_path / ".backup-heartbeat-status.json").write_text("not json")

        assert _read_backup_heartbeat_warning(tmp_path, _NEW_YORK) is None

    def test_missing_expected_key_returns_none(self, tmp_path: Path) -> None:
        (tmp_path / ".backup-heartbeat-status.json").write_text(
            json.dumps({"unexpected": "shape"}),
        )

        assert _read_backup_heartbeat_warning(tmp_path, _NEW_YORK) is None


class TestFirstRunRendering:
    """A first run states there's no baseline, in both formats."""

    def test_markdown_states_first_snapshot(self) -> None:
        report = _make_report(within_budget=True)
        digest = build_weekly_digest(
            queue=NO_QUEUE,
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
            queue=NO_QUEUE,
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
        newer = replace(older, as_of=_day(-4))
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
    """A tmp export dir with a real portfolio loaded, and an empty cache.

    The digest's own state load is priced on the golden book's reference
    figures: these tests are about the digest, not the feed.
    """
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))
    patch_flat_state(
        monkeypatch,
        "deltadewa.reporting.weekly_report",
        spot=6600.0,
        rate=0.045,
    )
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
        run = str(_today())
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
                run,
            ],
        )

        assert result == 1
        assert not (tmp_path / "reports" / "weekly").exists()

    def test_refuses_when_portfolio_empty(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        run = str(_today())
        monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))

        result = main(
            [
                "--export-dir",
                str(tmp_path),
                "--ips-path",
                str(_EXAMPLE_IPS_YAML),
                "--as-of",
                run,
            ],
        )

        assert result == 1
        assert not (tmp_path / "reports" / "weekly").exists()

    def test_writes_five_files_and_a_second_run_finds_the_prior(
        self,
        seeded_export_dir: _MainFixture,
    ) -> None:
        first, run = str(_today(-7)), str(_today())
        export_dir = seeded_export_dir.export_dir

        first_exit = main(
            [
                "--export-dir",
                str(export_dir),
                "--ips-path",
                str(_EXAMPLE_IPS_YAML),
                "--as-of",
                first,
            ],
        )
        assert first_exit == 0

        weekly_dir = export_dir / "reports" / "weekly"
        written = sorted(p.name for p in weekly_dir.iterdir())
        assert written == [
            f"digest-{first}.html",
            f"digest-{first}.md",
            f"report-{first}.html",
            f"report-{first}.md",
            f"snapshot-{first}.json",
        ]

        second_exit = main(
            [
                "--export-dir",
                str(export_dir),
                "--ips-path",
                str(_EXAMPLE_IPS_YAML),
                "--as-of",
                run,
            ],
        )
        assert second_exit == 0

        second_digest_md = (weekly_dir / f"digest-{run}.md").read_text(
            encoding="utf-8",
        )
        # A real prior was found — not the first-run message.
        assert "first snapshot" not in second_digest_md
        compared = format_date(date.fromisoformat(first))
        assert f"Compared against the snapshot from {compared}" in (
            second_digest_md
        )

    def test_a_comparison_across_missing_weeks_says_how_far_back(
        self,
        seeded_export_dir: _MainFixture,
    ) -> None:
        """9d.3 (#548): changes since three weeks ago are not last week's."""
        first, run = str(_today(-21)), str(_today())
        export_dir = seeded_export_dir.export_dir
        for as_of in (first, run):
            assert (
                main(
                    [
                        "--export-dir",
                        str(export_dir),
                        "--ips-path",
                        str(_EXAMPLE_IPS_YAML),
                        "--as-of",
                        as_of,
                    ],
                )
                == 0
            )

        weekly_dir = export_dir / "reports" / "weekly"
        text = (weekly_dir / f"digest-{run}.md").read_text(
            encoding="utf-8",
        )
        assert (
            f"Compared against the snapshot from "
            f"{format_date(date.fromisoformat(first))}, 3 weeks back: "
            "no snapshot was recorded in between" in text
        )
        html = (weekly_dir / f"digest-{run}.html").read_text(
            encoding="utf-8",
        )
        assert "3 weeks back" in html

    def test_surfaces_a_backup_heartbeat_failure_marker(
        self,
        seeded_export_dir: _MainFixture,
    ) -> None:
        """#252: main() reads ops/backup-exports.sh's status file and
        surfaces it in the written digest — the end-to-end path from a
        root cron failure to something a reader of the digest sees.
        """
        run = str(_today())
        export_dir = seeded_export_dir.export_dir
        (export_dir / ".backup-heartbeat-status.json").write_text(
            json.dumps(
                {
                    "failed_at": f"{_day(-1)}T03:00:12Z",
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
                run,
            ],
        )
        assert exit_code == 0

        digest_md = (
            export_dir / "reports" / "weekly" / f"digest-{run}.md"
        ).read_text(encoding="utf-8")
        assert "Offsite backup heartbeat ping failed" in digest_md
        assert _said_failure_day(-1) in digest_md


class TestMainSendEmail:
    """--send-email: opt-in delivery, exit 2 on any failure, ping on send."""

    def test_without_flag_never_sends_or_pings(
        self,
        seeded_export_dir: _MainFixture,
    ) -> None:
        """The existing (no --send-email) tests' behaviour, made explicit."""
        run = str(_today())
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
                    run,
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
        run = str(_today())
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
                    run,
                    "--send-email",
                ],
            )

        assert exit_code == 2
        mock_send.assert_not_called()
        # The digest itself was still written — only delivery is missing.
        weekly_dir = seeded_export_dir.export_dir / "reports" / "weekly"
        assert (weekly_dir / f"digest-{run}.md").exists()

    def test_send_failure_exits_two_without_pinging(
        self,
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        run = str(_today())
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
                    run,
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
        run = str(_today())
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
                    run,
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


class TestMainWithAQueueThatRaises:
    """9c.4: nothing the queue does can cost the digest or its heartbeat.

    A raise in the queue builder becomes a named line saying the queue could
    not be built. The digest is still built, written and sent, and its
    heartbeat still pings, because the queue is not allowed to stand between
    the operator and the thing that would tell them something broke (#364).
    """

    @staticmethod
    def _run(
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> tuple[int, object, object]:
        run = str(_today())
        TestMainWithAFailingFeed._send_env(monkeypatch)

        def boom(*_args: object, **_kwargs: object) -> object:
            msg = "synthetic queue failure"
            raise RuntimeError(msg)

        monkeypatch.setattr(queue_inputs_module, "build_action_queue", boom)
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
                    run,
                    "--send-email",
                ],
            )
        return exit_code, mock_send, mock_ping

    def test_it_still_sends_and_pings(
        self,
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        exit_code, send, ping = self._run(seeded_export_dir, monkeypatch)

        assert exit_code == 0
        send.assert_called_once()  # type: ignore[attr-defined]
        ping.assert_called_once()  # type: ignore[attr-defined]

    def test_the_subject_says_it_is_unknown_never_quiet(
        self,
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _, send, _ = self._run(seeded_export_dir, monkeypatch)

        message = send.call_args.args[0]  # type: ignore[attr-defined]
        assert "ACTION QUEUE NOT BUILT: RuntimeError" in message.subject
        assert "NOTHING NEEDS YOU" not in message.subject
        assert "NOTHING NEEDS YOU" not in message.html_body
        assert "could not be built" in message.html_body

    def test_the_rest_of_the_digest_and_its_snapshot_are_intact(
        self,
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        run = str(_today())
        self._run(seeded_export_dir, monkeypatch)

        weekly = seeded_export_dir.export_dir / "reports" / "weekly"
        markdown = (weekly / f"digest-{run}.md").read_text("utf-8")
        report = (weekly / f"report-{run}.md").read_text("utf-8")
        assert "## Where does the program stand?" in markdown
        assert "## What changed" in markdown
        assert "## 6. IPS Compliance" in report
        assert (weekly / f"snapshot-{run}.json").exists()


class TestEveryQueueAdjacentReadIsGuarded:
    """9c.4: the reads that sit outside ``assemble_queue``'s own guard.

    The queue's builder is not the only queue code the digest runs: the
    snapshot's ROLL NOW keys and the drawing of the section are separate calls.
    Each is made to raise here, and the digest must still be built, written,
    sent and pinged.
    """

    @staticmethod
    def _run(
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
        module: object,
        name: str,
    ) -> tuple[int, object, object]:
        run = str(_today())
        TestMainWithAFailingFeed._send_env(monkeypatch)

        def boom(*_args: object, **_kwargs: object) -> object:
            msg = "synthetic failure"
            raise RuntimeError(msg)

        monkeypatch.setattr(module, name, boom)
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
                    run,
                    "--send-email",
                ],
            )
        return exit_code, mock_send, mock_ping

    def test_the_snapshots_roll_keys_cost_nothing_but_themselves(
        self,
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        run = str(_today())
        exit_code, send, ping = self._run(
            seeded_export_dir,
            monkeypatch,
            weekly_report_module,
            "snapshot_roll_keys",
        )

        assert exit_code == 0
        send.assert_called_once()  # type: ignore[attr-defined]
        ping.assert_called_once()  # type: ignore[attr-defined]
        weekly = seeded_export_dir.export_dir / "reports" / "weekly"
        written = json.loads(
            (weekly / f"snapshot-{run}.json").read_text("utf-8"),
        )
        # "Not recorded": a later run counts it as possibly longer.
        assert written["roll_now_keys"] is None

    @pytest.mark.parametrize(
        ("name", "stem", "suffix"),
        [
            ("_lines_markdown", "digest", "md"),
            ("_lines_html", "digest", "html"),
            ("_markdown_items", "report", "md"),
            ("_html_items", "report", "html"),
        ],
    )
    def test_drawing_the_queue_cannot_cost_the_digest(
        self,
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
        name: str,
        stem: str,
        suffix: str,
    ) -> None:
        run = str(_today())
        exit_code, send, ping = self._run(
            seeded_export_dir,
            monkeypatch,
            queue_render_module,
            name,
        )

        assert exit_code == 0
        send.assert_called_once()  # type: ignore[attr-defined]
        ping.assert_called_once()  # type: ignore[attr-defined]
        written = (
            seeded_export_dir.export_dir
            / "reports"
            / "weekly"
            / f"{stem}-{run}.{suffix}"
        ).read_text("utf-8")
        assert "could not be built" in written
        assert "NOTHING NEEDS YOU" not in written
        # Wherever the queue's drawing failed, the other document is whole.
        other = "report" if stem == "digest" else "digest"
        rest = (
            seeded_export_dir.export_dir
            / "reports"
            / "weekly"
            / f"{other}-{run}.{suffix}"
        ).read_text("utf-8")
        assert "IPS Compliance" in (written if stem == "report" else rest)
        assert "What changed" in (written if stem == "digest" else rest)


class TestEveryZoneIsGuarded:
    """12b.2: a zone that fails says so; the send and the heartbeat go on.

    Each call a zone makes is made to raise in turn, through the real
    ``main()``: the digest must still be built, written, sent and pinged, the
    failing zone must say so under its own heading, and every other zone must
    stand.
    """

    @pytest.mark.parametrize(
        ("name", "says", "still_there"),
        [
            (
                "build_glance",
                "The readings could not be built (RuntimeError)",
                "## What changed",
            ),
            (
                "glance_markdown",
                "The readings could not be built (RuntimeError)",
                "## What changed",
            ),
            (
                "trades_in_period",
                "This week's trades could not be read (RuntimeError)",
                "## Where does the program stand?",
            ),
            (
                "_trades_markdown",
                "What changed could not be worked out (RuntimeError)",
                "## Where does the program stand?",
            ),
            (
                "_footer_facts",
                "Running v",
                "## What changed",
            ),
            (
                "render_weekly_report_markdown",
                "The full report for this week could not be built",
                "## Where does the program stand?",
            ),
            (
                "report_url",
                "The full report for this week could not be built",
                "## What changed",
            ),
        ],
    )
    def test_the_rest_of_the_digest_is_sent_and_pinged(
        self,
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
        name: str,
        says: str,
        still_there: str,
    ) -> None:
        run = str(_today())
        exit_code, send, ping = TestEveryQueueAdjacentReadIsGuarded._run(
            seeded_export_dir,
            monkeypatch,
            weekly_report_module,
            name,
        )

        assert exit_code == 0
        send.assert_called_once()  # type: ignore[attr-defined]
        ping.assert_called_once()  # type: ignore[attr-defined]
        weekly = seeded_export_dir.export_dir / "reports" / "weekly"
        markdown = (weekly / f"digest-{run}.md").read_text("utf-8")
        assert says in markdown
        assert still_there in markdown
        assert "## Does anything need doing?" in markdown
        assert (weekly / f"snapshot-{run}.json").exists()

    def test_a_report_that_could_not_be_built_is_not_written(
        self,
        seeded_export_dir: _MainFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        run = str(_today())
        TestEveryQueueAdjacentReadIsGuarded._run(
            seeded_export_dir,
            monkeypatch,
            weekly_report_module,
            "render_weekly_report_html",
        )

        weekly = seeded_export_dir.export_dir / "reports" / "weekly"
        assert not (weekly / f"report-{run}.html").exists()
        assert not (weekly / f"report-{run}.md").exists()
        assert (weekly / f"digest-{run}.html").exists()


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
        run = str(_today())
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
                    run,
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
        ips = feed_ips(seeded_export_dir.export_dir)

        def boom(**_kwargs: object) -> object:
            raise RuntimeError("resolver fault")

        monkeypatch.setattr(
            "deltadewa.analysis.pricing_resolution.resolve_pricing_inputs",
            boom,
        )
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
        ips = feed_ips(seeded_export_dir.export_dir)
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
        run = str(_today())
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
                    run,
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
        run = str(_today())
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
                    run,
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
        run = str(_today())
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
                    run,
                ],
            )

        assert exit_code == 3
        mock_send.assert_not_called()
        mock_ping.assert_not_called()


class TestMainStateLoadFailure:
    """R-a.3: FlatFeedState.load() raising is guarded the same as #364.

    A blast-radius audit found ``FlatFeedState.load()`` sitting ahead of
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
        run = str(_today())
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
                    run,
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

        export_dir = seeded_export_dir.export_dir
        state = FlatFeedState.load(export_dir, ips_path=_EXAMPLE_IPS_YAML)
        ips = state.ips_config
        assert ips is not None
        if variant is not None:
            getattr(self, variant)(state)

        rendered = build_and_render(
            state=state,
            ips_config=ips,
            as_of=_AS_OF,
            period_label=f"Week of {_AS_OF}",
            export_dir=export_dir,
        )
        strip = build_ips_compliance(
            *compliance_sections_at_ips_anchor(state.portfolio, ips),
        )

        digest_compliance = rendered.digest.report.ips_compliance
        assert digest_compliance.rows == strip.rows
        assert digest_compliance.standing is strip.standing
        assert digest_compliance.all_pass is strip.all_pass


class TestWhatChangedIsGuarded:
    """9d.3 (#548): a comparison that raises is said, never a quiet week."""

    def test_a_raise_is_named_and_lists_no_change(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def _boom(*_args: object) -> None:
            raise TypeError("a field of the wrong type")

        monkeypatch.setattr(weekly_report_module, "diff_snapshots", _boom)
        # Only the dates are read once the comparison itself is replaced.
        prior = SimpleNamespace(as_of=_PRIOR_AS_OF)
        current = SimpleNamespace(as_of=_AS_OF)

        diff = weekly_report_module._diff_or_say(
            prior,  # type: ignore[arg-type]
            current,  # type: ignore[arg-type]
        )

        assert diff.error == "TypeError: a field of the wrong type"
        assert diff.prior_as_of == _PRIOR_AS_OF
        said = weekly_report_module._compared_against(
            diff,
            _AS_OF,
        )
        assert said.startswith(
            "What changed since the snapshot from 29 Jul 2026 could not be "
            "worked out (TypeError: a field of the wrong type)",
        )

    @pytest.mark.parametrize(
        ("days_back", "said"),
        [
            (7, "Compared against the snapshot from 29 Jul 2026."),
            (10, "Compared against the snapshot from 26 Jul 2026."),
            (
                14,
                "Compared against the snapshot from 22 Jul 2026, 2 weeks back",
            ),
        ],
    )
    def test_the_comparison_names_its_date_and_distance(
        self,
        days_back: int,
        said: str,
    ) -> None:
        as_of = _AS_OF
        diff = SnapshotDiff(
            is_first_run=False,
            prior_as_of=as_of - timedelta(days=days_back),
            crossings=(),
            material_moves=(),
        )

        assert weekly_report_module._compared_against(diff, as_of).startswith(
            said,
        )
