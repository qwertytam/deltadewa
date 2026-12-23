"""Tests for deltadewa.reporting.weekly_snapshot."""

from __future__ import annotations

import dataclasses
import json
from dataclasses import replace
from datetime import date, timedelta
from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.compliance import (
    IpsComplianceRow,
    IpsComplianceSection,
)
from deltadewa.analysis.convexity_band import (
    ConvexityGrade,
    ConvexityGrading,
)
from deltadewa.analysis.pricing_resolution import FeedAlarm
from deltadewa.history_store import HistoryRecords
from deltadewa.reporting.program_report import (
    CostSection,
    MarketContextSection,
    MonetizationSection,
    ProgramReport,
    ProtectionSection,
    ReportHeader,
    ReturnFramingSection,
    VegaSection,
)
from deltadewa.reporting.weekly_snapshot import (
    WeeklySnapshot,
    diff_snapshots,
    load_snapshot_history,
    read_snapshot_history,
    snapshot_from_report,
)

if TYPE_CHECKING:
    from pathlib import Path

_AS_OF = date(2026, 8, 5)

#: The feed alarm a stale report carries.
_FEED_DOWN = FeedAlarm(priced=True, sessions=4, session=date(2026, 7, 30))

_GRADE_FOR_MEETS = {
    True: ConvexityGrade.WITHIN,
    False: ConvexityGrade.BELOW,
    None: ConvexityGrade.UNMEASURED,
}


def _make_report(
    *,
    carry_pct_of_notional: float = 1.0,
    within_budget: bool = True,
    convexity_pct: float | None = 18.0,
    payoff_vs_premium: float | None = 8.5,
    meets_target: bool | None = True,
    vix: float | None = 18.0,
    skew_percentile: float | None = 0.45,
    regime_label: str | None = "NORMAL",
    hedge_cost_verdict: str | None = "FAIR",
    feed_down: bool = False,
    compliance_rows: tuple[tuple[str, bool | None], ...] = (
        ("Annual carry cost", True),
        ("Crash convexity (-25% shock)", True),
    ),
) -> ProgramReport:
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
            carry_pct_of_notional=carry_pct_of_notional,
            budget_annual_pct=1.0,
            within_budget=within_budget,
            unpriced_lots=0,
            earned_pct_of_notional=0.0,
            long_theta_annual=-73_000.0,
            short_theta_annual=0.0,
        ),
        protection=ProtectionSection(
            payoff_vs_premium=payoff_vs_premium,
            # The snapshot tests drive the grade directly: they are about
            # diffing two snapshots, not about grading a reading.
            convexity=ConvexityGrading(
                value_pct=convexity_pct,
                min_pct=15.0,
                max_pct=25.0,
                shock_pct=-25.0,
                grade=_GRADE_FOR_MEETS[meets_target],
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
            vix=vix,
            regime_label=regime_label,
            skew_percentile=skew_percentile,
            hedge_cost_verdict=hedge_cost_verdict,
            market_readings_quality="LIVE",
            alarm=_FEED_DOWN if feed_down else None,
            freshness="Prices from the 2026-08-04 close.",
        ),
        return_framing=ReturnFramingSection(
            carry_drag_annual_pct=carry_pct_of_notional,
        ),
        monetization=MonetizationSection(
            realized_label="n/a — planned (C4)",
            schedule_steps=2,
        ),
        ips_compliance=IpsComplianceSection(
            rows=tuple(
                IpsComplianceRow(
                    metric=metric,
                    target="—",
                    actual="—",
                    passes=passes,
                )
                for metric, passes in compliance_rows
            ),
            all_pass=all(passes for _, passes in compliance_rows),
        ),
    )


def _snapshot(**kwargs: object) -> WeeklySnapshot:
    """Build a WeeklySnapshot straight from a matching report's fields."""
    report = _make_report(**kwargs)  # type: ignore[arg-type]
    return snapshot_from_report(
        report,
        decision_verdict="MAINTAIN",
        worst_roll_verdict="HOLD",
        worst_roll_leg="PUT 4150",
        worst_roll_reason="30d to maturity",
        expired_leg_count=0,
        rally_status="OK",
        worst_rally_pct=3.0,
        carry_since=_AS_OF,
        cumulative_carry_cost=1_000.0,
    )


