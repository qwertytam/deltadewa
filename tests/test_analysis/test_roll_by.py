"""The roll plan's dated action, and which trigger gets named (#461).

Take a long put outside the 180d roll window and inside the 270d
review buffer, so Rule 1's time trigger read REVIEW. The rally trigger read
REVIEW as well, with convexity in band. The plan showed ROLL NOW beside the
rally trigger's "calls for no roll" sentence, because the two REVIEWs
compared equal and the rationale quoted whichever it tested first.

These pin the fix at its three layers: the action (a leg in the buffer is
``ROLL_BY`` the date the window opens, not ``ROLL_NOW``), the attribution (the
rationale names the trigger that produced the action, with one precedence for
ties), and the things that must not move (CHECKED, ROLL_NOW inside the
window, DELAY, and the verdict scale the digest reduces).
"""

from __future__ import annotations

import dataclasses
import math
from datetime import UTC, date, datetime, time, timedelta

import pytest

from deltadewa.analysis import roll_status
from deltadewa.analysis.convexity_band import ConvexityGrade
from deltadewa.analysis.roll_planner import (
    _ACTION_URGENCY,
    RollAction,
    action_label,
    build_roll_plan,
    leg_action,
    leg_reason,
    roll_by_day,
)
from deltadewa.analysis.roll_status import (
    TRIGGER_PRECEDENCE,
    RollVerdict,
    _time_trigger_verdict,
    driving_trigger,
    evaluate_roll_status,
    roll_window_opens,
    trigger_reading,
    verdict_reason,
)
from deltadewa.clock import (
    days_between,
    days_in_months_before,
    months_before,
)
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
from deltadewa.marketdata.chain import first_trading_day, is_trading_day
from deltadewa.portfolio.core import OptionPortfolio
from deltadewa.portfolio.position import OptionPosition
from deltadewa.valuation import OptionValuation
from tests.book_helpers import FlatVolPortfolio
from tests.clock_helpers import days_from_today
from tests.ips_sections import policy_sections

_MONTHS = 6.0
_BUFFER = 1.5
_ENTRY = 6_300.0
# +11.1% from entry: Rule 2's REVIEW band (10-15%).
_RALLIED = 7_000.0
_BAND = (10.0, 20.0)
_IN_BAND = 15.0
_BELOW_BAND = 5.0


def _ips() -> IpsConfig:
    return IpsConfig(
        program=IpsProgram(name="test", instrument="SPX"),
        pricing=IpsPricing(exercise_style=ExerciseStyle.EUROPEAN),
        budget=IpsBudget(annual_carry_pct=2.0),
        convexity=IpsConvexity(
            crash_scenario_pct=-25.0,
            target_min_pct=_BAND[0],
            target_max_pct=_BAND[1],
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
            roll_at_months_remaining=6.0,
            rally_monitor_pct=5.0,
            rally_review_pct=10.0,
            rally_action_pct=15.0,
            rally_urgent_pct=20.0,
            roll_review_buffer=_BUFFER,
            target_delta_ratio_pct=90.0,
            expiry_urgent_days=7,
            expiry_soon_days=21,
            gamma_drift_moderate_pct=2.0,
            gamma_drift_high_pct=5.0,
        ),
        monetization=IpsMonetization(schedule=()),
        **policy_sections(),
    )


def _put(
    *,
    days: int,
    spot: float = _RALLIED,
    entry_spot: float | None = _ENTRY,
    strike: float = 5_300.0,
    quantity: int = 5,
    option_type: OptionType = OptionType.PUT,
) -> OptionPosition:
    option = OptionValuation(
        spot_price=spot,
        strike_price=strike,
        maturity_date=days_from_today(days),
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
        entry_spot=entry_spot,
        entry_date=datetime.now(tz=UTC) - timedelta(days=30),
    )


def _opens(days: int, months: float = _MONTHS) -> date:
    """The day the window opens for a leg that expires *days* from today.

    Counted in calendar months before that expiry, so it is not a fixed
    number of days before it.
    """
    return months_before(days_from_today(days).date(), months)


