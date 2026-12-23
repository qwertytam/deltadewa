"""Trigger text prints the edge the trigger compares (#470).

The roll triggers printed IPS values at zero decimals and carried the window
as an ``int``, while the triggers themselves compare the float. With a
fractional edge the sentence and the decision disagree: a ``rally_review_pct``
of 7.5 read "REVIEW band (8-...)" and graded REVIEW at 7.6%, under a label
that started at 8. The shipped IPS is all whole numbers, so nothing was wrong
on the shipped values, and these tests use values that make the difference show.

Every figure below is invented to exercise the rule; none is a recommended
setting.
"""

from __future__ import annotations

import ast
import dataclasses
import math
import re
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from deltadewa.analysis.hedge_triggers import (
    TriggerStatus,
    _build_action_list,
    _delta_reason,
    _expiry_reason,
    _gamma_reason,
    rally_reason,
)
from deltadewa.analysis.roll_planner import (
    RollAction,
    build_roll_plan,
    leg_action_label,
)
from deltadewa.analysis.roll_status import (
    RollStatusRecord,
    RollVerdict,
    evaluate_roll_status,
    roll_window_opens,
)
from deltadewa.app.pages.design.planning.roll_status import _dte_text
from deltadewa.clock import days_in_months_before, months_before
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.formatters.values import format_days
from deltadewa.ips_config import IpsConfig, load_ips_config
from deltadewa.portfolio.position import OptionPosition
from deltadewa.valuation import OptionValuation
from tests.book_helpers import FlatVolPortfolio
from tests.clock_helpers import days_from_today
from tests.ips_sections import hedge_thresholds

from .test_roll_by import _book, _convexity, _ips, _put

_REPO = Path(__file__).parent.parent.parent
_SHIPPED_IPS = _REPO / "config" / "ips.example.yaml"
_IN_BAND = 15.0
# A set of band edges no whole-number format can print: every one is a .5.
_HALF_POINT_BANDS = {
    "rally_monitor_pct": 2.5,
    "rally_review_pct": 7.5,
    "rally_action_pct": 12.5,
    "rally_urgent_pct": 17.5,
}


def _with_triggers(**changes: float) -> IpsConfig:
    """The test IPS with some trigger values replaced."""
    ips = _ips()
    return dataclasses.replace(
        ips,
        triggers=dataclasses.replace(ips.triggers, **changes),
    )


def _status(
    monkeypatch: pytest.MonkeyPatch,
    ips: IpsConfig,
    *,
    days: int,
    rally_pct: float | None = None,
) -> RollStatusRecord:
    """One long put's roll status under *ips*, convexity pinned in band."""
    _convexity(monkeypatch, _IN_BAND)
    spot = 6_300.0
    entry_spot = spot if rally_pct is None else spot / (1 + rally_pct / 100)
    (record,) = evaluate_roll_status(
        _book(_put(days=days, spot=spot, entry_spot=entry_spot)),
        ips,
    )
    return record


def _window(days: int, months: float) -> float:
    """The roll window of a leg that expires *days* from today, in days.

    Counted on the calendar from that expiry, which is how the trigger
    counts it, so it is not a fixed number of days for any one policy value.
    """
    return days_in_months_before(days_from_today(days).date(), months)


def _first_day_past_the_window(months: float) -> int:
    """The least runway, in days, at which the window has already closed."""
    return next(days for days in range(60, 400) if days > _window(days, months))