class TestSnapshotFromReport:
    """snapshot_from_report() pulls the right fields off a ProgramReport."""

    def test_fields_match_report_sections(self) -> None:
        report = _make_report()
        snap = snapshot_from_report(
            report,
            decision_verdict="BUY",
            worst_roll_verdict="MONITOR",
            worst_roll_leg="PUT 4150",
            worst_roll_reason="30d to maturity",
            expired_leg_count=0,
            rally_status="OK",
            worst_rally_pct=3.0,
            carry_since=date(2026, 7, 1),
            cumulative_carry_cost=5_000.0,
        )

        assert snap.as_of == report.header.as_of
        assert snap.carry_since == date(2026, 7, 1)
        assert (
            snap.market_readings_quality
            == report.market_context.market_readings_quality
        )
        assert snap.feed_alarm is (report.market_context.alarm is not None)
        assert snap.carry_pct_of_notional == report.cost.carry_pct_of_notional
        assert snap.within_budget == report.cost.within_budget
        assert snap.convexity_pct == report.protection.convexity_pct
        assert snap.decision_verdict == "BUY"
        assert snap.worst_roll_verdict == "MONITOR"
        assert snap.cumulative_carry_cost == pytest.approx(5_000.0)
        assert snap.premium_paid_point_in_time == pytest.approx(
            report.protection.premium_paid,
        )
        assert snap.ips_compliance_rows == (
            ("Annual carry cost", True),
            ("Crash convexity (-25% shock)", True),
        )


class TestSnapshotJsonRoundTrip:
    """WeeklySnapshot survives to_json_dict/from_json_dict unchanged."""

    def test_round_trips(self) -> None:
        snap = _snapshot()

        restored = WeeklySnapshot.from_json_dict(snap.to_json_dict())

        assert restored == snap

    @pytest.mark.parametrize("key", sorted(_snapshot().to_json_dict()))
    def test_a_file_missing_any_key_does_not_load(self, key: str) -> None:
        """No key has a fallback: a 1.x file is converted once (#527)."""
        on_disk = _snapshot().to_json_dict()
        del on_disk[key]

        with pytest.raises(KeyError, match=key):
            WeeklySnapshot.from_json_dict(on_disk)

    def test_every_key_is_its_fields_name(self) -> None:
        assert set(_snapshot().to_json_dict()) == {
            f.name for f in dataclasses.fields(WeeklySnapshot)
        }

    def test_the_history_count_round_trips(self) -> None:
        """The count a later digest compares against (#445)."""
        counts = HistoryRecords(marks=6, events=4, decisions=None)
        snap = replace(_snapshot(), history_records=counts)

        restored = WeeklySnapshot.from_json_dict(snap.to_json_dict())

        assert restored.history_records == counts


class TestAWrongTypedSnapshotIsRefused:
    """A file that parses but holds a wrong-typed value never loads (#548).

    Before, ``null`` in a number field loaded silently and raised in the
    digest's comparison, failing the whole digest.
    """

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("carry_pct_of_notional", None),
            ("carry_pct_of_notional", "1.0"),
            ("cumulative_carry_cost", True),
            ("unpriced_lots", 1.5),
            ("decision_verdict", None),
            ("within_budget", 1),
            ("ips_compliance_rows", [["Carry", "yes"]]),
            ("breach_readings", [["Carry", "ABOVE", None]]),
            ("roll_now_keys", [1]),
            ("history_records", {"marks": "3", "events": 0, "decisions": 0}),
        ],
    )
    def test_is_refused_on_read(self, key: str, value: object) -> None:
        on_disk = _snapshot().to_json_dict()
        on_disk[key] = value

        with pytest.raises(TypeError):
            WeeklySnapshot.from_json_dict(on_disk)

    def test_is_skipped_by_the_loader(self, tmp_path: Path) -> None:
        weekly_dir = tmp_path / "reports" / "weekly"
        weekly_dir.mkdir(parents=True)
        bad = _snapshot().to_json_dict()
        bad["convexity_pct"] = "high"
        (weekly_dir / "snapshot-bad.json").write_text(json.dumps(bad))

        later = _snapshot().as_of + timedelta(days=1)

        assert load_snapshot_history(tmp_path, before=later) == ()