def _window(days: int, months: float = _MONTHS) -> float:
    """The window, in days, of a leg that expires *days* from today."""
    return days_in_months_before(days_from_today(days).date(), months)


def _first_day_past_the_window(months: float = _MONTHS) -> int:
    """The least runway, in days, at which the window has already closed."""
    return next(days for days in range(60, 400) if days > _window(days, months))


def _window_sentence(days: int) -> str:
    """The time trigger's own wording for a buffer-zone leg of *days*."""
    window = _window(days)
    return (
        f"opens at {format_days(window)}; "
        f"review starts at {format_days(window * _BUFFER)}"
    )


def _buffer_days(*, closed: bool = False) -> int:
    """Return days to maturity for a review-buffer leg, from 233 up.

    The window opens ``_MONTHS`` calendar months before maturity. Whether
    that day is a trading day depends on today's date, and the label differs
    (#522), so a test says which case it wants and never inherits it from
    the calendar.
    """
    for days in range(233, 254):
        opens = _opens(days)
        if is_trading_day(opens) is not closed:
            return days
    msg = "no such day within three weeks"
    raise AssertionError(msg)


def _book(*positions: OptionPosition) -> OptionPortfolio:
    book = FlatVolPortfolio(spot_price=positions[0].option.spot_price)
    book.positions.extend(positions)
    return book


def _convexity(
    monkeypatch: pytest.MonkeyPatch,
    value: float | None,
) -> None:
    """Pin the book's crash convexity; ``None`` is unmeasured (#471)."""
    monkeypatch.setattr(
        roll_status.PortfolioAnalyzer,
        "calculate_crash_convexity_pct",
        lambda _self, _shock: value,
    )


def _plan(
    monkeypatch: pytest.MonkeyPatch,
    *positions: OptionPosition,
    convexity: float = _IN_BAND,
):
    _convexity(monkeypatch, convexity)
    return build_roll_plan(_book(*positions), _ips())


def _buffer_leg(monkeypatch: pytest.MonkeyPatch):
    """A buffer-zone leg: time REVIEW, rally REVIEW, convexity in band."""
    (record,) = _plan(monkeypatch, _put(days=233))
    return record


