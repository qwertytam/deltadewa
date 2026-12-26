"""A book-level convexity shortfall is one queue item (#564, #567).

Every book and reading here is invented. The roll records are the real
``evaluate_roll_status``'s, with the book's crash convexity pinned, and the
queue is the real builder.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.breach_escalation import BreachStanding, BreachState
from deltadewa.analysis.compliance import HedgeDirection
from deltadewa.analysis.queue_items import ActionItem, ItemSource, Level
from deltadewa.analysis.queue_sources import (
    ROLL_PLAN_NOTE,
    combine_verdict,
    roll_now_keys,
)
from deltadewa.analysis.roll_planner import (
    RollAction,
    build_roll_plan,
    leg_action_label,
    leg_reason,
    roll_by_day,
)
from deltadewa.analysis.roll_status import (
    RollVerdict,
    evaluate_roll_status,
    roll_window_opens,
)
from deltadewa.app import queue_block
from deltadewa.app.pages import monitor as monitor_page
from deltadewa.app.pages.design.planning import roll_plan, roll_status
from deltadewa.clock import months_before
from deltadewa.formatters.values import format_date, format_days
from deltadewa.portfolio.decisions import BreachChoice
from deltadewa.reporting import headline_numbers
from tests.layout_helpers import collect_text
from tests.queue_helpers import CARRY, CONVEXITY, VEGA, queue_of, row

from .test_queue_ladder import _decision
from .test_roll_by import (
    _BELOW_BAND,
    _ENTRY,
    _MONTHS,
    _book,
    _buffer_days,
    _convexity,
    _ips,
    _put,
    _window,
)

if TYPE_CHECKING:
    from datetime import date

    from deltadewa.analysis.compliance import IpsComplianceRow
    from deltadewa.analysis.roll_status import RollStatusRecord
    from deltadewa.portfolio.position import OptionPosition
    from deltadewa.reporting.page_readings import PageReadings

_POLICY = _ips()
_TODAY = _put(days=0).option.valuation_date.date()
_FLOOR_KEY = "convexity.target_min_pct"


def _records(
    monkeypatch: pytest.MonkeyPatch,
    *positions: OptionPosition,
    convexity: float = _BELOW_BAND,
) -> list[RollStatusRecord]:
    _convexity(monkeypatch, convexity)
    return evaluate_roll_status(_book(*positions), _POLICY)


def _readings(*positions: OptionPosition) -> PageReadings:
    """Return the roll records the page reads, for an invented book."""
    return SimpleNamespace(  # type: ignore[return-value]
        roll_records=lambda: evaluate_roll_status(_book(*positions), _POLICY),
        ips_config=_POLICY,
    )


def _quiet_put(**kwargs: object) -> OptionPosition:
    """Return a long put with no time or rally trigger of its own."""
    return _put(days=400, spot=_ENTRY, **kwargs)  # type: ignore[arg-type]


def _roll_items(records: list[RollStatusRecord]) -> list[ActionItem]:
    queue = queue_of(_POLICY, records=records, as_of=_TODAY)
    return [item for item in queue.items if item.source is ItemSource.ROLL]


def _below_floor_row(metric: str = CONVEXITY) -> IpsComplianceRow:
    return replace(row(metric, False, HedgeDirection.ADD), band_key=_FLOOR_KEY)


class TestAShortfallQueuesNoLeg:
    def test_two_long_puts_below_the_floor_queue_no_roll(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        records = _records(
            monkeypatch,
            _quiet_put(strike=5_300.0),
            _quiet_put(strike=5_000.0),
        )

        # The shortfall is the book's: no leg's verdict carries it (9e.6).
        assert {r.verdict for r in records} == {RollVerdict.HOLD}
        assert {r.convexity_trigger.verdict for r in records} == {
            RollVerdict.ROLL,
        }
        assert _roll_items(records) == []
        assert roll_now_keys(records, _POLICY.triggers, _TODAY) == ()

    def test_a_spread_below_the_floor_queues_nothing_for_its_short(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        long_leg = _quiet_put(strike=5_300.0)
        short_leg = _quiet_put(strike=5_000.0, quantity=-5)
        long_leg.structure_id = short_leg.structure_id = "spread-1"

        assert _roll_items(_records(monkeypatch, long_leg, short_leg)) == []

    def test_an_untagged_short_put_below_the_floor_queues_nothing(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        records = _records(monkeypatch, _quiet_put(quantity=-5))

        assert _roll_items(records) == []

    def test_a_short_put_with_its_own_trigger_still_asks(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        records = _records(
            monkeypatch,
            _put(days=150, spot=_ENTRY, quantity=-5),
        )

        (item,) = _roll_items(records)
        assert item.what.startswith("No standalone roll for short PUT")
        assert (
            f"inside the roll window (opens at {format_days(_window(150))})"
            in item.why
        )
        assert "band" not in item.why

    def test_a_spreads_short_leg_folds_into_its_item(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        long_leg = _put(days=150, spot=_ENTRY, strike=5_300.0)
        short_leg = _put(days=150, spot=_ENTRY, strike=5_000.0, quantity=-5)
        long_leg.structure_id = short_leg.structure_id = "spread-1"

        (item,) = _roll_items(_records(monkeypatch, long_leg, short_leg))

        assert item.level is Level.DO
        assert "rolls with this structure" in item.why


class TestTheBufferLegKeepsItsDate:
    def test_every_surface_says_roll_by_the_same_date(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        position = _put(days=_buffer_days(), spot=_ENTRY)
        records = _records(monkeypatch, position)
        (record,) = records
        opens = roll_window_opens(record)

        (item,) = _roll_items(records)
        assert item.level is Level.LOOK
        assert item.by == roll_by_day(opens)

        (plan,) = build_roll_plan(_book(position), _POLICY)
        assert plan.action is RollAction.ROLL_BY
        label = leg_action_label(record, ips_triggers=_POLICY.triggers)
        assert label == f"ROLL BY {format_date(opens)}"
        assert leg_reason(record, ips_triggers=_POLICY.triggers) == (
            record.time_trigger.reason
        )
        value, note = _next_roll(monkeypatch, records, as_of=_TODAY)
        assert value == f"{(opens - _TODAY).days:,} days"
        assert note == f"by {format_date(opens)}"


class TestTheBreachItemPointsToTheRollPlan:
    @pytest.mark.parametrize(
        "others",
        [
            [],
            [row(VEGA, False, HedgeDirection.ADD)],
            [row(CARRY, False, HedgeDirection.REDUCE)],
        ],
        ids=["alone", "grouped", "conflicting"],
    )
    def test_it_says_where_the_legs_are(
        self,
        others: list[IpsComplianceRow],
    ) -> None:
        (item,) = combine_verdict(
            [_below_floor_row(), *others],
            None,
            runs={},
        )

        said = " ".join([item.why, *(c.detail for c in item.choices)])
        assert said.count(ROLL_PLAN_NOTE) == 1

    @pytest.mark.parametrize("choice", list(BreachChoice))
    def test_a_decided_breach_still_says_it(
        self,
        choice: BreachChoice,
    ) -> None:
        standing = BreachStanding(
            metric=CONVEXITY,
            state={
                BreachChoice.ACCEPT: BreachState.ACCEPTED,
                BreachChoice.ACT: BreachState.ACTING,
                BreachChoice.AMEND: BreachState.AMENDING,
            }[choice],
            decision=_decision(choice, metric=CONVEXITY),
        )

        (item,) = combine_verdict(
            [_below_floor_row()],
            None,
            runs={},
            standings={CONVEXITY: standing},
        )

        assert ROLL_PLAN_NOTE in item.why

    def test_a_convexity_row_over_its_band_does_not(self) -> None:
        over = replace(
            row(CONVEXITY, False, HedgeDirection.REDUCE),
            band_key="convexity.target_max_pct",
        )

        (item,) = combine_verdict([over], None, runs={})

        assert ROLL_PLAN_NOTE not in item.why

    def test_another_row_below_its_band_does_not(self) -> None:
        vega = replace(
            row(VEGA, False, HedgeDirection.ADD),
            band_key="vega.target_min_pct",
        )

        (item,) = combine_verdict([vega], None, runs={})

        assert ROLL_PLAN_NOTE not in item.why


class TestTheNextRollDate:
    def test_a_shortfall_alone_is_not_due_now(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        records = _records(monkeypatch, _quiet_put())
        (record,) = records

        value, _note = _next_roll(monkeypatch, records, as_of=_TODAY)

        opens = roll_window_opens(record)
        assert value != "now"
        assert opens == months_before(
            record.position.option.maturity_date.date(),
            _MONTHS,
        )


class TestBothPagesAnswerAShortfallAlone:
    """/monitor and the Roll plan answer "any legs to roll?" the same way."""

    def test_neither_says_no(self, monkeypatch: pytest.MonkeyPatch) -> None:
        position = _quiet_put()
        records = _records(monkeypatch, position)
        plan = build_roll_plan(_book(position), _POLICY)

        monitor = queue_block.roll_answer(
            queue_of(_POLICY, records=records, as_of=_TODAY),
            unpriced_lots=0,
            on_breach_legs=monitor_page._on_breach_legs(
                _readings(position),
            ),
        )

        assert monitor == roll_plan._plan_answer(plan, unpriced=0)
        assert monitor.startswith("Not on their own triggers. 1 leg reads")

    def test_monitor_counts_the_legs_the_roll_plan_counts(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        positions = (
            _quiet_put(strike=5_300.0),
            _quiet_put(strike=5_000.0),
            _quiet_put(strike=4_800.0, quantity=-5),
        )
        _convexity(monkeypatch, _BELOW_BAND)
        book = _book(*positions)
        planned = build_roll_plan(book, _POLICY)

        assert monitor_page._on_breach_legs(_readings(*positions)) == 2
        assert sum(r.action is RollAction.ON_BREACH for r in planned) == 2

    @pytest.mark.parametrize(
        ("days", "lead"),
        [(150, "Not yet, but watch"), (400, "Not on their own triggers")],
        ids=["its own time trigger", "nothing of its own"],
    )
    def test_a_short_lots_own_trigger_is_not_hidden(
        self,
        monkeypatch: pytest.MonkeyPatch,
        days: int,
        lead: str,
    ) -> None:
        long_leg = _quiet_put(strike=5_300.0)
        short_leg = _put(days=days, spot=_ENTRY, strike=4_800.0, quantity=-5)
        _convexity(monkeypatch, _BELOW_BAND)

        answer = roll_plan._plan_answer(
            build_roll_plan(_book(long_leg, short_leg), _POLICY),
            unpriced=0,
        )

        assert answer.startswith(lead)
        assert "1 leg reads ROLL IF ADDING" in answer


def _next_roll(
    monkeypatch: pytest.MonkeyPatch,
    records: list[RollStatusRecord],
    *,
    as_of: date,
) -> tuple[str, str | None]:
    """Run /monitor's and the digest's next-roll number over *records*."""
    del monkeypatch
    readings = SimpleNamespace(
        roll_records=lambda: records,
        ips_config=_POLICY,
        as_of=as_of,
        state=SimpleNamespace(portfolio=SimpleNamespace(unpriced_legs=())),
    )
    return headline_numbers._next_roll(readings)  # type: ignore[arg-type]


class TestTheRollTablePointsAtWhatItWaitsOn:
    """#592: a leg with no roll item of its own is not "Not queued"."""

    def test_the_row_and_the_answer_name_the_breach(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        records = _records(monkeypatch, _quiet_put(strike=5_300.0))
        outcome = queue_of(
            _POLICY,
            rows=[_below_floor_row()],
            records=records,
            as_of=_TODAY,
        )
        (item,) = [i for i in outcome.items if i.readings]

        text = collect_text(
            roll_status._roll_panel_view(records, _POLICY.triggers, outcome),
        )

        assert f"{item.level.value}: {item.what}" in text
        assert "Not queued." not in text
        assert f"It waits on the breach in “{item.what}”" in text


def test_acting_on_a_conflict_says_a_roll_is_not_worked_out() -> None:
    """A row's own remedy must not hide what the roll leaves unworked."""
    queue = queue_of(
        _POLICY,
        rows=[
            replace(
                row(CARRY, False, HedgeDirection.REDUCE),
                remedy="Trim an invented amount",
            ),
            _below_floor_row(),
        ],
        as_of=_TODAY,
    )
    (item,) = [i for i in queue.items if i.choices]

    act = item.choices[0].detail

    assert "Trim an invented amount" in act
    assert "does not work out what a roll for convexity does" in act