class TestAFractionalWindowIsPrintedAsComparedAndDated:
    """4.55 calendar months is a window of a whole month count plus a part.

    The part is a share of a calendar month, so the window is not a whole
    number of days; every surface says the number the trigger compares.
    """

    _MONTHS = 4.55

    def _ips(self) -> IpsConfig:
        return _with_triggers(roll_at_months_remaining=self._MONTHS)

    def test_the_record_carries_the_float_the_trigger_compares(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        days = _first_day_past_the_window(self._MONTHS)
        record = _status(monkeypatch, self._ips(), days=days)

        window = _window(days, self._MONTHS)
        assert isinstance(record.roll_window_days, float)
        # The record rounds to six places (#579); the helper does not.
        assert record.roll_window_days == pytest.approx(window, abs=1e-6)
        assert not window.is_integer()

    def test_the_time_sentence_the_table_cell_and_the_date_agree(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        days = _first_day_past_the_window(self._MONTHS)
        review = _status(monkeypatch, self._ips(), days=days)

        window = format_days(_window(days, self._MONTHS))
        assert review.time_trigger.verdict is RollVerdict.REVIEW
        assert f"opens at {window}" in review.time_trigger.reason
        assert _dte_text(review) == f"{format_days(days)} / {window}"

    def test_the_date_is_the_first_day_the_trigger_reads_roll(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """ROLL one day before the edge, REVIEW at it: the date is the edge.

        A day count is whole, so a fractional window fires on the day below
        it and not on the day above. The date is the floor of the window,
        which is the trigger's own edge. Neither a date a day early nor a
        rounded window would be.
        """
        ips = self._ips()
        days = _first_day_past_the_window(self._MONTHS)
        at_edge = _status(monkeypatch, ips, days=days - 1)
        past_edge = _status(monkeypatch, ips, days=days)
        maturity = days_from_today(days).date()

        assert at_edge.time_trigger.verdict is RollVerdict.ROLL
        assert past_edge.time_trigger.verdict is RollVerdict.REVIEW
        opens = roll_window_opens(past_edge)
        assert opens == months_before(maturity, self._MONTHS)
        assert (maturity - opens).days == math.floor(
            _window(days, self._MONTHS),
        )

    def test_a_whole_window_still_prints_without_a_decimal(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """``:g`` keeps 180, not 180.0: whole months are whole days."""
        record = _status(monkeypatch, _ips(), days=233)

        window = _window(233, _ips().triggers.roll_at_months_remaining)
        assert window.is_integer()
        text = format_days(window)
        assert _dte_text(record) == f"233 days / {text}"
        assert f"opens at {text}" in record.time_trigger.reason


class TestTheRallyBandsPrintTheirEdges:
    """A 7.5% band reads 7.5 on the sentence, not 8."""

    @pytest.mark.parametrize(
        ("rally_pct", "verdict", "phrase"),
        [
            (17.6, RollVerdict.ROLL, "urgent band (17.5% and over)"),
            (12.6, RollVerdict.ROLL, "action band (12.5-17.5%)"),
            (7.6, RollVerdict.REVIEW, "review band (7.5-12.5%)"),
            (2.6, RollVerdict.MONITOR, "monitor band (2.5-7.5%)"),
            (2.4, RollVerdict.HOLD, "below the 2.5% monitor band"),
        ],
        ids=["urgent", "action", "review", "monitor", "below"],
    )
    def test_each_band_prints_the_edge_it_compared(
        self,
        monkeypatch: pytest.MonkeyPatch,
        rally_pct: float,
        verdict: RollVerdict,
        phrase: str,
    ) -> None:
        record = _status(
            monkeypatch,
            _with_triggers(**_HALF_POINT_BANDS),
            days=400,
            rally_pct=rally_pct,
        )

        assert record.rally_trigger.verdict is verdict
        assert phrase in record.rally_trigger.reason

    def test_a_reading_on_the_review_edge_is_review_under_a_label_that_says_so(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The #470 case: 7.6% is REVIEW, and the label starts at 7.5, not 8."""
        record = _status(
            monkeypatch,
            _with_triggers(**_HALF_POINT_BANDS),
            days=400,
            rally_pct=7.6,
        )

        assert record.rally_trigger.verdict is RollVerdict.REVIEW
        assert "review band (8-" not in record.rally_trigger.reason

    def test_whole_edges_still_print_without_a_decimal(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        record = _status(monkeypatch, _ips(), days=400, rally_pct=12.0)

        assert "review band (10-15%)" in record.rally_trigger.reason


class TestTheBookLevelRallySentenceDoesToo:
    """``hedge_triggers.rally_reason`` bands on the outer two edges."""

    _T = hedge_thresholds(rally_monitor_pct=2.5, rally_action_pct=7.5)

    def test_the_action_band(self) -> None:
        reason = rally_reason((7.6, "PUT 5,300"), self._T)

        assert reason.status is TriggerStatus.ACTION
        assert "at or past the 7.5% action band" in reason.reason

    def test_the_monitor_band_names_both_edges(self) -> None:
        reason = rally_reason((5.0, "PUT 5,300"), self._T)

        assert reason.status is TriggerStatus.MONITOR
        assert "past the 2.5% monitor band" in reason.reason
        assert "below the 7.5% action band" in reason.reason

    def test_below_the_monitor_band(self) -> None:
        reason = rally_reason((1.0, "PUT 5,300"), self._T)

        assert reason.status is TriggerStatus.OK
        assert "below the 2.5% monitor band" in reason.reason


class TestTheDelayWindowIsPrintedAsComparedAndDated:
    """A 4.5-month window reads "4.5 mo", not "5 mo"."""

    def test_the_rationale_names_the_window_it_deferred_against(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ips = _with_triggers(roll_at_months_remaining=4.5)
        _convexity(monkeypatch, _IN_BAND)
        # In the 135-202.5d buffer, nearer the money since entry, in band.
        deferred = _put(
            days=190,
            spot=5_900.0,
            entry_spot=7_000.0,
            strike=5_000.0,
        )
        (record,) = build_roll_plan(_book(deferred), ips)

        assert record.action is RollAction.DELAY
        assert "outside the roll window of 4.5 months" in record.rationale
        assert "outside the 5-month roll window" not in record.rationale

    def test_a_whole_window_reads_as_before(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _convexity(monkeypatch, _IN_BAND)
        deferred = _put(
            days=233,
            spot=5_900.0,
            entry_spot=7_000.0,
            strike=5_000.0,
        )
        (record,) = build_roll_plan(_book(deferred), _ips())

        assert record.action is RollAction.DELAY
        assert "outside the roll window of 6 months" in record.rationale


class TestABufferLegKeepsItsDate:
    """A buffer-zone leg keeps its window-open date under the shipped IPS.

    The window is 6.0 calendar months, and the date does not move when
    the window is carried as a float. Pinned as a calendar fact on an
    invented book: a leg maturing 2027-04-21 opens its window six calendar
    months earlier, on 2026-10-21 (182 days).
    """

    def test_the_date_under_the_shipped_ips(self) -> None:
        zone = ZoneInfo("America/New_York")
        as_of = datetime(2026, 8, 31, tzinfo=zone)
        maturity = datetime(2027, 4, 21, tzinfo=zone)
        ips = load_ips_config(_SHIPPED_IPS)
        option = OptionValuation(
            spot_price=6_300.0,
            strike_price=5_300.0,
            maturity_date=maturity,
            volatility=0.2,
            risk_free_rate=0.04,
            dividend_yield=0.0,
            option_type=OptionType.PUT,
            exercise_style=ExerciseStyle.EUROPEAN,
            valuation_date=as_of,
        )
        position = OptionPosition(
            option=option,
            quantity=5,
            exercise_style=ExerciseStyle.EUROPEAN,
            entry_spot=6_300.0,
            entry_date=datetime(2026, 8, 3, tzinfo=UTC),
        )
        book = FlatVolPortfolio(spot_price=6_300.0, valuation_date=as_of)
        book.positions.append(position)

        (record,) = evaluate_roll_status(book, ips)

        assert record.days_to_maturity == 233
        assert record.roll_window_days == pytest.approx(182.0)
        assert roll_window_opens(record) == date(2026, 10, 21)
        assert (
            leg_action_label(record, ips_triggers=ips.triggers)
            == "ROLL BY 21 Oct 2026"
        )


# Names whose value is a policy edge a trigger compares. A fixed-precision
# format on one of these is the #470 defect; ``:g`` is the rule.
_EDGE_NAME = re.compile(
    r"(?:^|\.)(?:rally_\w+_pct|roll_at_months_remaining"
    r"|roll_review_buffer|roll_window_days)$",
)
_FIXED_PRECISION = re.compile(r"\.\d+f")


def _fixed_precision_edges(tree: ast.AST) -> list[int]:
    """Line numbers where an f-string prints a policy edge at fixed decimals."""
    lines: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FormattedValue) or node.format_spec is None:
            continue
        spec = ast.unparse(node.format_spec)
        if _EDGE_NAME.search(ast.unparse(node.value)) and (
            _FIXED_PRECISION.search(spec)
        ):
            lines.append(node.lineno)
    return lines


class TestNoSentenceRoundsAnEdgeAgain:
    """A guard, so the next trigger sentence cannot reintroduce ``:.0f``."""

    def test_the_package_has_none(self) -> None:
        found: list[str] = []
        for path in sorted((_REPO / "deltadewa").rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            found += [
                f"{path.relative_to(_REPO)}:{line}"
                for line in _fixed_precision_edges(tree)
            ]

        assert found == []

    @pytest.mark.parametrize(
        "source",
        [
            'f"{triggers.rally_review_pct:.0f}%"',
            'f"{t.rally_action_pct:.1f}%"',
            'f"{ips_triggers.roll_at_months_remaining:.0f} mo"',
            'f"{record.roll_window_days:.0f}d"',
        ],
    )
    def test_the_guard_sees_a_fixed_precision_edge(self, source: str) -> None:
        assert _fixed_precision_edges(ast.parse(source)) == [1]

    @pytest.mark.parametrize(
        "source",
        [
            'f"{triggers.rally_review_pct:g}%"',
            'f"{rally_pct:+.1f}% rally since entry"',
            'f"{record.days_to_maturity:.0f}d"',
            'f"{ips_triggers.roll_at_months_remaining}"',
        ],
    )
    def test_the_guard_leaves_readings_and_the_g_rule_alone(
        self,
        source: str,
    ) -> None:
        assert _fixed_precision_edges(ast.parse(source)) == []


class TestTheExactEdgesAreSettled:
    """#616: "under N" is strict, and the outer line counts as past it.

    One reading at exactly each edge, on both sides, so a ``<`` that drifts
    back to ``<=`` fails here. The thresholds are the shipped ones (urgent 7
    days, soon 21, delta warn 5 / action 10, gamma moderate 2 / high 5).
    """

    @pytest.mark.parametrize(
        ("days", "status"),
        [
            (6, TriggerStatus.ACTION),
            (7, TriggerStatus.MONITOR),
            (20, TriggerStatus.MONITOR),
            (21, TriggerStatus.OK),
        ],
    )
    def test_expiry_edges_are_under_n(
        self,
        days: int,
        status: TriggerStatus,
    ) -> None:
        assert _expiry_reason(days, hedge_thresholds()).status is status

    @pytest.mark.parametrize(
        ("deviation", "status"),
        [
            (4.9, TriggerStatus.OK),
            (5.0, TriggerStatus.MONITOR),
            (9.9, TriggerStatus.MONITOR),
            (10.0, TriggerStatus.ACTION),
            (-10.0, TriggerStatus.ACTION),
        ],
    )
    def test_delta_edges_the_outer_line_is_past(
        self,
        deviation: float,
        status: TriggerStatus,
    ) -> None:
        assert _delta_reason(deviation, hedge_thresholds()).status is status

    @pytest.mark.parametrize(
        ("drift", "status"),
        [
            (1.9, TriggerStatus.OK),
            (2.0, TriggerStatus.MONITOR),
            (4.9, TriggerStatus.MONITOR),
            (5.0, TriggerStatus.ACTION),
        ],
    )
    def test_gamma_edges_the_outer_line_is_past(
        self,
        drift: float,
        status: TriggerStatus,
    ) -> None:
        assert _gamma_reason(drift, hedge_thresholds()).status is status

    @staticmethod
    def _labels(
        *,
        deviation: float | None = None,
        days: int = 999,
        drift: float | None = None,
        near: int = 0,
    ) -> list[str]:
        actions = _build_action_list(
            {"underlying_quantity": 1_000.0, "net_delta": 0.0},
            deviation,
            [object()] * near,
            days,
            drift,
            hedge_thresholds(),
        )
        return [label for label, _ in actions]

    def test_the_action_list_agrees_with_the_reasons_at_the_delta_edges(
        self,
    ) -> None:
        # At the outer line the reason says ACTION, so the list asks for a
        # rebalance; at the inner line it says MONITOR, so the list says so.
        assert "🔴 URGENT" in self._labels(deviation=10.0)
        assert "🟡 SOON" not in self._labels(deviation=10.0)
        assert "🟡 SOON" in self._labels(deviation=5.0)
        assert self._labels(deviation=4.9) == []

    def test_the_action_list_agrees_with_the_reasons_at_the_expiry_edges(
        self,
    ) -> None:
        assert self._labels(days=21) == []
        assert self._labels(days=20) == ["🟡 SOON"]

    def test_the_action_list_agrees_with_the_reasons_at_the_gamma_edge(
        self,
    ) -> None:
        assert self._labels(drift=5.0) == ["🟢 MONITOR"]
        assert self._labels(drift=4.9) == []
