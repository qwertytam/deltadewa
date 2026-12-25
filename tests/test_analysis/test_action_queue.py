"""The action queue: each source, the dedup rules, the ranking and the headline.

Every book, week, reading and date here is invented to exercise the rule; none
is a figure from a real book. The queue under test is always the real builder.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from deltadewa.analysis.action_queue import _merge, build_action_queue
from deltadewa.analysis.compliance import HedgeDirection, IpsComplianceRow
from deltadewa.analysis.decision_matrix import DecisionResult, DecisionVerdict
from deltadewa.analysis.health import NO_LONG_PUTS_CLIFF_DAYS
from deltadewa.analysis.hedge_triggers import (
    HedgeTriggerReason,
    TriggerStatus,
)
from deltadewa.analysis.history_health import (
    HistoryCondition,
    HistoryFinding,
    HistoryHealth,
)
from deltadewa.analysis.market_environment import DataQuality
from deltadewa.analysis.pricing_resolution import OldQuotes
from deltadewa.analysis.provenance import DividendReview, OverrideNote
from deltadewa.analysis.quarterly_review import ReviewStatus
from deltadewa.analysis.queue_items import (
    ActionItem,
    ActionQueue,
    ItemSource,
    Level,
    QueueInputs,
    QueueUnavailable,
    Where,
)
from deltadewa.analysis.queue_sources import (
    CONFLICT_KEY,
    FEED_DOWN_KEY,
    NOT_WORKED_OUT,
    _act_choice,
    describe_leg,
    review_items,
    roll_members_by_item,
    snapshot_roll_keys,
)
from deltadewa.analysis.roll_planner import find_next_roll
from deltadewa.analysis.roll_status import RollStatusRecord, RollVerdict
from deltadewa.analysis.runs import breach_key, roll_key
from deltadewa.constants import ExerciseStyle
from deltadewa.formatters.values import format_date
from deltadewa.portfolio.position import OptionPosition
from deltadewa.reporting.queue_render import item_facts
from tests.queue_helpers import (
    AS_OF,
    CARRY,
    CONVEXITY,
    VEGA,
    cliff_of,
    feed_down,
    ledger,
    queue_of,
    row,
)

from ..test_analysis.test_roll_by import _ips
from ..test_reporting.test_weekly_report import _roll_record

ADD = HedgeDirection.ADD
REDUCE = HedgeDirection.REDUCE
_POLICY = _ips()


def _q(**kw: object) -> ActionQueue:
    return queue_of(_POLICY, **kw)  # type: ignore[arg-type]


def _keys(queue: ActionQueue) -> list[str]:
    return [item.key for item in queue.items]


def _by_key(queue: ActionQueue) -> dict[str, ActionItem]:
    return {item.key: item for item in queue.items}


@dataclass(frozen=True)
class _Snap:
    as_of: date
    ips_compliance_rows: tuple[tuple[str, bool | None], ...] = ()
    roll_now_keys: tuple[str, ...] | None = ()
    worst_roll_verdict: str = "HOLD"
    unpriced_lots: int = 0
    breach_readings: tuple[tuple[str, str, float], ...] = ()


def _decision(verdict: DecisionVerdict) -> DecisionResult:
    return DecisionResult(
        verdict=verdict,
        rationale=f"{verdict.value} because the invented book says so",
        data_quality_note=None,
        hedge_adequacy=None,
        cost_verdict=None,
        gains_available=verdict is DecisionVerdict.MONETIZE,
    )


def _short(record):  # type: ignore[no-untyped-def]
    """The same invented record, held short."""
    position = record.position
    return replace(
        record,
        position=OptionPosition(
            option=position.option,
            quantity=-10,
            exercise_style=ExerciseStyle.EUROPEAN,
        ),
    )


def _weeks_ago(n: int) -> date:
    return AS_OF - timedelta(days=7 * n)


class TestEachSource:
    def test_a_healthy_book_has_an_empty_queue(self) -> None:
        queue = _q(rows=[row(CARRY, True), row(CONVEXITY, True)])

        assert queue.items == ()
        assert queue.headline() == "NOTHING NEEDS YOU"

    def test_the_feed_alarm_is_do_this(self) -> None:
        queue = _q(ledger_=ledger(alarm=feed_down(5)))

        item = _by_key(queue)[FEED_DOWN_KEY]
        assert item.level is Level.DO
        assert item.source is ItemSource.FEED
        assert "RUNBOOK" in item.how
        assert queue.headline().startswith(
            "PRICING FEED DOWN (5 sessions old) — "
            "DO THIS: Restore the pricing feed",
        )

    def test_a_lot_nothing_prices_is_worth_a_look(self) -> None:
        queue = _q(ledger_=ledger(unmeasured=("an invented lot: no quote",)))

        item = _by_key(queue)["feed:unmeasured"]
        assert item.level is Level.LOOK
        assert "1 lot" in item.what

    def test_a_lot_on_an_old_quote_is_worth_a_look_not_the_alarm(self) -> None:
        old = OldQuotes(
            lots=1,
            oldest_sessions=6,
            quotes=True,
            fills=False,
            limit=3,
        )

        queue = _q(
            ledger_=ledger(old_quotes=old),
            rows=[row(CARRY, False, REDUCE)],
        )

        by_key = _by_key(queue)
        assert by_key["feed:old-quotes"].level is Level.LOOK
        assert FEED_DOWN_KEY not in _keys(queue)
        # What rests on prices that include the old quote is marked, with the
        # words the compliance strip and §6 use.
        assert queue.stale_mark == old.mark
        assert by_key[breach_key(CARRY)].stale

    def test_a_pricing_fault_is_worth_a_look(self) -> None:
        queue = _q(ledger_=ledger(faults=("an invented fault",)))

        assert _by_key(queue)["feed:fault"].level is Level.LOOK

    def test_an_active_override_is_worth_a_look(self) -> None:
        note = OverrideNote(
            key="book.spot",
            label="Spot",
            value=5000.0,
            fetched=5100.0,
            set_at=datetime(2026, 7, 20, 15, tzinfo=UTC),
            age_days=16,
            unreviewed_days=3,
            max_age_days=7,
            reason="the close is wrong",
        )

        queue = _q(ledger_=ledger(overrides=(note,)))

        item = _by_key(queue)["override:book.spot"]
        assert item.level is Level.LOOK
        assert item.source is ItemSource.OVERRIDE
        assert item.since == date(2026, 7, 20)
        assert "the feed says" in item.why

    def test_a_due_dividend_is_do_this_and_a_current_one_is_nothing(
        self,
    ) -> None:
        due = DividendReview(
            value=0.015,
            confirmed_at=datetime(2026, 3, 1, tzinfo=UTC),
            age_days=157,
            max_age_days=105,
            interval_days=91,
        )
        current = replace(due, age_days=10)

        assert (
            _by_key(_q(ledger_=ledger(dividend=due)))["dividend:yield"].level
            is Level.DO
        )
        assert _q(ledger_=ledger(dividend=current)).items == ()

    def test_stale_market_readings_are_worth_a_look(self) -> None:
        queue = _q(
            ledger_=ledger(
                market_data_quality=DataQuality.STALE,
                oldest_series="vix",
            ),
        )

        item = _by_key(queue)["market:series"]
        assert item.level is Level.LOOK
        assert item.source is ItemSource.MARKET

    def test_a_breached_row_is_do_this(self) -> None:
        queue = _q(rows=[row(CARRY, False, REDUCE)])

        assert _by_key(queue)[breach_key(CARRY)].level is Level.DO

    def test_an_unmeasured_row_is_worth_a_look(self) -> None:
        queue = _q(rows=[row(CONVEXITY, None)])

        assert _by_key(queue)["measure:compliance"].level is Level.LOOK

    def test_a_roll_now_leg_is_do_this(self) -> None:
        record = _roll_record(RollVerdict.ROLL)

        queue = _q(records=[record])

        (item,) = [i for i in queue.items if i.source is ItemSource.ROLL]
        assert item.level is Level.DO
        assert item.key == roll_key(None, record.position.position_id)
        assert item.what.endswith("now")
        assert item.weeks == 1

    def test_a_dated_roll_is_worth_a_look_with_its_date(self) -> None:
        record = _roll_record(RollVerdict.REVIEW, days_to_maturity=200)

        queue = _q(records=[record])

        (item,) = [i for i in queue.items if i.source is ItemSource.ROLL]
        assert item.level is Level.LOOK
        assert item.by is not None
        assert queue.headline().startswith("WORTH A LOOK: Roll ")
        assert f"by {format_date(item.by)}" in queue.headline()

    @pytest.mark.parametrize("verdict", [RollVerdict.HOLD, RollVerdict.MONITOR])
    def test_a_leg_with_nothing_to_do_has_no_item(
        self,
        verdict: RollVerdict,
    ) -> None:
        assert _q(records=[_roll_record(verdict)]).items == ()

    def test_a_short_put_graded_roll_has_no_standalone_roll(self) -> None:
        """#495: the badge alone said nothing to do."""
        record = _short(_roll_record(RollVerdict.ROLL))

        queue = _q(records=[record])

        (item,) = [i for i in queue.items if i.source is ItemSource.ROLL]
        assert item.level is Level.LOOK
        assert "No standalone roll" in item.what
        assert "decide with its structure" in item.what

    def test_a_lot_past_its_expiry_is_do_this(self) -> None:
        record = _roll_record(
            RollVerdict.EXPIRED,
            days_to_maturity=-3,
            maturity=datetime(2026, 8, 2, tzinfo=UTC),
        )

        queue = _q(records=[record])

        item = _by_key(queue)["expiry:2026-08-02"]
        assert item.level is Level.DO
        assert item.source is ItemSource.EXPIRY
        assert item.since == date(2026, 8, 2)

    def test_a_short_cliff_runway_is_worth_a_look_with_its_date(self) -> None:
        queue = _q(cliff=cliff_of(60))

        item = _by_key(queue)["cliff:runway"]
        assert item.level is Level.LOOK
        assert item.by == AS_OF + timedelta(days=60)

    @pytest.mark.parametrize(
        "days",
        [
            None,
            NO_LONG_PUTS_CLIFF_DAYS,
            _POLICY.convexity.cliff_review_days + 1,
        ],
    )
    def test_no_runway_to_speak_of_has_no_item(self, days: int | None) -> None:
        cliff = None if days is None else cliff_of(days)

        assert _q(cliff=cliff).items == ()

    def test_a_delta_or_gamma_action_is_worth_a_look(self) -> None:
        reading = HedgeTriggerReason("Gamma drift", TriggerStatus.ACTION, "why")
        ok = HedgeTriggerReason("Net delta vs target", TriggerStatus.OK, "ok")
        triggers = SimpleNamespace(delta=ok, gamma=reading)

        queue = _q(triggers=triggers)

        assert _keys(queue) == ["trigger:gamma"]
        assert queue.items[0].level is Level.LOOK

    def test_a_trigger_item_reads_as_a_choice_not_an_order(self) -> None:
        """B10: Worth a look, so its How must not read as 'do this now'."""
        reading = HedgeTriggerReason("Gamma drift", TriggerStatus.ACTION, "why")
        ok = HedgeTriggerReason("Net delta vs target", TriggerStatus.OK, "ok")
        triggers = SimpleNamespace(delta=ok, gamma=reading)

        (item,) = _q(triggers=triggers).items

        assert item.level is Level.LOOK
        assert item.how.startswith("If you rebalance, ")
        assert item.how.endswith("so this can wait.")
        assert "not a policy limit" in item.how

    def test_theta_expiry_and_rally_are_never_queued(self) -> None:
        """They repeat carry and roll, which the queue already says."""
        action = HedgeTriggerReason("x", TriggerStatus.ACTION, "why")
        triggers = SimpleNamespace(
            delta=HedgeTriggerReason("d", TriggerStatus.OK, ""),
            gamma=HedgeTriggerReason("g", TriggerStatus.OK, ""),
            theta=action,
            expiry=action,
            rally=action,
        )

        assert _q(triggers=triggers).items == ()


