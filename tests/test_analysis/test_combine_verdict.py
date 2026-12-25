"""B2 (#483): the compliance rows and the market verdict read as one answer.

Every row, reading and week here is invented to exercise the rule.
"""

from __future__ import annotations

import itertools
from datetime import date
from types import SimpleNamespace

import pytest

from deltadewa.analysis.breach_escalation import BreachStanding, BreachState
from deltadewa.analysis.breach_text import needs_word
from deltadewa.analysis.compliance import HedgeDirection
from deltadewa.analysis.decision_matrix import DecisionResult, DecisionVerdict
from deltadewa.analysis.queue_items import ActionItem, ItemSource, Level
from deltadewa.analysis.queue_sources import CONFLICT_KEY, combine_verdict
from deltadewa.analysis.roll_planner import NextRoll
from deltadewa.analysis.runs import BREACH_MAY_BE_LONGER_NOTE, Run, breach_key
from deltadewa.formatters.values import format_date
from tests.queue_helpers import CARRY, CONVEXITY, VEGA, row

ADD = HedgeDirection.ADD
REDUCE = HedgeDirection.REDUCE
_NO_RUNS: dict[str, Run] = {}
_SINCE_OLD = date(2026, 5, 27)
_SINCE_NEW = date(2026, 8, 5)
_NEXT_ROLL = NextRoll(legs=(), opens=date(2026, 9, 1), by=date(2026, 9, 20))


def _decision(verdict: DecisionVerdict) -> DecisionResult:
    return DecisionResult(
        verdict=verdict,
        rationale=f"rationale for {verdict.value}",
        data_quality_note=None,
        hedge_adequacy=None,
        cost_verdict=None,
        gains_available=verdict is DecisionVerdict.MONETIZE,
    )


def _combine(rows, verdict=DecisionVerdict.MAINTAIN, runs=_NO_RUNS, **kw):  # type: ignore[no-untyped-def]
    return combine_verdict(
        rows,
        None if verdict is None else _decision(verdict),
        runs=runs,
        **kw,
    )


class TestEveryDirectionPair:
    @pytest.mark.parametrize("direction", [ADD, REDUCE])
    def test_one_row_is_one_do_this_item(
        self,
        direction: HedgeDirection,
    ) -> None:
        (item,) = _combine([row(VEGA, False, direction)])

        assert item.level is Level.DO
        assert item.source is ItemSource.BREACH
        assert item.key == breach_key(VEGA)
        assert VEGA in item.what

    @pytest.mark.parametrize("direction", [ADD, REDUCE])
    def test_rows_pointing_one_way_are_one_item_naming_each(
        self,
        direction: HedgeDirection,
    ) -> None:
        items = _combine(
            [
                row(CONVEXITY, False, direction),
                row(VEGA, False, direction),
            ],
        )

        (item,) = [i for i in items if i.source is ItemSource.BREACH]
        assert item.level is Level.DO
        assert CONVEXITY in item.what
        assert VEGA in item.what
        verb = "Add to" if direction is ADD else "Reduce"
        assert item.what.startswith(f"{verb} the hedge")

    @pytest.mark.parametrize(
        ("first", "second"),
        [(ADD, REDUCE), (REDUCE, ADD)],
    )
    def test_rows_pulling_opposite_ways_are_one_decision_needed(
        self,
        first: HedgeDirection,
        second: HedgeDirection,
    ) -> None:
        """No precedence chooses silently, and it is said at once."""
        items = _combine(
            [row(CONVEXITY, False, first), row(VEGA, False, second)],
        )

        (item,) = items
        assert item.key == CONFLICT_KEY
        assert item.level is Level.DO
        assert item.what.startswith("Decision needed")
        assert ", yet " in item.what
        assert {r.metric for r in item.readings} == {CONVEXITY, VEGA}
        assert {needs_word(r) for r in item.readings} == {
            "more hedge",
            "less hedge",
        }
        assert [choice.label for choice in item.choices] == [
            "Act on one band",
            "Restructure the hedge",
            "Amend a band",
            "Accept until the next review is overdue",
        ]
        assert item.default

    def test_three_rows_in_both_directions_are_still_one_item(self) -> None:
        items = _combine(
            [
                row(CONVEXITY, False, ADD),
                row(VEGA, False, ADD),
                row(CARRY, False, REDUCE),
            ],
        )

        assert [i.key for i in items] == [CONFLICT_KEY]