class TestReadingNamesWhatItSkipped:
    """9d.3 (#548): a file that cannot be read is named, never silent."""

    def test_a_good_history_skips_nothing(self, tmp_path: Path) -> None:
        weekly_dir = tmp_path / "reports" / "weekly"
        weekly_dir.mkdir(parents=True)
        snap = _snapshot()
        (weekly_dir / "snapshot-ok.json").write_text(
            json.dumps(snap.to_json_dict()),
        )

        read = read_snapshot_history(
            tmp_path,
            before=snap.as_of + timedelta(days=1),
        )

        assert read.snapshots == (snap,)
        assert read.skipped == ()

    def test_a_torn_and_a_wrong_typed_file_are_each_named(
        self,
        tmp_path: Path,
    ) -> None:
        weekly_dir = tmp_path / "reports" / "weekly"
        weekly_dir.mkdir(parents=True)
        (weekly_dir / "snapshot-torn.json").write_text('{"as_of": "2026-')
        wrong = _snapshot().to_json_dict()
        wrong["convexity_pct"] = "high"
        (weekly_dir / "snapshot-wrong.json").write_text(json.dumps(wrong))

        read = read_snapshot_history(tmp_path, before=date.max)

        assert read.snapshots == ()
        assert [item.file for item in read.skipped] == [
            "snapshot-torn.json",
            "snapshot-wrong.json",
        ]
        assert all(item.why for item in read.skipped)

    def test_a_file_is_named_whatever_the_cut_off(self, tmp_path: Path) -> None:
        """Its date cannot be read, so the cut-off cannot excuse it."""
        weekly_dir = tmp_path / "reports" / "weekly"
        weekly_dir.mkdir(parents=True)
        (weekly_dir / "snapshot-torn.json").write_text("{")

        read = read_snapshot_history(tmp_path, before=date(2000, 1, 1))

        assert [item.file for item in read.skipped] == ["snapshot-torn.json"]

    def test_the_loader_returns_the_snapshots_alone(
        self,
        tmp_path: Path,
    ) -> None:
        weekly_dir = tmp_path / "reports" / "weekly"
        weekly_dir.mkdir(parents=True)
        (weekly_dir / "snapshot-torn.json").write_text("{")

        assert load_snapshot_history(tmp_path, before=date.max) == ()

    def test_no_directory_skips_nothing(self, tmp_path: Path) -> None:
        read = read_snapshot_history(tmp_path, before=date.max)

        assert (read.snapshots, read.skipped) == ((), ())


