"""A breach is worded once, and a page counts what the queue holds (#593).

Every figure here is invented.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from deltadewa.analysis.breach_escalation import BreachStanding, BreachState
from deltadewa.analysis.breach_text import (
    CARRY_BUDGET_KEY,
    CONVEXITY_FLOOR_KEY,
    BreachReading,
    breach_line,
    breach_reading,
    hedge_phrase,
    needs_word,
)
from deltadewa.analysis.compliance import HedgeDirection, IpsComplianceRow
from deltadewa.analysis.queue_items import (
    ActionItem,
    ActionQueue,
    ItemSource,
    Level,
    QueueUnavailable,
    convexity_waits_on,
    keys_reading,
)
from deltadewa.app.review_entry import _breaches
from deltadewa.reporting.queue_render import on_breach_sentence

_SHORT = BreachReading(
    metric="Crash convexity",
    now="5.0%",
    policy="10.0% to 20.0%",
    direction=HedgeDirection.ADD,
    band_key=CONVEXITY_FLOOR_KEY,
)
_DEAR = BreachReading(
    metric="Annual carry cost",
    now="3.00%",
    policy="at most 1.00%",
    direction=HedgeDirection.REDUCE,
    band_key=CARRY_BUDGET_KEY,
)


def _item(
    key: str = "breach:x",
    level: Level = Level.DO,
    **changes: object,
) -> ActionItem:
    base = ActionItem(
        key=key,
        level=level,
        what="Add to the hedge",
        why="",
        by=None,
        since=None,
        weeks=None,
        how="",
        source=ItemSource.BREACH,
        where="section-compliance",
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def _queue(*items: ActionItem) -> ActionQueue:
    return ActionQueue(items=items, feed_alarm=None)


class TestOneWording:
    def test_a_line_is_the_metric_the_reading_and_the_policy(self) -> None:
        assert breach_line(_SHORT) == (
            "Crash convexity 5.0% against 10.0% to 20.0%"
        )

    def test_how_long_and_accepted_follow_in_brackets(self) -> None:
        said = replace(_SHORT, run="3rd week", accepted=date(2026, 8, 3))

        assert breach_line(said).endswith("(3rd week, accepted 3 Aug 2026)")

    def test_a_row_is_read_as_it_prints(self) -> None:
        row = IpsComplianceRow(
            metric="Crash convexity",
            target="10.0% to 20.0%",
            actual="5.0%",
            passes=False,
            direction=HedgeDirection.ADD,
            band_key=CONVEXITY_FLOOR_KEY,
        )

        assert breach_reading(row) == _SHORT

    def test_opposite_ways_are_joined_by_yet(self) -> None:
        assert hedge_phrase((_SHORT, _DEAR)) == (
            "costs more than the budget allows, yet protects less than "
            "policy requires"
        )

    def test_one_phrase_is_not_said_twice(self) -> None:
        again = replace(_SHORT, band_key="drawdown.max_tolerance_pct")

        assert hedge_phrase((_SHORT, again)) == (
            "protects less than policy requires"
        )

    @pytest.mark.parametrize(
        ("reading", "word"),
        [(_SHORT, "more hedge"), (_DEAR, "less hedge")],
        ids=["add", "reduce"],
    )
    def test_which_way(self, reading: BreachReading, word: str) -> None:
        assert needs_word(reading) == word


class TestTheAnswerAPageGives:
    def test_decisions_tasks_and_looks_are_counted(self) -> None:
        queue = _queue(
            _item("a", needs_decision=True),
            _item("b"),
            _item("c"),
            _item("d", Level.LOOK),
        )

        assert queue.summary() == (
            "Yes: 1 decision and 2 tasks; 1 thing worth a look."
        )

    def test_only_looks_are_nothing_to_do(self) -> None:
        queue = _queue(_item("a", Level.LOOK), _item("b", Level.LOOK))

        assert (
            queue.summary() == "No: nothing needs you; 2 things worth a look."
        )

    def test_an_accepted_line_asks_nothing(self) -> None:
        assert _queue(_item("a", Level.NOTHING)).summary() == (
            "No: nothing needs you."
        )

    def test_an_unbuilt_queue_never_answers_no(self) -> None:
        unbuilt = QueueUnavailable("RuntimeError")

        assert unbuilt.summary() == unbuilt.headline()
        assert not unbuilt.summary().startswith("No")


class TestWhatARollForConvexityWaitsOn:
    """#592: the reading and the decision, whatever shape the item has."""

    def test_an_open_decision_is_named(self) -> None:
        item = _item(readings=(_SHORT,), needs_decision=True)

        said = convexity_waits_on(_queue(item))

        assert said == (
            "It waits on your choice in “Add to the hedge” "
            f"({breach_line(_SHORT)})."
        )

    def test_an_accepted_shortfall_rolls_nothing(self) -> None:
        item = _item(level=Level.NOTHING, readings=(_SHORT,))

        said = convexity_waits_on(_queue(item))

        assert said is not None
        assert said.startswith("You accepted the shortfall")

    def test_a_decision_to_act_says_by_when(self) -> None:
        item = _item(
            readings=(_SHORT,),
            deferred=True,
            by=date(2026, 9, 1),
        )

        said = convexity_waits_on(_queue(item))

        assert said is not None
        assert said.endswith("by 1 Sep 2026.")

    def test_a_decision_to_amend_is_not_a_choice_still_open(self) -> None:
        item = _item(readings=(_SHORT,), deferred=True)

        said = convexity_waits_on(_queue(item))

        assert said is not None
        assert said.startswith("You decided to change the band")
        assert "your choice" not in said

    def test_a_breach_not_yet_a_decision_is_not_called_a_choice(self) -> None:
        said = convexity_waits_on(_queue(_item(readings=(_SHORT,))))

        assert said is not None
        assert said.startswith("It waits on the breach in")

    def test_another_breach_is_not_the_shortfall(self) -> None:
        assert convexity_waits_on(_queue(_item(readings=(_DEAR,)))) is None

    def test_the_sentence_says_the_word_and_what_it_waits_on(self) -> None:
        assert on_breach_sentence(2, waits_on="It waits.") == (
            "2 legs read ROLL IF ADDING: roll only if you add crash "
            "convexity. It waits."
        )