class TestTheNamedCases:
    def test_convexity_over_with_carry_over_budget_is_one_reduce(self) -> None:
        """9c.1 found §6 saying 'consider trimming' beside §7's 'hold'."""
        (item,) = _combine(
            [
                row(CONVEXITY, False, REDUCE),
                row(CARRY, False, REDUCE),
            ],
            DecisionVerdict.MAINTAIN,
        )

        assert item.what.startswith("Reduce the hedge")
        # Two rows, and each says which way it goes (cold read).
        assert {r.metric for r in item.readings} == {CONVEXITY, CARRY}
        assert {needs_word(r) for r in item.readings} == {"less hedge"}
        assert item.how == (
            "If you trim, do it at the next roll (no roll is scheduled yet), "
            "not now."
        )

    def test_the_market_verdict_supplies_the_how_for_selling(self) -> None:
        plan = SimpleNamespace(
            recommended_cumulative_sell_pct=30.0,
            value_to_harvest=12_345.0,
        )

        items = _combine(
            [row(CONVEXITY, False, REDUCE), row(CARRY, False, REDUCE)],
            DecisionVerdict.MONETIZE,
            plan=plan,
        )

        # MONETIZE joins the item it explains; it is never a second one, and
        # it brings its own reason with it.
        (item,) = items
        assert item.how.startswith("Sell into strength")
        assert "30%" in item.how
        assert "Market timing: rationale for MONETIZE" in item.why

    def test_without_a_schedule_step_it_does_not_say_sell(self) -> None:
        (item,) = _combine(
            [row(CARRY, False, REDUCE)],
            DecisionVerdict.MONETIZE,
        )

        assert not item.how.startswith("Sell")
        assert item.how.startswith("Take gains")

    def test_convexity_under_with_carry_over_is_a_conflict(self) -> None:
        (item,) = _combine(
            [row(CONVEXITY, False, ADD), row(CARRY, False, REDUCE)],
            DecisionVerdict.AVOID,
        )

        assert item.key == CONFLICT_KEY

    @pytest.mark.parametrize(
        ("verdict", "expected"),
        [
            (DecisionVerdict.AVOID, "If you wait for cheaper protection"),
            (DecisionVerdict.BUY, "Add to the hedge now"),
            (DecisionVerdict.MAINTAIN, "If you add, do it at the next roll"),
        ],
    )
    def test_the_verdict_says_how_to_add(
        self,
        verdict: DecisionVerdict,
        expected: str,
    ) -> None:
        (item,) = _combine([row(VEGA, False, ADD)], verdict)

        assert item.how.startswith(expected)


class TestUnmeasuredNeverVotes:
    def test_an_unmeasured_row_is_its_own_worth_a_look_item(self) -> None:
        items = _combine([row(CONVEXITY, None), row(CARRY, False, REDUCE)])

        keys = {i.key: i for i in items}
        assert keys["measure:compliance"].level is Level.LOOK
        assert keys[breach_key(CARRY)].what.startswith("Reduce the hedge")
        assert len(items) == 2

    def test_it_is_not_read_as_a_pass_and_not_as_a_breach(self) -> None:
        (item,) = _combine([row(CONVEXITY, None)])

        assert item.source is ItemSource.MEASURE
        assert item.level is Level.LOOK

    def test_it_casts_no_vote_against_a_breach(self) -> None:
        """An unmeasured ADD-side row does not turn a REDUCE into a conflict."""
        items = _combine(
            [row(VEGA, None), row(CARRY, False, REDUCE)],
        )

        assert CONFLICT_KEY not in [i.key for i in items]