class TestDedup:
    def test_one_item_per_key_and_the_more_urgent_wins(self) -> None:
        low = _item("same", Level.LOOK)
        high = _item("same", Level.DO)

        assert _merge([low, high])["same"] is high
        assert _merge([high, low])["same"] is high

    def test_the_feed_alarm_leaves_what_it_does_not_say(self) -> None:
        """Its sentence names the chain and the rate, and nothing else."""
        old = OldQuotes(
            lots=1,
            oldest_sessions=6,
            quotes=True,
            fills=False,
            limit=3,
        )
        queue = _q(
            ledger_=ledger(
                alarm=feed_down(5),
                old_quotes=old,
                market_data_quality=DataQuality.STALE,
                oldest_series="vix",
            ),
            rows=[row(CONVEXITY, None)],
        )

        # Stale market readings are independent of the prices, a lot on an old
        # quote is not what the alarm says, and a row can be unmeasured with
        # every lot priced: none of the three is hidden by the alarm.
        assert set(_keys(queue)) == {
            FEED_DOWN_KEY,
            "feed:old-quotes",
            "market:series",
            "measure:compliance",
        }

    def test_a_lot_nothing_prices_subsumes_the_unmeasured_rows(self) -> None:
        queue = _q(
            ledger_=ledger(unmeasured=("an invented lot",)),
            rows=[row(CARRY, None), row(CONVEXITY, None), row(VEGA, None)],
        )

        assert _keys(queue) == ["feed:unmeasured"]

    def test_an_unmeasured_row_stands_when_nothing_explains_it(self) -> None:
        assert _keys(_q(rows=[row(CONVEXITY, None)])) == ["measure:compliance"]

    def test_the_legs_of_one_structure_are_one_item(self) -> None:
        long_leg = _roll_record(RollVerdict.ROLL, strike=5300.0)
        short_leg = _short(_roll_record(RollVerdict.ROLL, strike=5000.0))
        long_leg.position.structure_id = "spread-1"
        short_leg.position.structure_id = "spread-1"

        queue = _q(records=[long_leg, short_leg])

        (item,) = [i for i in queue.items if i.source is ItemSource.ROLL]
        assert item.key == "roll:spread-1"
        assert "5,300" in item.what
        assert "5,000" in item.what

    def test_a_cliff_already_covered_by_a_due_roll_becomes_its_reason(
        self,
    ) -> None:
        record = _roll_record(RollVerdict.ROLL)

        queue = _q(
            records=[record],
            cliff=cliff_of(10, record.position.position_id),
        )

        assert "cliff:runway" not in _keys(queue)
        (item,) = [i for i in queue.items if i.source is ItemSource.ROLL]
        assert "convexity cliff" in item.why or "runway 10 days" in item.why

    def test_another_legs_roll_does_not_take_the_cliff(self) -> None:
        """#576: the runway belongs to the leg it was measured from."""
        queue = _q(
            records=[_roll_record(RollVerdict.ROLL)],
            cliff=cliff_of(10, "some-other-leg"),
        )

        assert "cliff:runway" in _keys(queue)
        (item,) = [i for i in queue.items if i.source is ItemSource.ROLL]
        assert "runway" not in item.why

    def test_a_cliff_with_no_roll_due_stays(self) -> None:
        record = _roll_record(RollVerdict.HOLD)
        queue = _q(
            records=[record],
            cliff=cliff_of(10, record.position.position_id),
        )

        assert "cliff:runway" in _keys(queue)

    def test_lots_expiring_one_day_are_one_item_and_two_days_are_two(
        self,
    ) -> None:
        day = datetime(2026, 8, 2, tzinfo=UTC)
        other = datetime(2026, 7, 31, tzinfo=UTC)
        same = [
            _roll_record(
                RollVerdict.EXPIRED,
                strike=s,
                days_to_maturity=-3,
                maturity=day,
            )
            for s in (4000.0, 4100.0)
        ]
        later = _roll_record(
            RollVerdict.EXPIRED,
            strike=4200.0,
            days_to_maturity=-5,
            maturity=other,
        )

        queue = _q(records=[*same, later])

        expiries = [i for i in queue.items if i.source is ItemSource.EXPIRY]
        assert sorted(i.key for i in expiries) == [
            "expiry:2026-07-31",
            "expiry:2026-08-02",
        ]
        assert "2 lots" in _by_key(queue)["expiry:2026-08-02"].what

    def test_the_monetization_steps_that_fire_are_the_monetize_items_how(
        self,
    ) -> None:
        plan = SimpleNamespace(
            recommended_cumulative_sell_pct=30.0,
            value_to_harvest=12_345.0,
        )

        queue = _q(
            rows=[row(CARRY, True)],
            decision=_decision(DecisionVerdict.MONETIZE),
            monetization=plan,
        )

        item = _by_key(queue)["timing:monetize"]
        assert "30%" in item.how
        assert "$12,345" in item.how


