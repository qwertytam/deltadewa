"""What the ladder and the review put in the queue (9c.6).

Invented rows and decisions; the queue is always the real builder.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

from deltadewa.analysis.breach_escalation import BreachStanding, BreachState
from deltadewa.analysis.compliance import HedgeDirection, IpsComplianceRow
from deltadewa.analysis.provenance import DividendReview, OverrideNote
from deltadewa.analysis.queue_items import (
    ActionItem,
    ActionQueue,
    ItemSource,
    Level,
    Where,
)
from deltadewa.analysis.runs import breach_key
from deltadewa.analysis.vocabulary import say
from deltadewa.app.review_entry import BreachRow
from deltadewa.portfolio.decisions import (
    BreachChoice,
    BreachDecision,
    BreachDirection,
    ReviewLog,
    ReviewRecord,
)
from deltadewa.reporting.compliance_sections import compliance_sentence
from deltadewa.reporting.queue_render import (
    QUIET_SENTENCE,
    queue_html,
    queue_markdown,
)
from tests.queue_helpers import (
    AS_OF,
    CARRY,
    CONVEXITY,
    VEGA,
    compliance,
    ledger,
    queue_of,
    row,
)

from ..test_analysis.test_roll_by import _ips

_POLICY = _ips()
_ADD = HedgeDirection.ADD


def _breach(metric: str = VEGA) -> IpsComplianceRow:
    return IpsComplianceRow(
        metric=metric,
        target="an invented band",
        actual="an invented reading",
        passes=False,
        direction=_ADD,
        reading=8.0,
        floor=10.0,
        ceiling=20.0,
        band_key="vega.sufficiency_min_pct",
    )


def _decision(
    choice: BreachChoice,
    metric: str = VEGA,
    act_by: date | None = None,
) -> BreachDecision:
    return BreachDecision(
        decision_id=f"{metric}-{choice}",
        metric=metric,
        direction=BreachDirection.BELOW,
        choice=choice,
        decided_at=datetime(2026, 7, 1, 12, tzinfo=UTC),
        written_by="test",
        reason="an invented reason",
        revisit_if="something invented",
        review_by=date(2026, 10, 14),
        act_by=(
            date(2026, 9, 1)
            if choice is BreachChoice.ACT and act_by is None
            else act_by
        ),
        band_at_decision=(10.0, 20.0),
        reading_at_decision=8.0,
    )


def _reviewed(*decisions: BreachDecision) -> ReviewLog:
    """A log whose review was a month ago, so none is due."""
    return ReviewLog(
        reviews=(
            ReviewRecord(
                review_id="r",
                reviewed_at=datetime(2026, 7, 6, 12, tzinfo=UTC),
                written_by="test",
                dividend_before=0.013,
                dividend_after=0.013,
            ),
        ),
        decisions=decisions,
    )


def _queue(*rows: IpsComplianceRow, **inputs: object) -> ActionQueue:
    inputs.setdefault("review_log", _reviewed())
    return queue_of(_POLICY, rows=list(rows), **inputs)  # type: ignore[arg-type]


def _item(queue: ActionQueue, key: str) -> ActionItem:
    return {item.key: item for item in queue.items}[key]


class TestDecisionNeeded:
    def test_a_young_breach_says_what_to_do_to_the_hedge(self) -> None:
        item = _item(_queue(_breach()), breach_key(VEGA))

        assert item.what.startswith("Add to the hedge")
        assert not item.needs_decision
        assert item.where == Where.COMPLIANCE

    def test_a_standing_one_spells_out_the_three_choices(self) -> None:
        history = tuple(
            _Week(AS_OF - timedelta(days=7 * n), ((VEGA, False),))
            for n in (1, 2)
        )

        item = _item(
            _queue(_breach(), history=history),
            breach_key(VEGA),
        )

        assert item.what == (
            "Decision needed: the hedge has less vega than policy requires"
        )
        assert item.weeks == 3
        assert [choice.label for choice in item.choices] == [
            "Act",
            "Amend a band",
            "Accept until the next quarterly review",
        ]
        assert "vega.sufficiency_min_pct" in item.choices[1].detail
        assert item.default
        assert item.where == Where.REVIEW


class _Week:
    def __init__(
        self,
        as_of: date,
        rows: tuple[tuple[str, bool | None], ...],
    ) -> None:
        self.as_of = as_of
        self.ips_compliance_rows = rows
        self.breach_readings: tuple[tuple[str, str, float], ...] = ()
        self.roll_now_keys: tuple[str, ...] | None = ()
        self.worst_roll_verdict = "HOLD"
        self.unpriced_lots = 0


class TestAnAcceptedBreach:
    def _accepted(self) -> ActionQueue:
        return _queue(
            _breach(),
            review_log=_reviewed(_decision(BreachChoice.ACCEPT)),
        )

    def test_it_is_one_quiet_line(self) -> None:
        queue = self._accepted()

        item = _item(queue, breach_key(VEGA))
        assert item.level is Level.NOTHING
        assert item.what == (
            "Vega sufficiency outside its band, accepted 1 Jul 2026; review "
            "quarterly"
        )
        assert queue.asking() == ()

    def test_it_is_not_in_the_subject_and_not_counted(self) -> None:
        assert self._accepted().headline() == "NOTHING NEEDS YOU"

    def test_the_digest_never_says_every_band_is_met(self) -> None:
        queue = self._accepted()

        for text in ("\n".join(queue_markdown(queue)), queue_html(queue)):
            assert "every IPS band the program checks is met" not in text
            assert QUIET_SENTENCE in text
            assert "accepted 1 Jul 2026" in text

    def test_the_row_still_reads_fail(self) -> None:
        queue = self._accepted()

        sentence, kind = compliance_sentence(
            compliance(_breach()),
            stale_mark=None,
            accepted=queue.accepted_on(),
        )

        assert kind == "fail"
        assert "FAIL" in sentence
        assert "PASS" not in sentence
        assert "(accepted 1 Jul 2026)" in sentence

    def test_a_fail_names_the_rows_that_pass(self) -> None:
        sentence, _kind = compliance_sentence(
            compliance(
                _breach(),
                row(CARRY, True),
                row(CONVEXITY, True),
            ),
            stale_mark=None,
        )

        passing = f"{CARRY[:1].lower()}{CARRY[1:]} and {CONVEXITY[:1].lower()}"
        assert f"; {passing}" in sentence
        assert sentence.endswith(" within policy.")

    def test_a_fail_with_no_passing_row_names_none(self) -> None:
        sentence, _kind = compliance_sentence(
            compliance(_breach()),
            stale_mark=None,
        )

        assert "within policy" not in sentence

    def test_an_unreadable_record_accepts_nothing(self) -> None:
        queue = _queue(
            _breach(),
            review_log=None,
            review_log_error="an invented fault.",
        )

        assert _item(queue, breach_key(VEGA)).level is Level.DO
        assert queue.accepted_on() == {}
        assert _item(queue, "review:record").level is Level.LOOK

    def test_the_other_rows_still_vote_and_name_it(self) -> None:
        queue = _queue(
            _breach(),
            _breach(CARRY),
            review_log=_reviewed(_decision(BreachChoice.ACCEPT)),
        )

        item = _item(queue, breach_key(CARRY))
        assert item.level is Level.DO
        assert f"{VEGA} is also outside its band" in item.why


class TestActingAndAmending:
    def test_act_is_do_this_ranked_after_every_undecided_one(self) -> None:
        queue = _queue(
            _breach(),
            review_log=ReviewLog(
                decisions=(_decision(BreachChoice.ACT),),
            ),
        )

        # No review is recorded, so that item is Do this too, and ranks first.
        assert [i.source for i in queue.top(Level.DO)] == [
            ItemSource.REVIEW,
            ItemSource.BREACH,
        ]
        item = _item(queue, breach_key(VEGA))
        assert item.deferred
        assert item.by == date(2026, 9, 1)
        assert not item.what.startswith("Decision needed")

    def test_alone_it_is_still_the_subject(self) -> None:
        queue = _queue(
            _breach(),
            review_log=_reviewed(_decision(BreachChoice.ACT)),
        )

        assert queue.headline() == (
            "DO THIS: Vega sufficiency still outside its band: act, as you "
            "decided by 1 Sep 2026"
        )

    def test_past_the_date_it_asks_again_loudly(self) -> None:
        past = _decision(BreachChoice.ACT, act_by=AS_OF - timedelta(days=1))

        item = _item(
            _queue(_breach(), review_log=_reviewed(past)),
            breach_key(VEGA),
        )

        assert item.what.startswith("Decision needed")
        assert f"{VEGA}: {say(BreachState.ACT_OVERDUE)}." in item.why
        assert "to act by" in item.why
        assert not item.deferred

    def test_the_review_line_says_the_registry_word_for_it(self) -> None:
        past = _decision(BreachChoice.ACT, act_by=AS_OF - timedelta(days=1))
        standing = BreachStanding(VEGA, BreachState.ACT_OVERDUE, past)

        said = BreachRow(VEGA, "a reading", standing, _breach()).lapsed

        assert said is not None
        assert say(BreachState.ACT_OVERDUE).capitalize() in said
        assert "has passed" in said

    def test_acting_and_amending_read_as_two_different_words(self) -> None:
        acting = _item(
            _queue(
                _breach(),
                review_log=_reviewed(_decision(BreachChoice.ACT)),
            ),
            breach_key(VEGA),
        )
        amending = _item(
            _queue(
                _breach(),
                review_log=_reviewed(_decision(BreachChoice.AMEND)),
            ),
            breach_key(VEGA),
        )

        assert say(BreachState.ACTING) in acting.what
        assert say(BreachState.AMENDING) in amending.what
        assert say(BreachState.ACTING) != say(BreachState.AMENDING)

    def test_amend_names_the_key_to_change(self) -> None:
        item = _item(
            _queue(
                _breach(),
                review_log=_reviewed(_decision(BreachChoice.AMEND)),
            ),
            breach_key(VEGA),
        )

        assert item.level is Level.DO
        assert "vega.sufficiency_min_pct" in item.how


class TestTheReviewAndTheAges:
    def test_never_reviewed_is_do_this(self) -> None:
        item = _item(_queue(review_log=ReviewLog()), "review:quarterly")

        assert item.level is Level.DO
        assert item.where == Where.REVIEW

    def test_a_current_review_adds_nothing(self) -> None:
        assert _queue().items == ()

    def test_no_history_adds_no_review_item(self) -> None:
        assert _queue(review_log=None).items == ()

    def test_an_override_past_its_age_is_do_this(self) -> None:
        note = OverrideNote(
            key="book.spot",
            label="Spot",
            value=5000.0,
            fetched=5100.0,
            set_at=datetime(2026, 7, 20, 15, tzinfo=UTC),
            age_days=16,
            unreviewed_days=8,
            max_age_days=7,
            reason="the close is wrong",
        )

        item = _item(
            _queue(ledger_=ledger(overrides=(note,))),
            "override:book.spot",
        )
        kept = _item(
            _queue(
                ledger_=ledger(overrides=(replace(note, unreviewed_days=7),)),
            ),
            "override:book.spot",
        )

        assert (item.level, kept.level) == (Level.DO, Level.LOOK)

    def test_a_dividend_an_interval_old_is_worth_a_look(self) -> None:
        dividend = DividendReview(
            value=0.013,
            confirmed_at=datetime(2026, 5, 1, tzinfo=UTC),
            age_days=96,
            max_age_days=105,
            interval_days=91,
        )

        item = _item(
            _queue(ledger_=ledger(dividend=dividend)),
            "dividend:yield",
        )

        assert item.level is Level.LOOK
        assert item.by == date(2026, 8, 14)

    def test_convexity_and_vega_keys_stay_one_item_per_key(self) -> None:
        queue = _queue(
            _breach(VEGA),
            _breach(CONVEXITY),
            review_log=_reviewed(
                _decision(BreachChoice.ACCEPT, VEGA),
                _decision(BreachChoice.ACT, CONVEXITY),
            ),
        )

        keys = [item.key for item in queue.items]
        assert sorted(keys) == [breach_key(CONVEXITY), breach_key(VEGA)]


class TestQuietLinesSayWhatTheyRestOn:
    def test_old_prices_are_said_on_an_accepted_line(self) -> None:
        queue = _queue(
            _breach(),
            review_log=_reviewed(_decision(BreachChoice.ACCEPT)),
        )
        stale = replace(
            queue,
            stale_mark="on prices 4 sessions old",
            items=tuple(replace(i, stale=True) for i in queue.items),
        )

        assert "(read on prices 4 sessions old)" in "\n".join(
            queue_markdown(stale),
        )
        assert "still outside policy" in "\n".join(queue_markdown(stale))