class TestNoProgramLevelMaintainWhileARowFails:
    @pytest.mark.parametrize("verdict", list(DecisionVerdict))
    @pytest.mark.parametrize(
        "failing",
        [
            [(CARRY, REDUCE)],
            [(CONVEXITY, ADD)],
            [(VEGA, REDUCE)],
            [(CONVEXITY, REDUCE), (CARRY, REDUCE)],
            [(CONVEXITY, ADD), (CARRY, REDUCE)],
        ],
    )
    def test_a_failing_row_always_leaves_a_do_this_item(
        self,
        verdict: DecisionVerdict,
        failing: list[tuple[str, HedgeDirection]],
    ) -> None:
        rows = [row(metric, False, direction) for metric, direction in failing]

        items = _combine(rows, verdict)

        assert any(item.level is Level.DO for item in items)

    @pytest.mark.parametrize("verdict", list(DecisionVerdict))
    def test_every_combination_of_failing_rows(
        self,
        verdict: DecisionVerdict,
    ) -> None:
        for count in (1, 2, 3):
            for metrics in itertools.combinations(
                [(CARRY, REDUCE), (CONVEXITY, ADD), (VEGA, REDUCE)],
                count,
            ):
                rows = [row(m, False, d) for m, d in metrics]
                assert any(i.level is Level.DO for i in _combine(rows, verdict))


class TestWhenNothingFails:
    def test_maintain_buy_and_avoid_add_nothing(self) -> None:
        for verdict in (
            DecisionVerdict.MAINTAIN,
            DecisionVerdict.BUY,
            DecisionVerdict.AVOID,
            DecisionVerdict.INSUFFICIENT_DATA,
        ):
            assert _combine([row(CARRY, True)], verdict) == ()

    def test_no_verdict_adds_nothing(self) -> None:
        assert _combine([row(CARRY, True)], None) == ()

    def test_monetize_is_worth_a_look_never_do_this(self) -> None:
        """#494: a judgement call the operator may decline."""
        (item,) = _combine([row(CARRY, True)], DecisionVerdict.MONETIZE)

        assert item.key == "timing:monetize"
        assert item.level is Level.LOOK
        assert item.source is ItemSource.TIMING

    def test_monetize_beside_an_add_breach_stays_its_own_item(self) -> None:
        """It would contradict the add, so it does not join it."""
        keys = [
            i.key
            for i in _combine(
                [row(VEGA, False, ADD)],
                DecisionVerdict.MONETIZE,
            )
        ]

        assert "timing:monetize" in keys
        assert breach_key(VEGA) in keys


class TestARowWithNoSideToName:
    def test_a_missing_policy_is_a_do_this_with_no_vote(self) -> None:
        """No convexity policy loaded: failing, but on neither side."""
        items = _combine(
            [
                row("Crash convexity", False, None),
                row(CARRY, False, REDUCE),
            ],
        )

        keys = {i.key for i in items}
        assert breach_key("Crash convexity") in keys
        assert CONFLICT_KEY not in keys
        assert all(i.level is Level.DO for i in items)


class TestWeeks:
    def test_the_item_is_dated_by_its_longest_run_never_the_shortest(
        self,
    ) -> None:
        """#492, both orders: (10, 1) must not read as the younger's age."""
        for older, newer in ((CONVEXITY, CARRY), (CARRY, CONVEXITY)):
            runs = {
                breach_key(older): Run(breach_key(older), 10, _SINCE_OLD),
                breach_key(newer): Run(breach_key(newer), 1, _SINCE_NEW),
            }

            (item,) = _combine(
                [row(older, False, REDUCE), row(newer, False, REDUCE)],
                runs=runs,
            )

            assert item.weeks == 10
            assert item.since == _SINCE_OLD
            assert [r.run for r in item.readings] == [
                f"since {format_date(_SINCE_OLD)}, 10th week",
                "new this week",
            ]

    def test_a_conflict_carries_the_longest_too(self) -> None:
        runs = {
            breach_key(VEGA): Run(breach_key(VEGA), 6, _SINCE_OLD),
            breach_key(CARRY): Run(breach_key(CARRY), 1, _SINCE_NEW),
        }

        (item,) = _combine(
            [row(VEGA, False, ADD), row(CARRY, False, REDUCE)],
            runs=runs,
        )

        assert item.weeks == 6
        assert f"since {format_date(_SINCE_OLD)}, 6th week" in [
            r.run for r in item.readings
        ]


class TestStale:
    def test_every_breach_item_says_it_rests_on_old_prices(self) -> None:
        items = _combine([row(CARRY, False, REDUCE)], stale=True)

        assert all(item.stale for item in items)


