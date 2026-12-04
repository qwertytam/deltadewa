"""The breach ladder and the review's due date (9c.6, B6 and B7).

Every figure here is invented: a floor of 10 and a ceiling of 20, readings
around them, and dates counted from one fixed day.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta

import pytest

from deltadewa.analysis.breach_escalation import (
    BreachState,
    Lapse,
    breach_standings,
)
from deltadewa.analysis.compliance import HedgeDirection, IpsComplianceRow
from deltadewa.analysis.quarterly_review import review_by, review_status
from deltadewa.analysis.queue_items import Level
from deltadewa.analysis.runs import Run, breach_key
from deltadewa.portfolio.decisions import (
    BreachChoice,
    BreachDecision,
    BreachDirection,
    ReviewLog,
    ReviewRecord,
)
from tests.ips_sections import BREACH_ESCALATION, REVIEW
from tests.queue_helpers import CARRY, CONVEXITY, VEGA

_TODAY = date(2026, 8, 12)
_DECIDED = datetime(2026, 7, 1, 12, tzinfo=UTC)
_ADD = HedgeDirection.ADD
_REDUCE = HedgeDirection.REDUCE


@dataclass(frozen=True)
class _Snap:
    as_of: date
    breach_readings: tuple[tuple[str, str, float], ...] = ()
    ips_compliance_rows: tuple[tuple[str, bool | None], ...] = ()
    roll_now_keys: tuple[str, ...] | None = ()
    worst_roll_verdict: str = "HOLD"
    unpriced_lots: int = 0


def _row(
    reading: float = 8.0,
    *,
    metric: str = VEGA,
    direction: HedgeDirection = _ADD,
    floor: float = 10.0,
    ceiling: float = 20.0,
) -> IpsComplianceRow:
    return IpsComplianceRow(
        metric=metric,
        target="an invented band",
        actual=f"{reading}",
        passes=False,
        direction=direction,
        reading=reading,
        floor=floor,
        ceiling=ceiling,
        band_key="vega.sufficiency_min_pct",
    )


def _decision(
    choice: BreachChoice = BreachChoice.ACCEPT,
    *,
    metric: str = VEGA,
    reading: float = 8.0,
    direction: BreachDirection = BreachDirection.BELOW,
    review_on: date = date(2026, 10, 14),
    act_by: date | None = None,
) -> BreachDecision:
    return BreachDecision(
        decision_id="an-id",
        metric=metric,
        direction=direction,
        choice=choice,
        decided_at=_DECIDED,
        written_by="test",
        reason="an invented reason",
        revisit_if="the invented band changes",
        review_by=review_on,
        act_by=(
            date(2026, 9, 1)
            if choice is BreachChoice.ACT and act_by is None
            else act_by
        ),
        band_at_decision=(10.0, 20.0),
        reading_at_decision=reading,
    )


def _stand(
    row: IpsComplianceRow,
    *,
    weeks: int = 1,
    decision: BreachDecision | None = None,
    history: tuple[_Snap, ...] = (),
    as_of: date = _TODAY,
) -> tuple[BreachState, Lapse | None]:
    standing = breach_standings(
        [row],
        runs={
            breach_key(row.metric): Run(breach_key(row.metric), weeks, as_of),
        },
        log=ReviewLog(decisions=() if decision is None else (decision,)),
        history=history,
        policy=BREACH_ESCALATION,
        as_of=as_of,
    )[row.metric]
    return standing.state, standing.lapse


class TestTheWeeks:
    @pytest.mark.parametrize(
        ("weeks", "state"),
        [
            (1, BreachState.BREACH),
            (2, BreachState.BREACH),
            (3, BreachState.DECISION_NEEDED),
            (9, BreachState.DECISION_NEEDED),
        ],
    )
    def test_a_decision_is_asked_from_the_policy_week(
        self,
        weeks: int,
        state: BreachState,
    ) -> None:
        assert _stand(_row(), weeks=weeks) == (state, None)

    def test_the_week_is_the_ips_value(self) -> None:
        standings = breach_standings(
            [_row()],
            runs={breach_key(VEGA): Run(breach_key(VEGA), 3, _TODAY)},
            log=ReviewLog(),
            history=(),
            policy=replace(BREACH_ESCALATION, decision_needed_after_weeks=4),
            as_of=_TODAY,
        )

        assert standings[VEGA].state is BreachState.BREACH

    def test_a_passing_or_unmeasured_row_has_no_standing(self) -> None:
        rows = [
            IpsComplianceRow(CARRY, "a band", "a reading", passes=True),
            IpsComplianceRow(VEGA, "a band", "—", passes=None),
        ]

        standings = breach_standings(
            rows,
            runs={},
            log=ReviewLog(),
            history=(),
            policy=BREACH_ESCALATION,
            as_of=_TODAY,
        )

        assert standings == {}

    def test_rows_pulling_opposite_ways_ask_at_once(self) -> None:
        rows = [
            _row(metric=VEGA, direction=_ADD),
            _row(25.0, metric=CONVEXITY, direction=_REDUCE),
        ]

        standings = breach_standings(
            rows,
            runs={},
            log=ReviewLog(),
            history=(),
            policy=BREACH_ESCALATION,
            as_of=_TODAY,
        )

        assert {s.state for s in standings.values()} == {
            BreachState.DECISION_NEEDED,
        }


class TestARecordedDecisionHolds:
    @pytest.mark.parametrize(
        ("choice", "state"),
        [
            (BreachChoice.ACCEPT, BreachState.ACCEPTED),
            (BreachChoice.ACT, BreachState.ACTING),
            (BreachChoice.AMEND, BreachState.AMENDING),
        ],
    )
    def test_each_choice(
        self,
        choice: BreachChoice,
        state: BreachState,
    ) -> None:
        assert _stand(_row(), weeks=8, decision=_decision(choice)) == (
            state,
            None,
        )

    def test_a_relapse_to_the_same_side_does_not_re_arm(self) -> None:
        # A week inside the band records no breach reading at all.
        history = (
            _Snap(date(2026, 7, 6), ((VEGA, "BELOW", 8.0),)),
            _Snap(date(2026, 7, 13)),
            _Snap(date(2026, 7, 20), ((VEGA, "BELOW", 8.1),)),
        )

        assert _stand(_row(), decision=_decision(), history=history) == (
            BreachState.ACCEPTED,
            None,
        )


class TestReArming:
    def test_the_review_date_passed(self) -> None:
        decision = _decision(review_on=date(2026, 8, 4))

        assert _stand(_row(), decision=decision) == (
            BreachState.DECISION_NEEDED,
            Lapse.REVIEW_MISSED,
        )

    def test_the_review_date_itself_still_holds(self) -> None:
        decision = _decision(review_on=_TODAY)

        assert _stand(_row(), decision=decision)[0] is BreachState.ACCEPTED

    @pytest.mark.parametrize("choice", list(BreachChoice))
    def test_the_band_changed(self, choice: BreachChoice) -> None:
        assert _stand(_row(floor=9.0), decision=_decision(choice)) == (
            BreachState.DECISION_NEEDED,
            Lapse.BAND_CHANGED,
        )

    def test_a_snapshot_on_the_other_side(self) -> None:
        history = (_Snap(date(2026, 7, 6), ((VEGA, "ABOVE", 22.0),)),)

        assert _stand(_row(), decision=_decision(), history=history) == (
            BreachState.DECISION_NEEDED,
            Lapse.OTHER_SIDE,
        )

    def test_the_other_side_today_only_is_never_called_accepted(self) -> None:
        row = _row(22.0, direction=_REDUCE)

        assert _stand(row, weeks=9, decision=_decision()) == (
            BreachState.BREACH,
            Lapse.OTHER_SIDE,
        )

    # Floor 10, 25 percent of the edge: a further 2.5 below the 8.0 decided at.
    @pytest.mark.parametrize(
        ("reading", "state"),
        [
            (5.5, BreachState.ACCEPTED),
            (5.4, BreachState.DECISION_NEEDED),
        ],
    )
    def test_materially_worse_below_the_floor(
        self,
        reading: float,
        state: BreachState,
    ) -> None:
        history = (_Snap(date(2026, 7, 6), ((VEGA, "BELOW", reading),)),)

        assert _stand(_row(), decision=_decision(), history=history)[0] is state

    def test_materially_worse_above_the_ceiling(self) -> None:
        # 25 percent of a ceiling of 20 is 5: past 27 from 22.
        decision = _decision(reading=22.0, direction=BreachDirection.ABOVE)
        history = (_Snap(date(2026, 7, 6), ((VEGA, "ABOVE", 27.1),)),)
        row = _row(27.1, direction=_REDUCE)

        assert _stand(row, decision=decision, history=history) == (
            BreachState.DECISION_NEEDED,
            Lapse.WORSE,
        )

    def test_the_live_reading_re_arms_nothing(self) -> None:
        # Far worse today, and no snapshot saying so.
        assert _stand(_row(1.0), decision=_decision())[0] is (
            BreachState.ACCEPTED
        )

    def test_a_snapshot_of_the_decision_day_does_not_count(self) -> None:
        history = (_Snap(_DECIDED.date(), ((VEGA, "BELOW", 1.0),)),)

        assert _stand(_row(), decision=_decision(), history=history)[0] is (
            BreachState.ACCEPTED
        )

    def test_a_snapshot_before_the_decision_does_not_count(self) -> None:
        history = (_Snap(date(2026, 6, 29), ((VEGA, "BELOW", 1.0),)),)

        assert _stand(_row(), decision=_decision(), history=history)[0] is (
            BreachState.ACCEPTED
        )

    def test_an_act_by_date_that_has_passed(self) -> None:
        decision = _decision(BreachChoice.ACT, act_by=date(2026, 8, 4))

        assert _stand(_row(), decision=decision) == (
            BreachState.ACT_OVERDUE,
            None,
        )

    def test_the_newest_decision_is_the_one_that_counts(self) -> None:
        older = _decision(BreachChoice.ACT)
        newer = replace(_decision(), decision_id="newer", supersedes="an-id")

        standing = breach_standings(
            [_row()],
            runs={},
            log=ReviewLog(decisions=(older, newer)),
            history=(),
            policy=BREACH_ESCALATION,
            as_of=_TODAY,
        )[VEGA]

        assert standing.state is BreachState.ACCEPTED


class TestADecisionMustSayWhy:
    @pytest.mark.parametrize("field", ["reason", "revisit_if"])
    def test_blank_is_refused(self, field: str) -> None:
        with pytest.raises(ValueError, match="needs"):
            replace(_decision(), **{field: "  "})  # type: ignore[arg-type]

    def test_only_act_carries_a_date(self) -> None:
        with pytest.raises(ValueError, match="act-by"):
            replace(_decision(), act_by=_TODAY)


def _reviewed_on(day: date) -> ReviewLog:
    return ReviewLog(
        reviews=(
            ReviewRecord(
                review_id="r",
                reviewed_at=datetime(
                    day.year,
                    day.month,
                    day.day,
                    12,
                    tzinfo=UTC,
                ),
                written_by="test",
                dividend_before=0.013,
                dividend_after=0.013,
            ),
        ),
    )


class TestTheReviewFallsDue:
    def test_never_reviewed_is_do_this(self) -> None:
        status = review_status(ReviewLog(), REVIEW, as_of=_TODAY)

        assert (status.level, status.last) == (Level.DO, None)

    # 91 days to due, then 14 of grace.
    @pytest.mark.parametrize(
        ("days", "level"),
        [
            (90, Level.NOTHING),
            (91, Level.LOOK),
            (105, Level.LOOK),
            (106, Level.DO),
        ],
    )
    def test_the_window(self, days: int, level: Level) -> None:
        held = date(2026, 1, 5)

        status = review_status(
            _reviewed_on(held),
            REVIEW,
            as_of=held + timedelta(days=days),
        )

        assert status.level is level

    def test_a_decision_lapses_the_day_the_review_turns_overdue(self) -> None:
        held = date(2026, 1, 5)
        lapses = review_by(held, REVIEW)

        assert (
            review_status(_reviewed_on(held), REVIEW, as_of=lapses).level
            is Level.LOOK
        )
        assert (
            review_status(
                _reviewed_on(held),
                REVIEW,
                as_of=lapses + timedelta(days=1),
            ).level
            is Level.DO
        )