class TestWhichItemReadsABand:
    def test_only_items_carrying_that_band(self) -> None:
        queue = _queue(
            _item("a", readings=(_SHORT,)),
            _item("b", readings=(_SHORT, _DEAR)),
            _item("c"),
        )

        assert keys_reading(queue, CARRY_BUDGET_KEY) == ("b",)

    def test_an_unbuilt_queue_has_none(self) -> None:
        assert keys_reading(QueueUnavailable("E"), CARRY_BUDGET_KEY) == ()


def test_the_review_form_answers_every_row_a_decision_names() -> None:
    """A grouped item names two breaches; the form must offer both (#593)."""
    rows = tuple(
        IpsComplianceRow(
            metric=reading.metric,
            target=reading.policy,
            actual=reading.now,
            passes=False,
            direction=reading.direction,
            band_key=reading.band_key,
        )
        for reading in (_SHORT, _DEAR)
    )
    queue = replace(
        _queue(_item(needs_decision=True, readings=(_SHORT, _DEAR))),
        breaches=(
            BreachStanding(_SHORT.metric, BreachState.DECISION_NEEDED),
            # Not yet at the decision step on its own.
            BreachStanding(_DEAR.metric, BreachState.BREACH),
        ),
        compliance_rows=rows,
    )

    listed = _breaches(queue)

    assert [row.metric for row in listed] == [_SHORT.metric, _DEAR.metric]
    assert listed[0].reading == "5.0% against 10.0% to 20.0%"