class TestTheWorstLegsActionIsCarriedNotDiffed:
    """#461: the plan's action rides with the worst leg, for rendering only.

    ``worst_roll_action`` is the roll plan's own words for the worst leg
    (``ROLL BY 2026-10-23``). Like ``worst_roll_reason`` it explains a
    crossing and is never one: the verdict word is what crosses, and an
    action that carries a date would otherwise fire every time the date text
    changed.
    """

    def test_the_action_survives_the_json_file(self) -> None:
        import json

        snap = replace(_snapshot(), worst_roll_action="ROLL BY 2026-10-23")

        restored = WeeklySnapshot.from_json_dict(
            json.loads(json.dumps(snap.to_json_dict())),
        )

        assert restored.worst_roll_action == "ROLL BY 2026-10-23"
        assert restored == snap

    def test_snapshot_from_report_carries_it(self) -> None:
        snap = snapshot_from_report(
            _make_report(),
            decision_verdict="MAINTAIN",
            worst_roll_verdict="REVIEW",
            worst_roll_leg="PUT 5,300",
            worst_roll_reason="233d to maturity",
            worst_roll_action="ROLL BY 2026-10-23",
            expired_leg_count=0,
            rally_status="OK",
            worst_rally_pct=3.0,
            carry_since=_AS_OF,
            cumulative_carry_cost=1_000.0,
        )

        assert snap.worst_roll_action == "ROLL BY 2026-10-23"

    def test_a_crossing_names_the_action_beside_the_leg(self) -> None:
        prior = replace(_snapshot(), worst_roll_action="HOLD")
        current = replace(
            prior,
            worst_roll_verdict="REVIEW",
            worst_roll_leg="PUT 5,300",
            worst_roll_reason="233d to maturity",
            worst_roll_action="ROLL BY 2026-10-23",
        )

        (change,) = [
            c
            for c in diff_snapshots(prior, current).crossings
            if c.label == "Worst leg's plan action"
        ]

        assert change.detail == (
            "HOLD \u2192 ROLL BY 2026-10-23 (PUT 5,300, 233d to maturity)"
        )

    def test_an_unchanged_action_is_said_once(self) -> None:
        prior = replace(_snapshot(), worst_roll_action="ROLL NOW")
        current = replace(
            prior,
            worst_roll_verdict="ROLL",
            worst_roll_leg="PUT 5,300",
            worst_roll_reason="150d to maturity",
        )

        (change,) = diff_snapshots(prior, current).crossings[:1]

        assert change.detail == "ROLL NOW (PUT 5,300, 150d to maturity)"

    def test_a_leg_the_plan_has_no_action_for_says_so(self) -> None:
        prior = replace(_snapshot(), worst_roll_action="ROLL NOW")
        current = replace(
            prior,
            worst_roll_verdict="REVIEW",
            worst_roll_leg="PUT 5,300",
            worst_roll_reason="short put",
            worst_roll_action=None,
        )

        (change,) = diff_snapshots(prior, current).crossings[:1]

        assert change.detail == (
            "ROLL NOW \u2192 no plan action (PUT 5,300, short put)"
        )

    def test_a_changed_action_on_an_unchanged_verdict_is_not_a_crossing(
        self,
    ) -> None:
        prior = replace(_snapshot(), worst_roll_action="ROLL BY 2026-10-23")
        current = replace(prior, worst_roll_action="ROLL BY 2027-01-05")

        diff = diff_snapshots(prior, current)

        assert all(c.label != "Worst leg's plan action" for c in diff.crossings)


class TestDiffSnapshotsFirstRun:
    """diff_snapshots(None, current) — no baseline yet."""

    def test_first_run_states_no_prior_rather_than_fabricating(self) -> None:
        current = _snapshot()

        diff = diff_snapshots(None, current)

        assert diff.is_first_run is True
        assert diff.prior_as_of is None
        assert diff.crossings == ()
        assert diff.material_moves == ()