class TestABufferZoneReviewIsADatedAction:
    """A buffer-zone leg: a roll that is due, not overdue."""

    def test_the_leg_reads_the_way_the_review_found_it(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        (status,) = _plan_status(monkeypatch, _put(days=233))

        assert status.verdict is RollVerdict.REVIEW
        assert status.time_trigger.verdict is RollVerdict.REVIEW
        assert status.rally_trigger.verdict is RollVerdict.REVIEW
        assert status.convexity_trigger.verdict is RollVerdict.HOLD

    def test_it_is_roll_by_the_date_the_window_opens(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        days = _buffer_days()
        (record,) = _plan(monkeypatch, _put(days=days))

        opens = _opens(days)
        assert record.action is RollAction.ROLL_BY
        assert record.window_opens == opens
        assert record.action_label == f"ROLL BY {format_date(opens)}"
        assert record.driver == "time"

    def test_the_rationale_names_the_time_trigger_and_its_rule(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        record = _buffer_leg(monkeypatch)

        assert record.rationale.startswith("Time trigger:")
        assert (
            f"approaching the roll window ({_window_sentence(233)})"
        ) in record.rationale
        assert record.window_opens is not None
        assert format_date(record.window_opens) in record.rationale

    def test_no_roll_never_appears_beside_the_action(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The contradiction #461 found: a ROLL NOW quoting "no roll"."""
        record = _buffer_leg(monkeypatch)

        assert "no roll" not in record.rationale.lower()
        assert "calls for no" not in record.rationale.lower()

    def test_the_rally_trigger_is_acknowledged_not_quoted(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        record = _buffer_leg(monkeypatch)

        assert "The rally trigger also asks for a review" in record.rationale
        assert "not a reason to roll sooner" in record.rationale
        assert "Rally trigger:" not in record.rationale

    def test_the_date_is_when_the_time_trigger_turns_roll(self) -> None:
        """``window_opens`` is a date the trigger really changes on."""
        position = _put(days=233)
        (status,) = evaluate_roll_status(_book(position), _ips())
        opens = roll_window_opens(status)
        maturity = position.option.maturity_date

        def day(d):
            return datetime.combine(d, time.min, tzinfo=UTC)

        on_the_day = days_between(day(opens), maturity)
        the_day_before = days_between(day(opens - timedelta(days=1)), maturity)
        assert on_the_day == status.roll_window_days
        window = _window(233)
        assert (
            _time_trigger_verdict(on_the_day, window, _BUFFER).verdict
            is RollVerdict.ROLL
        )
        assert (
            _time_trigger_verdict(the_day_before, window, _BUFFER).verdict
            is RollVerdict.REVIEW
        )

    def test_a_fractional_window_opens_on_the_last_whole_day_it_fires(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """6.05 months is a window of 6 months and part of the next.

        The record keeps the window as the float the trigger compares. Day
        counts are integers, so ``days <= window`` is ``days <= floor(window)``
        and the two agree; this pins the date to that edge.
        """
        ips = _ips()
        ips = dataclasses.replace(
            ips,
            triggers=dataclasses.replace(
                ips.triggers,
                roll_at_months_remaining=6.05,
            ),
        )
        _convexity(monkeypatch, _IN_BAND)
        past = _first_day_past_the_window(6.05)
        (at_edge,) = evaluate_roll_status(_book(_put(days=past - 1)), ips)
        (past_edge,) = evaluate_roll_status(_book(_put(days=past)), ips)
        maturity = days_from_today(past)

        window = _window(past, 6.05)
        assert not window.is_integer()
        assert at_edge.time_trigger.verdict is RollVerdict.ROLL
        assert past_edge.time_trigger.verdict is RollVerdict.REVIEW
        assert f"opens at {format_days(window)}" in (
            past_edge.time_trigger.reason
        )
        opens = roll_window_opens(past_edge)
        assert opens == _opens(past, 6.05)
        assert days_between(
            datetime.combine(opens, time.min, tzinfo=UTC), maturity
        ) == math.floor(window)

    def test_the_verdict_is_still_review(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The action is new; the verdict scale the digest reduces is not."""
        assert _buffer_leg(monkeypatch).verdict is RollVerdict.REVIEW


def _plan_status(monkeypatch: pytest.MonkeyPatch, *positions: OptionPosition):
    _convexity(monkeypatch, _IN_BAND)
    return evaluate_roll_status(_book(*positions), _ips())


class TestWhatDoesNotMove:
    """The cases #461's fix must leave exactly as they were."""

    def test_a_rally_review_alone_with_convexity_in_band_is_still_checked(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # 400d is outside the 270d buffer: only Rule 2 has fired.
        (record,) = _plan(monkeypatch, _put(days=400))

        assert record.action is RollAction.CHECKED
        assert record.window_opens is None
        assert record.driver == "rally"
        assert record.rationale.startswith("Checked: no roll needed.")
        assert "Rally trigger:" in record.rationale

    def test_inside_the_window_is_still_roll_now(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        (record,) = _plan(monkeypatch, _put(days=150))

        assert record.action is RollAction.ROLL_NOW
        assert record.driver == "time"
        assert record.window_opens is None
        assert (
            f"inside the roll window (opens at {format_days(_window(150))})"
            in record.rationale
        )

    def test_the_day_before_the_window_is_still_a_date(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        (day_before,) = _plan(
            monkeypatch,
            _put(days=_first_day_past_the_window()),
        )

        assert day_before.action is RollAction.ROLL_BY

    def test_a_deferral_that_applies_is_still_delay_not_roll_by(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Nearer the money, outside the window, convexity in band: defer."""
        declined = _put(
            days=233,
            spot=5_900.0,
            entry_spot=7_000.0,
            strike=5_000.0,
        )
        (record,) = _plan(monkeypatch, declined)

        assert record.action is RollAction.DELAY
        assert record.window_opens is None
        assert record.driver == "time"
        assert "Roll warranted (REVIEW) but deferring" in record.rationale

    def test_a_buffer_leg_below_the_floor_keeps_its_own_date(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """#567: the book's shortfall does not replace the leg's date."""
        (record,) = _plan(
            monkeypatch,
            _put(days=233, spot=_ENTRY),
            convexity=_BELOW_BAND,
        )

        assert record.action is RollAction.ROLL_BY
        assert record.driver == "time"
        assert record.window_opens is not None
        assert "that breach is one decision of its own" in record.rationale

    def test_a_rally_review_below_the_floor_still_rolls(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Rule 2's REVIEW band rolls when its own condition fails."""
        (record,) = _plan(monkeypatch, _put(days=233), convexity=_BELOW_BAND)

        assert record.action is RollAction.ROLL_NOW
        assert record.driver == "rally"

    def test_below_the_floor_with_no_trigger_of_its_own_is_on_breach(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """#564: no roll of this leg; the plan still says what it would be."""
        (record,) = _plan(
            monkeypatch,
            _put(days=400, spot=_ENTRY),
            convexity=_BELOW_BAND,
        )

        assert record.action is RollAction.ON_BREACH
        assert record.driver == "convexity"
        assert record.action_label == "ROLL IF ADDING"
        assert record.rationale.startswith("No roll of its own:")
        # #592: the row names the threshold its shortfall is measured by.
        assert "(convexity.target_min_pct)" in record.rationale
        assert "would not move its strike up" in record.rationale
        assert record.target_strike is not None

    @pytest.mark.parametrize(
        ("spot", "words"),
        [
            (_ENTRY * 1.03, "is above the one held"),
            (_ENTRY * 0.97, "would not move its strike up"),
        ],
        ids=["rallied", "fallen"],
    )
    def test_on_breach_says_which_way_the_target_lies(
        self,
        monkeypatch: pytest.MonkeyPatch,
        spot: float,
        words: str,
    ) -> None:
        (record,) = _plan(
            monkeypatch,
            _put(days=400, spot=spot),
            convexity=_BELOW_BAND,
        )

        assert record.action is RollAction.ON_BREACH
        assert words in record.rationale
        assert record.target_strike is not None
        held = record.position.option.strike_price
        assert (record.target_strike > held) is (spot > _ENTRY)

    def test_without_an_entry_spot_on_breach_has_no_target(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        (record,) = _plan(
            monkeypatch,
            _put(days=400, entry_spot=None),
            convexity=_BELOW_BAND,
        )

        assert record.action is RollAction.ON_BREACH
        assert "has no target strike" in record.rationale
        assert record.target_strike is None

    def test_a_quiet_leg_holds(self, monkeypatch: pytest.MonkeyPatch) -> None:
        (record,) = _plan(
            monkeypatch,
            _put(days=400, spot=_ENTRY),
        )

        assert record.action is RollAction.HOLD
        assert record.driver is None
        assert record.rationale == "No trigger active; holding."


class TestAWindowOpeningOnAClosedDay:
    """#567: ROLL NOW from the first trading day of the window, not before."""

    def _on_day(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        closed: bool,
        after: int = 0,
        **leg: float,
    ):
        """Decide a leg *after* days past the day its window opens."""
        days = _buffer_days(closed=closed)
        (status,) = _plan_status(monkeypatch, _put(days=days, **leg))
        opens = roll_window_opens(status)
        window = _window(days)
        inside = dataclasses.replace(
            status,
            days_to_maturity=math.floor(window) - after,
            time_trigger=_time_trigger_verdict(
                math.floor(window) - after,
                window,
                _BUFFER,
            ),
        )
        return opens, leg_action(inside, ips_triggers=_ips().triggers)

    def test_on_a_trading_day_the_window_opening_is_roll_now(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _, decided = self._on_day(monkeypatch, closed=False)

        assert decided is not None
        assert decided.action is RollAction.ROLL_NOW

    def test_on_a_closed_day_it_is_still_a_date(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        opens, decided = self._on_day(monkeypatch, closed=True)

        assert decided is not None
        assert decided.action is RollAction.ROLL_BY
        assert decided.window_opens == opens
        assert decided.label.startswith(
            f"ROLL BY {format_date(roll_by_day(opens))};"
        )

    def test_from_the_first_trading_day_it_is_roll_now(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        days = _buffer_days(closed=True)
        opens = _opens(days)
        wait = (first_trading_day(opens) - opens).days

        _, decided = self._on_day(monkeypatch, closed=True, after=wait)

        assert decided is not None
        assert decided.action is RollAction.ROLL_NOW

    def test_a_rally_that_wins_there_does_not_call_it_a_review(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The time trigger reads ROLL, so it is not "in its review band"."""
        _, decided = self._on_day(monkeypatch, closed=True, spot=_ENTRY * 1.3)

        assert decided is not None
        assert decided.action is RollAction.ROLL_NOW
        assert "Time trigger also at ROLL." in decided.rationale
        assert "review band" not in decided.rationale


class TestTheRationaleNamesTheTriggerThatDecided:
    """Attribution is a cause, not a verdict match (#461 (a))."""

    def test_a_rally_action_band_beats_a_dated_time_review(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # +20% from entry is Rule 2's URGENT band, which grades ROLL.
        urgent = _put(days=233, spot=7_560.0)
        (record,) = _plan(monkeypatch, urgent)

        assert record.verdict is RollVerdict.ROLL
        assert record.action is RollAction.ROLL_NOW
        assert record.driver == "rally"
        assert record.rationale.startswith("Rally trigger:")
        assert "The time trigger is also in its review band" in record.rationale
        assert days_from_today(233).date().isoformat() not in (record.rationale)

    def test_a_tie_goes_to_the_earlier_trigger_in_the_shared_precedence(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Time ROLL and convexity ROLL: time decides, the breach is noted."""
        (record,) = _plan(
            monkeypatch,
            _put(days=150),
            convexity=_BELOW_BAND,
        )

        assert TRIGGER_PRECEDENCE == ("time", "convexity", "rally")
        assert record.action is RollAction.ROLL_NOW
        assert record.driver == "time"
        assert record.rationale.startswith("Time trigger:")
        assert "that breach is one decision of its own" in record.rationale

    def test_the_status_reason_and_the_plan_driver_agree_on_a_tie(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """One precedence: the table and the plan name the same trigger."""
        position = _put(days=150)
        _convexity(monkeypatch, _BELOW_BAND)
        (status,) = evaluate_roll_status(_book(position), _ips())
        (plan,) = build_roll_plan(_book(position), _ips())

        assert driving_trigger(status) == plan.driver == "time"
        assert verdict_reason(status) == status.time_trigger.reason

    def test_the_status_reason_is_the_first_trigger_at_the_verdict(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        (status,) = _plan_status(monkeypatch, _put(days=233))

        # Time and rally are both at REVIEW; the table names time.
        assert driving_trigger(status) == "time"
        assert verdict_reason(status) == status.time_trigger.reason


class TestAnUnmeasuredBandGivesARallyReviewNoAction:
    """The REVIEW band's condition has no answer: no action, and it says why.

    #471, option 2 (decided 2026-11-14): "unmeasured, not breaching" applied
    consistently. Not ROLL NOW (it cannot be shown failed) and not CHECKED
    (CHECKED asserts the condition was checked and holds). The grid across
    all four surfaces is in ``test_roll_action_surfaces_agree.py``.
    """

    def test_there_is_no_roll_action_and_the_rationale_says_why(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # 400d is outside the buffer: only Rule 2 has fired, and a measured
        # in-band convexity would make this CHECKED.
        (record,) = _plan(monkeypatch, _put(days=400), convexity=None)

        assert record.verdict is RollVerdict.REVIEW
        assert record.action is RollAction.HOLD
        assert record.action_label == "HOLD"
        assert record.driver is None
        assert "condition could not be checked" in record.rationale
        assert "gives no roll action" in record.rationale
        assert "could not be measured" in record.rationale
        # Neither of the two things it must not read as.
        assert "no roll warranted" not in record.rationale.lower()
        assert "roll strikes up." not in record.rationale

    def test_the_legs_other_triggers_still_decide(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A time-trigger ROLL beside the unchecked rally REVIEW wins."""
        (record,) = _plan(monkeypatch, _put(days=150), convexity=None)

        assert record.action is RollAction.ROLL_NOW
        assert record.driver == "time"
        assert (
            f"inside the roll window (opens at {format_days(_window(150))})"
            in record.rationale
        )
        assert "adds no roll action" in record.rationale

    def test_a_buffer_zone_roll_by_still_names_its_date(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        (record,) = _plan(monkeypatch, _put(days=233), convexity=None)

        assert record.action is RollAction.ROLL_BY
        assert record.window_opens is not None
        assert "adds no roll action" in record.rationale


class TestTheVerdictAndTheActionNameTheSameTrigger:
    """Two code paths, one precedence: checked over a grid, not assumed.

    ``driving_trigger`` names the trigger behind a *verdict* and
    ``leg_action`` the one behind an *action*. Both break ties with
    ``TRIGGER_PRECEDENCE``, so they agree wherever there is an action, with
    two documented exceptions. A leg whose time and rally triggers are both at
    REVIEW is graded REVIEW on the time trigger, but when convexity is not in
    band the rally's condition fails and the rally decides ROLL NOW. And the
    book's convexity shortfall is no leg's verdict (9e.6): the leg is graded
    on its time and rally triggers alone, and the shortfall is the action
    ``ON_BREACH``, decided once on the compliance breach. This walks time x
    convexity x rally and fails if any cell disagrees in any other way, and
    checks the reason printed beside the action is the action's own trigger's
    (``leg_reason``).
    """

    @pytest.mark.parametrize("days", [150, 233, 400], ids=lambda d: f"{d}d")
    @pytest.mark.parametrize(
        "convexity",
        [_BELOW_BAND, _IN_BAND, 25.0],
        ids=["below", "in band", "above"],
    )
    @pytest.mark.parametrize(
        "spot",
        [_ENTRY, _RALLIED, 7_560.0],
        ids=["no rally", "rally REVIEW", "rally URGENT"],
    )
    def test_they_agree(
        self,
        monkeypatch: pytest.MonkeyPatch,
        days: int,
        convexity: float,
        spot: float,
    ) -> None:
        ips = _ips()
        _convexity(monkeypatch, convexity)
        (status,) = evaluate_roll_status(
            _book(_put(days=days, spot=spot)),
            ips,
        )

        decided = leg_action(status, ips_triggers=ips.triggers)

        assert decided is not None
        if decided.action is RollAction.HOLD:
            assert decided.driver is None
            return
        assert decided.driver is not None
        # Whatever the verdict named, the reason beside the action is the
        # trigger that decided the action.
        reason = trigger_reading(status, decided.driver).reason
        if decided.action is RollAction.ON_BREACH:
            reason = (
                f"{reason}. No roll of its own: decided once, on the "
                "compliance breach"
            )
        assert leg_reason(status, ips_triggers=ips.triggers) == reason
        if decided.driver == driving_trigger(status):
            return
        assert driving_trigger(status) != "convexity"
        if decided.action is RollAction.ON_BREACH:
            assert decided.driver == "convexity"
            assert status.convexity.grade is ConvexityGrade.BELOW
            return
        assert status.verdict is RollVerdict.REVIEW
        assert decided.action is RollAction.ROLL_NOW
        assert (decided.driver, driving_trigger(status)) == ("rally", "time")


class TestTheActionScale:
    """The scale a leg's action is reduced on is written in one place."""

    def test_every_action_has_a_rank_and_the_ranks_are_ordered(self) -> None:
        assert set(_ACTION_URGENCY) == set(RollAction)
        ordered = sorted(RollAction, key=_ACTION_URGENCY.__getitem__)
        assert ordered == [
            RollAction.HOLD,
            RollAction.CHECKED,
            RollAction.ON_BREACH,
            RollAction.DELAY,
            RollAction.ROLL_BY,
            RollAction.ROLL_NOW,
        ]

    def test_a_rally_review_cannot_also_satisfy_the_deferral(self) -> None:
        """CHECKED and DELAY stay exclusive: a rally moves a put away."""
        # drift_pct > 0 for every rally REVIEW; the deferral needs drift < 0.
        position = _put(days=233)
        (status,) = evaluate_roll_status(_book(position), _ips())

        assert status.moneyness.drift_pct is not None
        assert status.moneyness.drift_pct > 0

    def test_the_label_is_one_function(self) -> None:
        opens = date(2027, 6, 22)  # a Tuesday

        assert action_label(RollAction.ROLL_BY, opens) == (
            f"ROLL BY {format_date(opens)}"
        )
        assert action_label(RollAction.ROLL_NOW) == "ROLL NOW"
        assert action_label(RollAction.CHECKED) == "CHECKED"
        # No date, no invention: a ROLL_BY without one falls back to the name.
        assert action_label(RollAction.ROLL_BY) == "ROLL BY"

    @pytest.mark.parametrize(
        ("opens", "first"),
        [
            (date(2027, 7, 10), date(2027, 7, 12)),  # a Saturday
            (date(2027, 1, 18), date(2027, 1, 19)),  # a Monday holiday
            (date(2027, 1, 16), date(2027, 1, 19)),  # the weekend before it
            (date(2026, 11, 26), date(2026, 11, 27)),  # Thanksgiving
        ],
        ids=["weekend", "holiday", "holiday-weekend", "thanksgiving"],
    )
    def test_a_window_opening_on_a_closed_day_says_the_day_to_roll_by(
        self,
        opens: date,
        first: date,
    ) -> None:
        """#522: no ROLL BY date the market is closed on.

        The date is the queue's "Due by", never the first day after.
        """
        due = roll_by_day(opens)
        assert due < opens < first
        assert action_label(RollAction.ROLL_BY, opens) == (
            f"ROLL BY {format_date(due)}; the window opens "
            f"{format_date(opens)}, a closed day"
        )

    def test_the_rationale_says_both_days_and_the_edge_does_not_move(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        days = _buffer_days(closed=True)
        (record,) = _plan(monkeypatch, _put(days=days))
        opens = _opens(days)

        # The stored date is still the trigger's own edge (#470).
        assert record.window_opens == opens
        first = first_trading_day(opens)
        assert first > opens
        assert (
            f"Window opens {format_date(opens)}; first trading day "
            f"{format_date(first)}." in record.rationale
        )
        assert f"Roll by {format_date(opens)}" not in record.rationale


class TestLegActionIsTheSourceTheSurfacesShare:
    """/monitor, the status table and the digest ask this, not the plan."""

    def test_it_equals_the_plan_for_every_long_put(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        legs = (_put(days=233), _put(days=150), _put(days=400))
        _convexity(monkeypatch, _IN_BAND)
        ips = _ips()
        book = _book(*legs)
        plan = build_roll_plan(book, ips)

        for status, planned in zip(
            evaluate_roll_status(book, ips),
            plan,
            strict=True,
        ):
            decided = leg_action(status, ips_triggers=ips.triggers)
            assert decided is not None
            assert decided.action is planned.action
            assert decided.rationale == planned.rationale
            assert decided.window_opens == planned.window_opens
            assert decided.label == planned.action_label

    @pytest.mark.parametrize(
        "leg",
        [
            _put(days=233, quantity=-5),
            _put(days=233, option_type=OptionType.CALL),
            _put(days=-10),
        ],
        ids=["short put", "call", "expired"],
    )
    def test_a_leg_the_plan_declines_has_no_action(
        self,
        leg: OptionPosition,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _convexity(monkeypatch, _IN_BAND)
        ips = _ips()
        (status,) = evaluate_roll_status(_book(leg), ips)

        assert leg_action(status, ips_triggers=ips.triggers) is None