class TestARunThatMayBeLonger:
    def test_the_item_says_so(self) -> None:
        runs = {
            breach_key(CARRY): Run(
                breach_key(CARRY),
                1,
                _SINCE_NEW,
                may_be_longer=True,
            ),
        }

        (item,) = _combine([row(CARRY, False, REDUCE)], runs=runs)

        assert BREACH_MAY_BE_LONGER_NOTE in item.why

    def test_a_run_that_is_whole_says_nothing(self) -> None:
        runs = {breach_key(CARRY): Run(breach_key(CARRY), 3, _SINCE_OLD)}

        (item,) = _combine([row(CARRY, False, REDUCE)], runs=runs)

        assert BREACH_MAY_BE_LONGER_NOTE not in item.why

    def test_an_item_with_several_rows_names_the_short_one(self) -> None:
        runs = {
            breach_key(CARRY): Run(breach_key(CARRY), 3, _SINCE_OLD),
            breach_key(CONVEXITY): Run(
                breach_key(CONVEXITY),
                1,
                _SINCE_NEW,
                may_be_longer=True,
            ),
        }

        (item,) = _combine(
            [row(CARRY, False, REDUCE), row(CONVEXITY, False, REDUCE)],
            runs=runs,
        )

        assert f"The count for {CONVEXITY} may be longer" in item.why
        assert "this row" not in item.why


class TestTheActChoiceLeadsWithItsCost:
    """B10: 'about $X less theta' is what a trim does, not what it costs."""

    @staticmethod
    def _act(direction: HedgeDirection, verdict: DecisionVerdict) -> str:
        metric = CARRY if direction is REDUCE else VEGA
        standing = BreachStanding(metric, BreachState.DECISION_NEEDED)
        (item,) = _combine(
            [row(metric, False, direction)],
            verdict,
            standings={metric: standing},
        )
        return item.choices[0].detail

    def test_a_trim_at_a_roll_costs_nothing_today(self) -> None:
        detail = self._act(REDUCE, DecisionVerdict.MAINTAIN)

        assert detail.startswith(
            "Trading cost now: nothing today. Trim at the next roll"
        )

    def test_an_add_costs_the_premium(self) -> None:
        detail = self._act(ADD, DecisionVerdict.MAINTAIN)

        assert detail.startswith(
            "Trading cost now: the premium of the protection added."
        )

    def test_selling_into_strength_costs_the_protection_sold(self) -> None:
        detail = self._act(REDUCE, DecisionVerdict.MONETIZE)

        assert detail.startswith("Trading cost now: the protection you sell.")

    def test_a_conflict_says_the_cost_depends_on_the_band(self) -> None:
        (item,) = _combine(
            [row(CONVEXITY, False, ADD), row(CARRY, False, REDUCE)],
        )

        assert item.key == CONFLICT_KEY
        assert item.choices[0].detail.startswith(
            "Trading cost now: it depends on the band",
        )


class TestADecisionsActDate:
    """#677: a decision is due now; its action has the next roll's date."""

    @staticmethod
    def _decision(
        direction: HedgeDirection,
        verdict: DecisionVerdict,
    ) -> ActionItem:
        metric = CARRY if direction is REDUCE else VEGA
        standing = BreachStanding(metric, BreachState.DECISION_NEEDED)
        (item,) = _combine(
            [row(metric, False, direction)],
            verdict,
            standings={metric: standing},
            next_roll=_NEXT_ROLL,
        )
        return item

    def test_a_trim_waits_for_the_roll_the_headline_names(self) -> None:
        item = self._decision(REDUCE, DecisionVerdict.MAINTAIN)

        assert item.act_by == _NEXT_ROLL.by

    @pytest.mark.parametrize(
        ("direction", "verdict"),
        [
            (REDUCE, DecisionVerdict.MONETIZE),
            (ADD, DecisionVerdict.AVOID),
            (ADD, DecisionVerdict.BUY),
        ],
    )
    def test_an_act_no_roll_times_has_no_date(
        self,
        direction: HedgeDirection,
        verdict: DecisionVerdict,
    ) -> None:
        assert self._decision(direction, verdict).act_by is None