class TestDiffSnapshotsCrossings:
    """Verdict/band/compliance flips are always reported as crossings."""

    def test_decision_verdict_change_is_a_crossing(self) -> None:
        prior = _snapshot()
        current = replace(prior, decision_verdict="MONETIZE")

        diff = diff_snapshots(prior, current)

        assert any(c.label == "Market timing verdict" for c in diff.crossings)

    def test_worst_roll_verdict_change_is_a_crossing(self) -> None:
        prior = _snapshot()
        current = replace(prior, worst_roll_verdict="ROLL")

        diff = diff_snapshots(prior, current)

        assert any(c.label == "Worst leg's plan action" for c in diff.crossings)

    def test_convexity_band_exit_is_a_crossing(self) -> None:
        prior = _snapshot(meets_target=True)
        current = _snapshot(meets_target=False)

        diff = diff_snapshots(prior, current)

        assert any(c.label == "Convexity band" for c in diff.crossings)

    def test_carry_budget_flip_is_a_crossing(self) -> None:
        prior = _snapshot(within_budget=True)
        current = _snapshot(within_budget=False)

        diff = diff_snapshots(prior, current)

        assert any(c.label == "Carry budget" for c in diff.crossings)

    def test_compliance_row_pass_to_fail_is_a_crossing(self) -> None:
        prior = _snapshot(
            compliance_rows=(
                ("Annual carry cost", True),
                ("Crash convexity (-25% shock)", True),
            ),
        )
        current = _snapshot(
            compliance_rows=(
                ("Annual carry cost", True),
                ("Crash convexity (-25% shock)", False),
            ),
        )

        diff = diff_snapshots(prior, current)

        assert any(
            c.label == "IPS compliance: Crash convexity (-25% shock)"
            for c in diff.crossings
        )

    def test_newly_appeared_compliance_row_is_not_a_crossing(self) -> None:
        """A row absent from the prior snapshot has nothing to diff against."""
        prior = _snapshot(
            compliance_rows=(("Annual carry cost", True),),
        )
        current = _snapshot(
            compliance_rows=(
                ("Annual carry cost", True),
                ("New metric", False),
            ),
        )

        diff = diff_snapshots(prior, current)

        assert not any("New metric" in c.label for c in diff.crossings)

    @pytest.mark.parametrize(
        ("before", "after", "detail"),
        [
            (False, True, "current → down"),
            (True, False, "down → current"),
        ],
    )
    def test_the_feed_alarm_changing_is_a_crossing(
        self,
        before: bool,
        after: bool,
        detail: str,
    ) -> None:
        diff = diff_snapshots(
            _snapshot(feed_down=before),
            _snapshot(feed_down=after),
        )

        (change,) = [c for c in diff.crossings if c.label == "Pricing feed"]
        assert change.detail == detail

    def test_a_feed_alarm_that_stays_is_not_a_crossing(self) -> None:
        diff = diff_snapshots(
            _snapshot(feed_down=True),
            _snapshot(feed_down=True),
        )

        assert not any(c.label == "Pricing feed" for c in diff.crossings)

    def test_a_converted_snapshot_has_no_feed_crossing(self) -> None:
        """A 2.x snapshot recorded no feed alarm: unknown, not quiet."""
        diff = diff_snapshots(
            replace(_snapshot(), feed_alarm=None),
            _snapshot(feed_down=True),
        )

        assert not any(c.label == "Pricing feed" for c in diff.crossings)

    def test_an_unmeasured_carry_week_crosses_and_moves_nothing(
        self,
    ) -> None:
        """A lot left out of carry is not a budget breach or a move."""
        unmeasured = replace(
            _snapshot(carry_pct_of_notional=0.2),
            within_budget=None,
        )

        diff = diff_snapshots(_snapshot(), unmeasured)

        assert not any(c.label == "Carry budget" for c in diff.crossings)
        assert not any("Carry as %" in m.label for m in diff.material_moves)


class TestSkewWindow:
    """The skew percentile's window travels with it (8c, #317)."""

    def test_window_round_trips(self) -> None:
        snap = replace(_snapshot(), skew_lookback_days=1260)

        restored = WeeklySnapshot.from_json_dict(snap.to_json_dict())

        assert restored.skew_lookback_days == 1260

    def test_window_change_reports_the_window_not_a_move(self) -> None:
        """252 -> 1260 is a different number, not a moved one.

        The 2026-11-06 reading was 90.5 on 252 sessions and 87.6 on 1260;
        a diff across the switch must not report a market move.
        """
        prior = replace(
            _snapshot(skew_percentile=0.905),
            skew_lookback_days=252,
        )
        current = replace(
            _snapshot(skew_percentile=0.20),  # would be a huge "move"
            skew_lookback_days=1260,
        )

        diff = diff_snapshots(prior, current)

        skew = [m for m in diff.material_moves if m.label == "SKEW percentile"]
        assert len(skew) == 1
        assert (
            "trailing 1 year of 252 sessions → trailing 5 years of 252 sessions"
            in skew[0].detail
        )
        assert "not comparable" in skew[0].detail
        assert "→ 20.00%" not in skew[0].detail

    def test_same_window_move_is_still_reported(self) -> None:
        prior = replace(_snapshot(skew_percentile=0.30), skew_lookback_days=252)
        current = replace(
            _snapshot(skew_percentile=0.80),
            skew_lookback_days=252,
        )

        diff = diff_snapshots(prior, current)

        skew = [m for m in diff.material_moves if m.label == "SKEW percentile"]
        assert len(skew) == 1
        assert "30th percentile → 80th percentile" in skew[0].detail
        assert "+50.00 pp" in skew[0].detail
        assert "trailing 1 year of 252 sessions" in skew[0].detail