class TestWhatTheAuditsFound:
    """The 9c.4 audits' findings, each pinned."""

    def test_two_roll_bys_in_one_structure_show_the_earlier_window(
        self,
    ) -> None:
        later = _roll_record(RollVerdict.REVIEW, days_to_maturity=260)
        earlier = _roll_record(RollVerdict.REVIEW, days_to_maturity=200)
        for legs in ((later, earlier), (earlier, later)):
            for leg in legs:
                leg.position.structure_id = "spread-1"

            queue = _q(records=list(legs))

            (item,) = [i for i in queue.items if i.source is ItemSource.ROLL]
            assert item.by is not None
            assert item.by <= (
                earlier.position.option.maturity_date.date()
                - timedelta(days=_POLICY.triggers.roll_at_months_remaining * 30)
            )

    def test_a_roll_by_on_a_closed_day_is_due_the_session_before(self) -> None:
        from deltadewa.marketdata.chain import is_trading_day

        record = _roll_record(RollVerdict.REVIEW, days_to_maturity=200)
        queue = _q(records=[record])
        (item,) = [i for i in queue.items if i.source is ItemSource.ROLL]

        assert item.by is not None
        assert is_trading_day(item.by)

    def test_an_unchecked_review_is_not_hidden_by_a_checked_sibling(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from deltadewa.analysis import queue_sources
        from deltadewa.analysis.roll_status import evaluate_roll_status

        from ..test_analysis import test_roll_by as shapes

        shapes._convexity(monkeypatch, shapes._IN_BAND)
        first = shapes._put(days=400, strike=4_500.0)
        second = shapes._put(days=400, strike=4_400.0)
        first.structure_id = second.structure_id = "spread-1"
        first_record, second_record = evaluate_roll_status(
            shapes._book(first, second),
            shapes._ips(),
        )
        # Both are rally-only REVIEWs at CHECKED. One's condition could not be
        # evaluated (#471), which its sibling's CHECKED must not hide.
        monkeypatch.setattr(
            queue_sources,
            "rally_review_unchecked",
            lambda record: record is second_record,
        )

        queue = _q(records=[first_record, second_record])

        (item,) = [i for i in queue.items if i.source is ItemSource.ROLL]
        assert item.what.startswith("Review ")
        assert item.level is Level.LOOK

    def test_a_short_leg_graded_roll_is_named_beside_its_structures_item(
        self,
    ) -> None:
        long_leg = _roll_record(RollVerdict.ROLL, strike=5300.0)
        short_leg = _short(_roll_record(RollVerdict.ROLL, strike=5000.0))
        long_leg.position.structure_id = "spread-1"
        short_leg.position.structure_id = "spread-1"

        queue = _q(records=[long_leg, short_leg])

        (item,) = [i for i in queue.items if i.source is ItemSource.ROLL]
        assert "rolls with this structure" in item.why
        assert "short PUT 5,000" in item.why

    def test_a_standalone_short_put_graded_review_has_an_item(self) -> None:
        record = _short(_roll_record(RollVerdict.REVIEW))

        queue = _q(records=[record])

        (item,) = [i for i in queue.items if i.source is ItemSource.ROLL]
        assert "No standalone roll" in item.what

    def test_legs_say_their_side(self) -> None:
        queue = _q(records=[_short(_roll_record(RollVerdict.ROLL))])

        (item,) = [i for i in queue.items if i.source is ItemSource.ROLL]
        assert "short PUT" in item.what

    def test_a_cliff_inside_the_window_says_already_not_runway_zero(
        self,
    ) -> None:
        item = _by_key(_q(cliff=cliff_of(0)))["cliff:runway"]

        assert "already inside" in item.what
        assert "runway" not in item.what
        assert item.by is None

    def test_a_deferred_roll_does_not_absorb_the_cliff(self) -> None:
        deferred = _item(
            "roll:a",
            Level.LOOK,
            source=ItemSource.ROLL,
        )
        cliff = _item(
            "cliff:runway",
            Level.LOOK,
            source=ItemSource.CLIFF,
            by=date(2026, 10, 1),
        )
        merged = {i.key: i for i in (deferred, cliff)}

        from deltadewa.analysis.action_queue import _fold_cliff

        _fold_cliff(merged, frozenset({"roll:a"}))

        assert "cliff:runway" in merged
        assert merged["roll:a"] == deferred

    def test_a_dated_roll_due_before_the_cliff_absorbs_it(self) -> None:
        dated = _item(
            "roll:a",
            Level.LOOK,
            source=ItemSource.ROLL,
            by=date(2026, 9, 1),
        )
        cliff = _item(
            "cliff:runway",
            Level.LOOK,
            source=ItemSource.CLIFF,
            by=date(2026, 10, 1),
        )
        merged = {i.key: i for i in (dated, cliff)}

        from deltadewa.analysis.action_queue import _fold_cliff

        _fold_cliff(merged, frozenset({"roll:a"}))

        assert "cliff:runway" not in merged
        assert "cliff" in merged["roll:a"].why.lower() or "runway" in (
            merged["roll:a"].why
        )

    def test_a_lot_is_expired_on_the_program_day_not_the_boot_day(self) -> None:
        """An app left running past midnight agrees with the Settle form."""
        record = _roll_record(
            # The record was priced on an earlier valuation date.
            RollVerdict.HOLD,
            days_to_maturity=1,
            maturity=datetime(2026, 8, 6, tzinfo=UTC),
        )

        before = _q(records=[record], as_of=date(2026, 8, 5))
        after = _q(records=[record], as_of=date(2026, 8, 6))

        assert "expiry:2026-08-06" not in _keys(before)
        assert "expiry:2026-08-06" in _keys(after)
        assert not [i for i in after.items if i.source is ItemSource.ROLL]

    def test_the_headline_is_one_line(self) -> None:
        item = _item("x:y", Level.DO)
        item = replace(item, what="Reduce\nthe hedge\r\nnow")
        queue = ActionQueue(items=(item,), feed_alarm=None)

        assert "\n" not in queue.headline()
        assert "\r" not in queue.headline()

    def test_the_queue_says_the_same_as_the_roll_plan_for_a_leg(self) -> None:
        """The words come from the plan's own rationale, never a second one."""
        from deltadewa.analysis.roll_planner import leg_action

        record = _roll_record(RollVerdict.ROLL)

        queue = _q(records=[record])

        (item,) = [i for i in queue.items if i.source is ItemSource.ROLL]
        decided = leg_action(record, ips_triggers=_POLICY.triggers)
        assert decided is not None
        assert item.why.startswith(decided.rationale)


class TestTheSizeOfATrim:
    """A carry breach says how big a trim, wherever it says to act (#556)."""

    _SIZE = "At least 38% off every option lot."

    def _carry(self) -> IpsComplianceRow:
        return replace(row(CARRY, False, REDUCE), remedy=self._SIZE)

    def test_the_reduce_item_says_it(self) -> None:
        item = _by_key(_q(rows=[self._carry()]))[breach_key(CARRY)]

        assert item.how is not None
        assert item.how.endswith(self._SIZE)

    def test_so_does_the_conflict_item(self) -> None:
        queue = _q(rows=[self._carry(), row(CONVEXITY, False, ADD)])

        item = _by_key(queue)[CONFLICT_KEY]

        # Under the choice it sizes, and nowhere else (#593).
        assert item.how == ""
        assert self._SIZE.rstrip(".") in item.choices[0].detail

    def test_a_restructure_is_costed_only_on_priced_candidates(self) -> None:
        """With no candidate priced the choice says so (#662)."""
        rows = [self._carry(), row(CONVEXITY, False, ADD)]

        priced = _by_key(_q(rows=rows))[CONFLICT_KEY].choices
        unpriced = _by_key(_q(rows=rows, candidates_priced=False))[
            CONFLICT_KEY
        ].choices

        assert "Cannot be costed" not in priced[-3].detail
        restructure = next(
            c for c in unpriced if c.label == "Restructure the hedge"
        )
        assert restructure.detail.startswith(
            "Cannot be costed: the candidates are not priced.",
        )

    def test_a_row_with_no_size_names_what_it_does_not_work_out(self) -> None:
        """The three readings are named, never "the other readings" (#662)."""
        act = _act_choice(
            "Act",
            "Move it",
            [row(CONVEXITY, False, ADD)],
            "Trading cost now: nothing",
        )

        assert NOT_WORKED_OUT in act.detail
        assert "other readings" not in act.detail
        assert NOT_WORKED_OUT == (
            "This page does not work out its effect on convexity, vega or "
            "the net loss"
        )

    def test_a_decision_says_what_choosing_nothing_does(self) -> None:
        queue = _q(rows=[self._carry(), row(CONVEXITY, False, ADD)])

        assert _by_key(queue)[CONFLICT_KEY].default == (
            "If you choose nothing, the book does not change, and this stays "
            "under Do this with its week count growing."
        )

    def test_a_row_with_nothing_to_size_adds_nothing(self) -> None:
        item = _by_key(_q(rows=[row(CARRY, False, REDUCE)]))[breach_key(CARRY)]

        assert item.how == (
            "If you trim, do it at the next roll (no roll is scheduled yet), "
            "not now."
        )


class TestTheNextRoll:
    """The next roll an act names is read once, for queue and headline."""

    def test_an_act_names_the_roll_and_its_date(self) -> None:
        record = _roll_record(RollVerdict.REVIEW, days_to_maturity=200)

        queue = _q(records=[record], rows=[row(CARRY, False, REDUCE)])

        (roll,) = [i for i in queue.items if i.source is ItemSource.ROLL]
        breach = _by_key(queue)[breach_key(CARRY)]
        assert roll.by is not None
        # The roll's own item and the Act text read one date.
        assert f"by {format_date(roll.by)}" in breach.how
        assert describe_leg(record.position) in breach.how

    def test_a_roll_that_is_due_now_says_so(self) -> None:
        queue = _q(
            records=[_roll_record(RollVerdict.ROLL)],
            rows=[row(CARRY, False, REDUCE)],
        )

        assert ", now)" in _by_key(queue)[breach_key(CARRY)].how

    def test_an_add_names_the_roll_too(self) -> None:
        record = _roll_record(RollVerdict.REVIEW, days_to_maturity=200)

        queue = _q(records=[record], rows=[row(CONVEXITY, False, ADD)])

        how = _by_key(queue)[breach_key(CONVEXITY)].how
        assert describe_leg(record.position) in how
        assert how.startswith("If you add, do it at the next roll (")

    def test_no_roll_says_none_is_scheduled(self) -> None:
        queue = _q(rows=[row(CONVEXITY, False, ADD)])

        assert "(no roll is scheduled yet)" in (
            _by_key(queue)[breach_key(CONVEXITY)].how
        )

    def test_the_earliest_window_is_the_next_roll(self) -> None:
        near = _roll_record(RollVerdict.REVIEW, days_to_maturity=200)
        far = _roll_record(
            RollVerdict.REVIEW,
            days_to_maturity=400,
            strike=4000.0,
        )

        found = find_next_roll([far, near], ips_triggers=_POLICY.triggers)

        assert found is not None
        assert found.legs == (near.position,)
        assert found.opens is not None
        assert found.by is not None
        assert not found.due_now

    def test_legs_that_roll_together_are_named_together(self) -> None:
        near = _roll_record(RollVerdict.REVIEW, days_to_maturity=200)
        other = _roll_record(
            RollVerdict.HOLD,
            days_to_maturity=400,
            strike=4000.0,
        )
        near.position.structure_id = other.position.structure_id = "tag"

        found = find_next_roll([near, other], ips_triggers=_POLICY.triggers)

        assert found is not None
        assert set(found.legs) == {near.position, other.position}

    def test_an_expired_lot_is_due_now(self) -> None:
        record = _roll_record(
            RollVerdict.EXPIRED,
            days_to_maturity=-3,
            maturity=datetime(2026, 8, 2, tzinfo=UTC),
        )

        found = find_next_roll([record], ips_triggers=_POLICY.triggers)

        assert found is not None
        assert found.due_now
        assert found.by is None
        assert "expired" in found.why

    def test_no_legs_is_no_roll(self) -> None:
        assert find_next_roll([], ips_triggers=_POLICY.triggers) is None


def _item(
    key: str,
    level: Level,
    *,
    source: ItemSource = ItemSource.BREACH,
    by: date | None = None,
    weeks: int | None = None,
) -> ActionItem:
    return ActionItem(
        key=key,
        level=level,
        what=key,
        why="",
        by=by,
        since=None,
        weeks=weeks,
        how="",
        source=source,
        where="section-compliance",
    )


class TestRanking:
    def test_do_this_before_worth_a_look(self) -> None:
        queue = _q(
            rows=[row(CONVEXITY, None), row(CARRY, False, REDUCE)],
            ledger_=ledger(faults=("f",)),
        )

        levels = [item.level for item in queue.items]
        assert levels == sorted(levels, key=lambda lv: -lv.rank)
        assert queue.items[0].level is Level.DO

    def test_inside_a_level_the_feed_comes_first(self) -> None:
        queue = _q(
            ledger_=ledger(alarm=feed_down(5)),
            rows=[row(CARRY, False, REDUCE)],
            records=[_roll_record(RollVerdict.ROLL)],
        )

        assert queue.items[0].key == FEED_DOWN_KEY

    def test_the_source_order_inside_do_this(self) -> None:
        """Feed, breach (decision-needed first), roll, expiry, dividend."""
        due = DividendReview(
            value=0.015,
            confirmed_at=None,
            age_days=None,
            max_age_days=105,
            interval_days=91,
        )
        expired = _roll_record(
            RollVerdict.EXPIRED,
            days_to_maturity=-3,
            maturity=datetime(2026, 8, 2, tzinfo=UTC),
        )
        queue = _q(
            ledger_=ledger(alarm=feed_down(5), dividend=due),
            rows=[row(CONVEXITY, False, ADD), row(CARRY, False, REDUCE)],
            records=[expired, _roll_record(RollVerdict.ROLL)],
        )

        sources = [i.source for i in queue.items if i.level is Level.DO]
        assert sources == [
            ItemSource.FEED,
            ItemSource.BREACH,
            ItemSource.ROLL,
            ItemSource.EXPIRY,
            ItemSource.DIVIDEND,
        ]
        assert queue.items[1].key == CONFLICT_KEY

    def test_a_decision_needed_outranks_an_ordinary_breach(self) -> None:
        queue = _q(
            rows=[
                row("Another row", False, None),
                row(CONVEXITY, False, ADD),
                row(CARRY, False, REDUCE),
            ],
        )

        assert queue.items[0].key == CONFLICT_KEY

    def test_the_soonest_deadline_first_and_none_last(self) -> None:
        soon = _item(
            "roll:a", Level.LOOK, source=ItemSource.ROLL, by=date(2026, 9, 1)
        )
        later = _item(
            "roll:b", Level.LOOK, source=ItemSource.ROLL, by=date(2026, 10, 1)
        )
        open_ended = _item("roll:c", Level.LOOK, source=ItemSource.ROLL)
        merged = _merge([open_ended, later, soon])

        from deltadewa.analysis.action_queue import _rank_key

        ordered = sorted(merged.values(), key=_rank_key)

        assert [i.key for i in ordered] == ["roll:a", "roll:b", "roll:c"]

    def test_the_longest_run_first_then_the_key(self) -> None:
        from deltadewa.analysis.action_queue import _rank_key

        items = [
            _item("breach:b", Level.DO, weeks=2),
            _item("breach:a", Level.DO, weeks=2),
            _item("breach:c", Level.DO, weeks=9),
        ]

        ordered = sorted(items, key=_rank_key)

        assert [i.key for i in ordered] == ["breach:c", "breach:a", "breach:b"]

    def test_the_order_does_not_depend_on_the_order_of_the_inputs(self) -> None:
        """The same book in any order reads the same, key for key."""
        records = [
            _roll_record(RollVerdict.ROLL, strike=s)
            for s in (4000.0, 4100.0, 4200.0)
        ]
        rows = [
            row(CARRY, False, REDUCE),
            row(VEGA, None),
            row(CONVEXITY, True),
        ]
        baseline = _keys(_q(records=records, rows=rows))

        for legs in itertools.permutations(records):
            for rows_in_order in (rows, rows[::-1]):
                queue = _q(records=list(legs), rows=list(rows_in_order))
                assert _keys(queue) == baseline


class TestTheHeadline:
    def test_no_action_is_not_a_word_the_queue_says(self) -> None:
        """#494: it is retired."""
        for queue in (
            _q(),
            _q(rows=[row(CARRY, True)]),
            _q(rows=[row(CARRY, False, REDUCE)]),
            _q(
                decision=_decision(DecisionVerdict.MONETIZE),
                rows=[row(CARRY, True)],
            ),
        ):
            assert "NO ACTION" not in queue.headline()

    @pytest.mark.parametrize("verdict", list(DecisionVerdict))
    def test_a_do_this_item_always_leads_the_headline(
        self,
        verdict: DecisionVerdict,
    ) -> None:
        queue = _q(
            rows=[row(CARRY, False, REDUCE)],
            decision=_decision(verdict),
        )

        assert queue.level is Level.DO
        assert queue.headline().startswith("DO THIS: ")

    def test_monetize_with_no_breach_does_not_read_as_nothing(self) -> None:
        """#494: a verdict of MONETIZE cannot sit under a quiet subject."""
        queue = _q(
            rows=[row(CARRY, True)],
            decision=_decision(DecisionVerdict.MONETIZE),
        )

        assert queue.headline().startswith("WORTH A LOOK: ")
        assert queue.level is Level.LOOK

    def test_the_rest_are_counted(self) -> None:
        queue = _q(
            rows=[row(CARRY, False, REDUCE), row(CONVEXITY, None)],
            ledger_=ledger(faults=("f",)),
        )

        assert queue.headline().endswith("(+2 more)")

    def test_the_alarm_prefix_composes_and_never_replaces(self) -> None:
        queue = _q(
            ledger_=ledger(alarm=feed_down(5)),
            rows=[row(CARRY, False, REDUCE)],
        )

        head = queue.headline()
        assert head.startswith("PRICING FEED DOWN (5 sessions old) — DO THIS: ")
        assert head.endswith("(+1 more)")

    def test_a_standing_roll_now_is_do_this_and_outranks_a_look(self) -> None:
        """#472: a state, not an event."""
        record = _roll_record(RollVerdict.ROLL)
        key = roll_key(None, record.position.position_id)
        history = [
            _Snap(_weeks_ago(n), roll_now_keys=(key,)) for n in (3, 2, 1)
        ]

        queue = _q(
            records=[record],
            history=history,
            ledger_=ledger(faults=("f",)),
        )

        assert queue.items[0].key == key
        assert queue.items[0].level is Level.DO
        assert queue.items[0].weeks == 4
        assert "4th week" in " ".join(item_facts(queue.items[0], None))

    def test_grouping_lots_does_not_restart_the_queue_count(self) -> None:
        """#565: the weeks recorded under a lot's own key carry to its tag."""
        record = _roll_record(RollVerdict.ROLL)
        own = roll_key(None, record.position.position_id)
        position = record.position
        grouped = replace(
            record,
            position=OptionPosition(
                option=position.option,
                quantity=position.quantity,
                position_id=position.position_id,
                structure_id="spread-1",
                exercise_style=ExerciseStyle.EUROPEAN,
            ),
        )
        history = [
            _Snap(_weeks_ago(n), roll_now_keys=(own,)) for n in (3, 2, 1)
        ]

        queue = _q(records=[grouped], history=history)

        (item,) = queue.items
        assert item.key == roll_key("spread-1", position.position_id)
        assert item.weeks == 4

    @pytest.mark.parametrize(
        "verdict",
        [RollVerdict.REVIEW, RollVerdict.MONITOR, RollVerdict.HOLD],
    )
    def test_a_roll_by_delay_or_checked_leg_is_never_do_this(
        self,
        verdict: RollVerdict,
    ) -> None:
        queue = _q(records=[_roll_record(verdict, days_to_maturity=200)])

        assert all(item.level is not Level.DO for item in queue.items)

    @pytest.mark.parametrize("order", ["old-first", "old-last"])
    def test_two_breaches_are_never_dated_by_the_younger(
        self,
        order: str,
    ) -> None:
        """#492: a breach of 10 weeks beside a new one reads 10, not 1."""
        rows = [row(CONVEXITY, False, REDUCE), row(CARRY, False, REDUCE)]
        if order == "old-last":
            rows.reverse()
        history = [
            _Snap(
                _weeks_ago(n),
                ips_compliance_rows=((CONVEXITY, False), (CARRY, True)),
            )
            for n in range(9, 0, -1)
        ]

        queue = _q(rows=rows, history=history)

        (item,) = [i for i in queue.items if i.source is ItemSource.BREACH]
        assert item.weeks == 10
        # Each row says its own start and run where they differ, and the
        # item says nothing of its own (#666).
        assert not any("week" in f for f in item_facts(item, None))
        assert [r.run for r in item.readings] == [
            (
                f"since {format_date(_weeks_ago(9))}, "
                "the first weekly digest on record, 10th week"
            ),
            "new since the last weekly digest",
        ]

    def test_rows_that_differ_name_the_oldest_in_the_item(self) -> None:
        """B10: 'new this week' beside 'standing since' read as a clash."""
        rows = [row(CONVEXITY, False, REDUCE), row(CARRY, False, REDUCE)]
        history = [
            _Snap(
                _weeks_ago(n),
                ips_compliance_rows=((CONVEXITY, False), (CARRY, True)),
            )
            for n in range(3, 0, -1)
        ]

        queue = _q(rows=rows, history=history)

        (item,) = [i for i in queue.items if i.source is ItemSource.BREACH]
        facts = item_facts(item, None)
        since = format_date(_weeks_ago(3))
        assert (
            f"since {since}, the first weekly digest on record, 4th week"
            in [r.run for r in item.readings]
        )
        assert not any("since" in f.lower() for f in facts)

    def test_rows_that_agree_say_so_for_all_of_them(self) -> None:
        rows = [row(CONVEXITY, False, REDUCE), row(CARRY, False, REDUCE)]
        history = [
            _Snap(
                _weeks_ago(n),
                ips_compliance_rows=((CONVEXITY, False), (CARRY, False)),
            )
            for n in (2, 1)
        ]

        queue = _q(rows=rows, history=history)

        (item,) = [i for i in queue.items if i.source is ItemSource.BREACH]
        since = format_date(_weeks_ago(2))
        assert (
            f"Both readings have stood since {since}, the first weekly "
            "digest on record (3rd week)."
        ) in item_facts(item, None)
        assert all(r.run == "" for r in item.readings)

    def test_one_reading_keeps_the_plain_line(self) -> None:
        queue = _q(rows=[row(CARRY, False, REDUCE)])

        (item,) = [i for i in queue.items if i.source is ItemSource.BREACH]
        assert "Standing since" in " ".join(item_facts(item, None))

    def test_a_missing_week_is_counted_and_said(self) -> None:
        """9d.3 (#548): a roll held on both sides of a missing digest."""
        record = _roll_record(RollVerdict.ROLL)
        key = roll_key(None, record.position.position_id)
        history = [_Snap(_weeks_ago(n), roll_now_keys=(key,)) for n in (3, 1)]

        queue = _q(records=[record], history=history)

        (item,) = queue.items
        assert (item.weeks, item.unrecorded_weeks) == (4, 1)
        assert item.since == _weeks_ago(3)
        facts = item_facts(item, None)
        since = format_date(_weeks_ago(3))
        assert (
            f"Standing since {since}, the first weekly digest "
            "on record (4th week, 1 not recorded)."
        ) in facts

    def test_a_grouped_breach_says_its_longest_runs_missing_weeks(
        self,
    ) -> None:
        rows = [row(CONVEXITY, False, REDUCE), row(CARRY, False, REDUCE)]
        history = [
            _Snap(
                _weeks_ago(n),
                ips_compliance_rows=((CONVEXITY, False), (CARRY, True)),
            )
            for n in (4, 3, 1)
        ]

        queue = _q(rows=rows, history=history)

        (item,) = [i for i in queue.items if i.source is ItemSource.BREACH]
        assert (item.weeks, item.unrecorded_weeks) == (5, 1)
        assert (
            "the first weekly digest on record, 5th week, 1 not recorded"
            in item.readings[0].run
        )

    def test_two_expiries_at_one_strike_keep_separate_runs(self) -> None:
        """The 9c.1 reduction: a label (type, strike) named both lots."""
        near = _roll_record(
            RollVerdict.ROLL, strike=4150.0, days_to_maturity=30
        )
        far = _roll_record(RollVerdict.ROLL, strike=4150.0, days_to_maturity=60)
        history = [
            _Snap(
                _weeks_ago(1),
                roll_now_keys=(roll_key(None, near.position.position_id),),
            ),
        ]

        queue = _q(records=[near, far], history=history)

        by_key = _by_key(queue)
        assert by_key[roll_key(None, near.position.position_id)].weeks == 2
        assert by_key[roll_key(None, far.position.position_id)].weeks == 1


class TestEveryDoThisItemSaysWhen:
    """An undated Do-this item says what is owed now; a dated one its date."""

    def test_an_undated_decision_says_decide_now(self) -> None:
        item = replace(_item("decision", Level.DO), needs_decision=True)

        assert item_facts(item, None)[0] == "Decide now."

    def test_a_decision_whose_act_waits_says_when_the_act_is_due(self) -> None:
        """#677: the decision is due now and the action by the roll's date."""
        by = AS_OF + timedelta(days=9)
        item = replace(
            _item("decision", Level.DO),
            needs_decision=True,
            act_by=by,
        )

        assert item_facts(item, None)[0] == (
            f"Decide now; act by {format_date(by)}."
        )

    def test_an_undated_task_says_do_now(self) -> None:
        facts = item_facts(_item("task", Level.DO), None)

        assert facts[0] == "Do now."

    def test_a_dated_item_says_its_date_and_not_due_now(self) -> None:
        by = AS_OF + timedelta(days=9)
        facts = item_facts(_item("roll", Level.DO, by=by), None)

        assert facts[0] == f"By {format_date(by)}."
        assert "Decide now." not in facts

    def test_a_lower_level_with_no_date_says_nothing_of_when(self) -> None:
        facts = item_facts(_item("look", Level.LOOK), None)

        assert not {"Decide now.", "Do now."} & set(facts)

    def test_the_feed_item_says_do_now(self) -> None:
        queue = _q(ledger_=ledger(alarm=feed_down(5)))

        item = _by_key(queue)[FEED_DOWN_KEY]
        assert item.level is Level.DO
        assert item.by is None
        assert item_facts(item, None)[0] == "Do now."

    def test_an_unrecorded_review_says_decide_or_do_now(self) -> None:
        status = ReviewStatus(
            last=None,
            due=None,
            overdue_after=None,
            level=Level.DO,
        )

        (item,) = review_items(status, None)

        assert item.by is None
        assert item_facts(item, None)[0] == "Do now."


class TestAQueueThatCouldNotBeBuilt:
    def test_it_says_so_and_never_reads_as_quiet(self) -> None:
        outcome = QueueUnavailable(reason="RuntimeError")

        assert outcome.headline() == "ACTION QUEUE NOT BUILT: RuntimeError"
        assert "NOTHING NEEDS YOU" not in outcome.headline()
        assert outcome.items == ()

    def test_the_feed_alarm_still_stands(self) -> None:
        outcome = QueueUnavailable(
            reason="RuntimeError", feed_alarm=feed_down(5)
        )

        assert outcome.headline().startswith(
            "PRICING FEED DOWN (5 sessions old) — "
        )


class TestAnUnpricedBook:
    def test_it_is_the_feed_item_and_what_the_ledger_knows(self) -> None:
        built = build_action_queue(
            QueueInputs(
                ledger=ledger(
                    priced=False,
                    alarm=feed_down(5).__class__(
                        priced=False,
                        sessions=None,
                        session=None,
                    ),
                ),
            ),
            policy=_POLICY,
            as_of=AS_OF,
        )

        assert _keys(built) == [FEED_DOWN_KEY]
        assert built.headline().startswith("PRICING FEED DOWN")


class TestThePositionHistory:
    """History health in the queue (9d.3, #445): one source, Do this."""

    @staticmethod
    def _health(*findings: HistoryFinding) -> HistoryHealth:
        return HistoryHealth(findings)

    @pytest.mark.parametrize(
        ("condition", "what"),
        [
            (HistoryCondition.UNREADABLE, "Repair the position history"),
            (HistoryCondition.LOST, "Restore the position history"),
            (
                HistoryCondition.NO_MARK,
                "Restore the position history's marks",
            ),
            (
                HistoryCondition.DUPLICATE,
                "Remove a record held twice in the position history",
            ),
            (
                HistoryCondition.UNEXPLAINED,
                "Record the trade the position history is missing",
            ),
            (HistoryCondition.MARK_LATE, "Take the weekly mark"),
        ],
    )
    def test_each_degrading_condition_is_one_do_item(
        self,
        condition: HistoryCondition,
        what: str,
    ) -> None:
        health = self._health(
            HistoryFinding(condition, "first", "marks.jsonl"),
            HistoryFinding(condition, "second", "marks.jsonl"),
        )

        (item,) = _q(history_health=health).items

        assert item.level is Level.DO
        assert item.what == what
        assert item.why == "first; second"
        assert item.source is ItemSource.HISTORY
        assert item.where == Where.BOOK_CHANGES

    @pytest.mark.parametrize(
        "condition",
        [
            HistoryCondition.GAP,
            HistoryCondition.NOT_STARTED,
            HistoryCondition.PERIOD_NOT_RECONCILED,
        ],
    )
    def test_a_past_gap_or_an_unstarted_history_asks_nothing(
        self,
        condition: HistoryCondition,
    ) -> None:
        health = self._health(HistoryFinding(condition, "said"))

        assert _q(history_health=health).items == ()

    def test_no_history_kept_is_no_item(self) -> None:
        assert _q(history_health=None).items == ()

    def test_it_ranks_after_the_feed_and_before_a_breach(self) -> None:
        health = self._health(
            HistoryFinding(HistoryCondition.MARK_LATE, "late"),
        )

        queue = _q(
            ledger_=ledger(alarm=feed_down()),
            rows=[row(CARRY, passes=False, direction=REDUCE)],
            history_health=health,
        )

        assert [item.source for item in queue.asking()][:3] == [
            ItemSource.FEED,
            ItemSource.HISTORY,
            ItemSource.BREACH,
        ]


class TestARollRunFollowsTheLots:
    """#571, from the roll records: what a week writes and what reads it."""

    def _spread(self) -> list[RollStatusRecord]:
        legs = [
            _roll_record(RollVerdict.ROLL, strike=strike)
            for strike in (4000.0, 3500.0)
        ]
        for record in legs:
            record.position.structure_id = "tail"
        return legs

    def test_a_week_records_the_item_and_its_lots(self) -> None:
        legs = self._spread()

        keys = snapshot_roll_keys(legs, _ips().triggers, AS_OF)

        assert keys == (
            roll_key("tail", ""),
            *(roll_key(None, r.position.position_id) for r in legs),
        )

    def test_a_lot_entered_after_a_week_does_not_take_its_tag(self) -> None:
        """A recorded roll keeps the tag; the new lots start afresh."""
        legs = self._spread()
        for record in legs:
            record.position.entry_date = datetime.combine(
                AS_OF - timedelta(days=3),
                datetime.min.time(),
                tzinfo=UTC,
            )

        members = roll_members_by_item(legs, AS_OF, regrouped={})

        (item,) = members.values()
        assert item.held_since == AS_OF - timedelta(days=3)
        assert not item.held_before(AS_OF - timedelta(days=7))
        assert item.held_before(AS_OF)