class TestDiffSnapshotsMaterialMoves:
    """Numeric moves past a noise floor, without a crossing."""

    def test_sub_floor_convexity_move_is_not_reported(self) -> None:
        prior = _snapshot(convexity_pct=18.0)
        current = _snapshot(convexity_pct=18.2)  # 0.2pp < 0.5pp floor

        diff = diff_snapshots(prior, current)

        assert diff.crossings == ()
        assert diff.material_moves == ()

    def test_past_floor_convexity_move_is_reported(self) -> None:
        prior = _snapshot(convexity_pct=18.0)
        current = _snapshot(convexity_pct=19.0)  # 1.0pp >= 0.5pp floor

        diff = diff_snapshots(prior, current)

        assert any(m.label == "Convexity" for m in diff.material_moves)

    def test_past_floor_vix_move_is_reported(self) -> None:
        prior = _snapshot(vix=18.0)
        current = _snapshot(vix=22.0)  # 4 pts >= 3 pt floor

        diff = diff_snapshots(prior, current)

        assert any(m.label == "VIX" for m in diff.material_moves)

    def test_relative_carry_move_past_floor_is_reported(self) -> None:
        prior = _snapshot(carry_pct_of_notional=1.0)
        current = _snapshot(carry_pct_of_notional=1.10)  # 10% relative move

        diff = diff_snapshots(prior, current)

        assert any(
            m.label == "Carry as % of notional" for m in diff.material_moves
        )

    def test_quiet_week_has_neither_crossings_nor_moves(self) -> None:
        prior = _snapshot()
        current = _snapshot()

        diff = diff_snapshots(prior, current)

        assert diff.is_first_run is False
        assert diff.crossings == ()
        assert diff.material_moves == ()
        assert diff.prior_as_of == prior.as_of


def _snap_at(
    as_of: date,
    *,
    compliance_rows: tuple[tuple[str, bool | None], ...],
) -> WeeklySnapshot:
    """A snapshot at a given as_of, varying only its compliance rows."""
    return replace(_snapshot(compliance_rows=compliance_rows), as_of=as_of)


class TestAnUnmeasuredMetricIsNotABreach:
    """#433: ``None`` in a compliance row is unmeasured, not failing."""

    _CONVEXITY = "Crash convexity (-25% shock)"

    def test_pass_to_unmeasured_is_a_crossing_that_says_so(self) -> None:
        prior = _snap_at(
            date(2026, 7, 29),
            compliance_rows=(
                ("Annual carry cost", True),
                (self._CONVEXITY, True),
            ),
        )
        current = _snap_at(
            date(2026, 8, 5),
            compliance_rows=(
                ("Annual carry cost", True),
                (self._CONVEXITY, None),
            ),
        )

        diff = diff_snapshots(prior, current)
        details = {c.label: c.detail for c in diff.crossings}

        assert details[f"IPS compliance: {self._CONVEXITY}"] == (
            "pass \u2192 not measured"
        )
        assert details["IPS compliance (overall)"] == (
            "all pass \u2192 a metric not measured"
        )

    def test_pass_to_fail_still_says_failing(self) -> None:
        prior = _snap_at(
            date(2026, 7, 29),
            compliance_rows=((self._CONVEXITY, True),),
        )
        current = _snap_at(
            date(2026, 8, 5),
            compliance_rows=((self._CONVEXITY, False),),
        )

        details = {
            c.label: c.detail for c in diff_snapshots(prior, current).crossings
        }

        assert details["IPS compliance (overall)"] == (
            "all pass \u2192 a metric failing"
        )


class TestUnmeasuredRowsSurviveTheJsonFile:
    """#433: an unmeasured row is ``null`` on disk and loads back unchanged."""

    def test_a_none_row_round_trips_through_real_json(self) -> None:
        import json

        snap = _snap_at(
            date(2026, 8, 5),
            compliance_rows=(
                ("Annual carry cost", True),
                ("Crash convexity (-25% shock)", None),
            ),
        )

        restored = WeeklySnapshot.from_json_dict(
            json.loads(json.dumps(snap.to_json_dict())),
        )

        assert restored.ips_compliance_rows == snap.ips_compliance_rows
        assert restored.ips_compliance_rows[1][1] is None

    def test_boolean_rows_load(self) -> None:
        import json

        snap = _snap_at(
            date(2026, 8, 5),
            compliance_rows=(("Annual carry cost", False),),
        )
        on_disk = json.loads(json.dumps(snap.to_json_dict()))

        assert WeeklySnapshot.from_json_dict(on_disk).ips_compliance_rows == (
            ("Annual carry cost", False),
        )


class TestTheRollKeysSurviveTheJsonFile:
    """9c.4: ``roll_now_keys`` replaces the label list, and is required."""

    def test_keys_round_trip_through_real_json(self) -> None:
        import json

        snap = replace(
            _snap_at(date(2026, 8, 5), compliance_rows=()),
            roll_now_keys=("roll:lot-a", "roll:spread-1"),
        )

        restored = WeeklySnapshot.from_json_dict(
            json.loads(json.dumps(snap.to_json_dict())),
        )

        assert restored.roll_now_keys == ("roll:lot-a", "roll:spread-1")

    @pytest.mark.parametrize("keys", [(), None])
    def test_none_and_not_recorded_stay_distinct(
        self,
        keys: tuple[str, ...] | None,
    ) -> None:
        import json

        snap = replace(
            _snap_at(date(2026, 8, 5), compliance_rows=()),
            roll_now_keys=keys,
        )

        restored = WeeklySnapshot.from_json_dict(
            json.loads(json.dumps(snap.to_json_dict())),
        )

        assert restored.roll_now_keys == keys

    def test_the_old_key_is_not_read(self) -> None:
        """No reader for a file that still says ``roll_now_legs``."""
        data = _snap_at(date(2026, 8, 5), compliance_rows=()).to_json_dict()
        data["roll_now_legs"] = data.pop("roll_now_keys")

        with pytest.raises(KeyError):
            WeeklySnapshot.from_json_dict(data)


class TestMovesAreSaidInTheirOwnUnit:
    """A move between two percentages is percentage points, never percent."""

    @staticmethod
    def _moves(**after: object) -> dict[str, str]:
        prior = _snapshot()
        current = replace(prior, **after)  # type: ignore[arg-type]
        diff = diff_snapshots(prior, current)
        return {m.label: m.detail for m in diff.material_moves}

    def test_a_convexity_move_is_in_pp(self) -> None:
        """The level is a percentage and the move is points."""
        prior = _snapshot()
        moves = self._moves(convexity_pct=(prior.convexity_pct or 0.0) + 3.0)

        detail = moves["Convexity"]
        assert detail.endswith(" pp)")
        assert "%)" not in detail

    def test_a_rally_move_is_in_pp(self) -> None:
        """Rally since entry moves in points of the entry spot."""
        prior = replace(_snapshot(), worst_rally_pct=10.0)
        current = replace(prior, worst_rally_pct=14.0)

        diff = diff_snapshots(prior, current)

        detail = next(
            m.detail
            for m in diff.material_moves
            if m.label.startswith("Rally since entry")
        )
        assert detail == "10.00% → 14.00% (+4.00 pp)"

    def test_a_vix_move_names_vol_points(self) -> None:
        """The index level is bare; its move says vol points."""
        prior = replace(_snapshot(), vix=18.0)
        current = replace(prior, vix=22.0)

        diff = diff_snapshots(prior, current)

        detail = next(m.detail for m in diff.material_moves if m.label == "VIX")
        assert detail == "18.00 → 22.00 (+4.00 vol points)"
