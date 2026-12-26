"""``cost_lines``: the one wording of the cost since inception (9d.4).

Invented histories. Every surface reads these lines, so a sentence changes
here or it does not change.
"""

from __future__ import annotations

import dataclasses
from datetime import date, timedelta

import pytest

from deltadewa.analysis.realized_carry import (
    Break,
    BreakKind,
    cost_since_inception,
)
from deltadewa.formatters.values import format_date
from deltadewa.portfolio.history import (
    CloseReason,
    FillKind,
    PositionHistory,
)
from deltadewa.reporting.program_cost import (
    NOT_YET,
    cost_lines,
    grouped_reasons,
)
from tests.history_builders import fill, leg, mark

D0 = date(2026, 11, 7)
D1 = date(2026, 11, 14)
D2 = date(2026, 11, 21)
SAID0, SAID1 = format_date(D0), format_date(D1)


def _lines(
    history: PositionHistory,
    budget_pct: float | None = 1.0,
    changes_after_mark: int = 0,
):
    return cost_lines(
        cost_since_inception(history),
        budget_pct=budget_pct,
        limit_sessions=3,
        changes_after_mark=changes_after_mark,
    )


class TestWhenThereIsNoFigure:
    def test_no_history_says_it_has_not_started(self) -> None:
        lines = _lines(PositionHistory())

        assert lines.figure == NOT_YET
        assert "has not started" in lines.note
        assert not lines.measured
        assert lines.budget is None

    def test_one_mark_is_not_a_zero(self) -> None:
        lines = _lines(PositionHistory(marks=(mark(D0, is_opening=True),)))

        assert lines.figure == NOT_YET
        assert "one mark so far" in lines.note

    def test_a_mark_that_left_a_lot_out_is_not_measured(self) -> None:
        unpriced = dataclasses.replace(
            leg("b", 5, 4.0),
            volatility=None,
            price_per_share=None,
            value=None,
        )
        lines = _lines(
            PositionHistory(
                marks=(
                    mark(D0, (unpriced,), is_opening=True),
                    mark(D1, (leg("b", 5, 3.0),)),
                ),
            ),
        )

        assert lines.figure == "not measured"
        assert lines.net_figure is None
        assert lines.note == "a lot was unpriced at the 7 Nov 2026 mark"


class TestAnUnpricedMarkInsideTheSpan:
    """#605: the figure is shown, and the gap is said beside it."""

    def test_the_figure_is_shown_and_the_gap_is_said(self) -> None:
        unpriced = dataclasses.replace(
            leg("a", 10, 9.0),
            volatility=None,
            price_per_share=None,
            value=None,
        )
        lines = _lines(
            PositionHistory(
                marks=(
                    mark(D0, (leg("a", 10, 10.0),), is_opening=True),
                    mark(D1, (unpriced,)),
                    mark(date(2026, 11, 21), (leg("a", 10, 8.0),)),
                ),
            ),
        )

        assert lines.figure == "$2,000"
        assert lines.measured
        assert lines.inside is not None
        assert "unpriced at the 14 Nov 2026 mark inside the span" in lines.note
        assert "not reconciled" not in lines.note


class TestHowOldTheMarksPricesWere:
    """#572: both ends, in sessions; past the limit, beside the figure."""

    @staticmethod
    def _history(start: int | None, end: int | None) -> PositionHistory:
        return PositionHistory(
            marks=(
                mark(
                    D0,
                    (leg("a", 10, 10.0),),
                    is_opening=True,
                    sessions_behind=start,
                ),
                mark(D1, (leg("a", 10, 8.0),), sessions_behind=end),
            ),
        )

    def test_a_start_mark_past_the_limit_is_said_beside_the_figure(
        self,
    ) -> None:
        lines = _lines(self._history(5, 0))

        assert (
            f"The {SAID0} mark was priced 5 sessions old, past the limit "
            "of 3 sessions" in lines.note
        )
        assert lines.ages == (
            f"On {SAID0} the book was marked on prices 5 sessions old.",
        )
        assert set(lines.ages) <= set(lines.detail)

    def test_both_ends_past_the_limit_are_both_said(self) -> None:
        lines = _lines(self._history(4, 6))

        assert f"The {SAID0} mark was priced 4 sessions old and " in lines.note
        assert f"the {SAID1} mark was priced 6 sessions old, past" in lines.note

    def test_inside_the_limit_it_is_listed_under_the_figure_only(
        self,
    ) -> None:
        lines = _lines(self._history(1, 2))

        assert "sessions old" not in lines.note
        assert lines.ages == (
            f"The {SAID0} mark was priced on a close 1 session old.",
            f"The {SAID1} mark was priced on a close 2 sessions old.",
        )

    def test_a_current_close_says_nothing(self) -> None:
        assert _lines(self._history(0, 0)).ages == ()

    def test_an_unrecorded_age_is_said_and_not_read_as_current(self) -> None:
        lines = _lines(self._history(None, 6))

        assert lines.ages == (
            f"The {SAID0} mark does not record how old its prices were.",
            f"On {SAID1} the book was marked on prices 6 sessions old.",
        )


class TestTheNote:
    def test_it_says_since_when_and_before_monetization(self) -> None:
        lines = _lines(
            PositionHistory(
                marks=(
                    mark(D0, (leg("a", 10, 10.0),), is_opening=True),
                    mark(D1, (leg("a", 10, 8.0),)),
                ),
            ),
        )

        assert lines.figure == "$2,000"
        assert lines.note == (
            "Since 7 Nov 2026, to the 14 Nov 2026 weekly mark: the hedge's "
            "value lost between weekly marks, with any trades recorded, "
            "before monetization (protection sold for cash)."
        )

    @pytest.mark.parametrize(
        ("count", "said"),
        [
            (1, "1 change to the book recorded after it is not in this figure"),
            (3, "3 changes to the book recorded after it are not in"),
        ],
    )
    def test_changes_after_the_last_mark_are_said(
        self,
        count: int,
        said: str,
    ) -> None:
        history = PositionHistory(
            marks=(
                mark(D0, (leg("a", 10, 10.0),), is_opening=True),
                mark(D1, (leg("a", 10, 8.0),)),
            ),
        )

        assert said in _lines(history, changes_after_mark=count).note
        assert "not in this figure" not in _lines(history).note

    def test_monetization_is_said_net_beside_it(self) -> None:
        history = PositionHistory(
            recorded_fills=(
                fill(
                    FillKind.CLOSE,
                    "a",
                    -10,
                    9.0,
                    day=D1,
                    reason=CloseReason.MONETIZATION,
                ),
            ),
            marks=(
                mark(D0, (leg("a", 10, 10.0),), is_opening=True),
                mark(D1),
            ),
        )

        lines = _lines(history)

        assert lines.figure == "$10,000"
        assert lines.net_figure == "$1,000"
        assert "$1,000 after it" in lines.note

    def test_a_break_is_counted_and_pointed_at_the_digest(self) -> None:
        history = PositionHistory(
            recorded_fills=(
                fill(FillKind.OPEN, "b", 1, 1.0, day=D1, fees=None),
            ),
            marks=(
                mark(D0, (leg("a", 10, 10.0),), is_opening=True),
                mark(D1, (leg("a", 10, 9.5), leg("b", 1, 1.0))),
            ),
        )

        assert (
            "Not reconciled: 1 reason, see the digest" in _lines(history).note
        )

    def test_each_repricing_is_named_with_lot_from_to_and_mark(self) -> None:
        history = PositionHistory(
            marks=(
                mark(D0, (leg("a", 10, 10.0, origin="FILL"),), is_opening=True),
                mark(D1, (leg("a", 10, 9.0, origin="FETCHED"),)),
                mark(D2, (leg("a", 10, 8.0, origin="OVERRIDE"),)),
            ),
        )

        lines = _lines(history)

        assert "Includes 2 re-pricings, the first: " in lines.note
        assert (
            "its fill price to the feed, at the 14 Nov 2026 mark" in lines.note
        )
        assert len(lines.repricings) == 2
        assert "your override" in lines.repricings[1]


class TestTheGauge:
    @staticmethod
    def _span(days: int) -> PositionHistory:
        return PositionHistory(
            marks=(
                mark(
                    D0,
                    (leg("a", 10, 10.0),),
                    is_opening=True,
                    sessions_behind=0,
                ),
                mark(
                    D0 + timedelta(days=days),
                    (leg("a", 10, 8.0),),
                    sessions_behind=0,
                ),
            ),
        )

    def test_it_is_ungraded_until_the_span_covers_a_year(self) -> None:
        lines = _lines(self._span(364))

        assert lines.budget is not None
        assert "Not checked yet" in lines.budget
        assert "364 days" in lines.budget

    def test_the_year_itself_is_graded(self) -> None:
        within = _lines(self._span(365), budget_pct=1.0).budget
        over = _lines(self._span(365), budget_pct=0.0001).budget

        assert within is not None
        assert over is not None
        assert "0.04% of notional a year, over 365 days" in within
        assert within.endswith(
            "within it. The theta carry row stays the budget's one grade.",
        )
        assert ": over it." in over

    def test_no_policy_no_sentence(self) -> None:
        assert _lines(self._span(365), budget_pct=None).budget is None

    def test_it_sits_in_the_detail_a_page_prints(self) -> None:
        lines = _lines(self._span(365))

        assert lines.detail == (lines.budget,)


class TestTheGaugeAndTheRowShareOneBasis:
    """A share of notional a year, said one way beside the budget (#607)."""

    @staticmethod
    def _spot_moves() -> PositionHistory:
        return PositionHistory(
            marks=(
                mark(
                    D0,
                    (leg("a", 10, 10.0),),
                    is_opening=True,
                    spot=5000.0,
                ),
                mark(
                    D0 + timedelta(days=182),
                    (leg("a", 10, 9.0),),
                    spot=6000.0,
                ),
                mark(
                    D0 + timedelta(days=365),
                    (leg("a", 10, 8.0),),
                    spot=6000.0,
                ),
            ),
        )

    def test_each_period_is_carried_on_its_own_notional(self) -> None:
        """A rise in spot between marks is in the rate, not averaged away."""
        cost = cost_since_inception(self._spot_moves())

        assert cost.carry is not None
        # 1000 shares: 5,000,000 for 182 days, then 6,000,000 for 183.
        expected = 5_000_000 * 182 / 365 + 6_000_000 * 183 / 365
        assert cost.carry.notional_years == pytest.approx(expected)
        assert cost.carry.gross_annual_pct == pytest.approx(
            cost.carry.gross / expected * 100,
        )

    def test_every_percentage_names_its_basis(self) -> None:
        lines = _lines(self._spot_moves())

        assert lines.annualised is not None
        assert lines.annualised.endswith("of notional a year")
        assert lines.budget is not None
        assert "% of notional a year, over 365 days" in lines.budget
        assert "starting value" not in lines.annualised + lines.budget

    def test_no_underlying_is_not_measured(self) -> None:
        history = PositionHistory(
            marks=(
                mark(
                    D0,
                    (leg("a", 10, 10.0),),
                    is_opening=True,
                    underlying_quantity=0.0,
                ),
                mark(
                    D0 + timedelta(days=365),
                    (leg("a", 10, 8.0),),
                    underlying_quantity=0.0,
                ),
            ),
        )

        lines = _lines(history)

        assert lines.annualised is None
        assert lines.budget is not None
        assert "not measured: the book held no underlying on" in lines.budget
        assert "within" not in lines.budget

    def test_a_short_holding_is_measured_by_its_size(self) -> None:
        history = PositionHistory(
            marks=(
                mark(
                    D0,
                    (leg("a", 10, 10.0),),
                    is_opening=True,
                    underlying_quantity=-1000.0,
                ),
                mark(
                    D0 + timedelta(days=365),
                    (leg("a", 10, 8.0),),
                    underlying_quantity=-1000.0,
                ),
            ),
        )

        cost = cost_since_inception(history)

        assert cost.carry is not None
        assert cost.carry.notional_years == pytest.approx(5_000_000.0)
        assert cost.carry.gross_annual_pct is not None


class TestGroupedReasons:
    def test_kinds_come_in_the_enums_order_and_each_keeps_its_sentences(
        self,
    ) -> None:
        breaks = (
            Break(BreakKind.UNPRICED, "c"),
            Break(BreakKind.UNCAPTURED, "a1"),
            Break(BreakKind.UNCAPTURED, "a2"),
        )

        assert grouped_reasons(breaks) == (
            (BreakKind.UNCAPTURED.value, ("a1", "a2")),
            (BreakKind.UNPRICED.value, ("c",)),
        )

    def test_a_kind_with_none_is_left_out(self) -> None:
        assert grouped_reasons(()) == ()


class TestTheGaugeIsHonestAboutWhatItGrades:
    @staticmethod
    def _year(*, start_price: float, **marks: object) -> PositionHistory:
        return PositionHistory(
            marks=(
                mark(
                    D0,
                    (leg("a", 10, start_price),),
                    is_opening=True,
                ),
                mark(
                    D0 + timedelta(days=365),
                    (leg("a", 10, 10.0),),
                    **marks,  # type: ignore[arg-type]
                ),
            ),
        )

    def test_a_hair_over_the_budget_is_not_printed_equal_to_it(self) -> None:
        """50,100 on 5,000,000 is 1.002%: it must not read 1.00% and 'over'."""
        lines = _lines(self._year(start_price=60.1), budget_pct=1.0)

        assert lines.budget is not None
        assert "1.002% of notional a year" in lines.budget
        assert ": over it." in lines.budget

    def test_a_changed_holding_is_not_graded(self) -> None:
        lines = _lines(
            self._year(start_price=12.0, underlying_quantity=2000.0),
        )

        assert lines.budget is not None
        assert "the underlying holding changed" in lines.budget
        assert "within" not in lines.budget

    def test_a_repriced_year_says_so_beside_the_verdict(self) -> None:
        history = PositionHistory(
            marks=(
                mark(
                    D0,
                    (leg("a", 10, 12.0, origin="FILL"),),
                    is_opening=True,
                ),
                mark(
                    D0 + timedelta(days=365),
                    (leg("a", 10, 10.0, origin="FETCHED"),),
                ),
            ),
        )

        lines = _lines(history)

        assert lines.budget is not None
        assert (
            "within it. It includes 1 re-pricing, and a re-pricing is "
            "not carry." in (lines.budget)
        )


class TestTheRepricingCaveat:
    def test_the_list_says_part_of_the_figure_is_not_carry(self) -> None:
        history = PositionHistory(
            marks=(
                mark(D0, (leg("a", 10, 10.0, origin="FILL"),), is_opening=True),
                mark(D1, (leg("a", 10, 9.0, origin="FETCHED"),)),
            ),
        )

        lines = _lines(history)

        lead = next(d for d in lines.detail if "re-pricing in this span" in d)
        assert "Part of the figure is that, not carry" in lead
        assert "not a break in the reconciliation" in lead


class TestARollAfterTheLastMark:
    """#668: its cash is totalled beside a figure that does not hold it."""

    @staticmethod
    def _history(*, roll_day: date) -> PositionHistory:
        return PositionHistory(
            recorded_fills=(
                fill(
                    FillKind.CLOSE,
                    "a",
                    -10,
                    40.0,
                    day=roll_day,
                    reason=CloseReason.ROUTINE,
                    roll_id="r1",
                ),
                fill(FillKind.OPEN, "b", 10, 45.0, day=roll_day, roll_id="r1"),
            ),
            marks=(
                mark(D0, (leg("a", 10, 10.0),), is_opening=True),
                mark(D1, (leg("a", 10, 9.5),)),
            ),
        )

    def test_the_roll_is_said_beside_the_figure(self) -> None:
        history = self._history(roll_day=D2)
        lines = cost_lines(
            cost_since_inception(history),
            budget_pct=1.0,
            limit_sessions=3,
            changes_after_mark=2,
            history=history,
        )

        (said,) = lines.rolls
        assert said.startswith(f"The roll on {format_date(D2)} cost ")
        assert said in lines.detail

    def test_a_roll_the_span_holds_is_not_said_again(self) -> None:
        history = self._history(roll_day=D1 - timedelta(days=3))
        lines = cost_lines(
            cost_since_inception(history),
            budget_pct=1.0,
            limit_sessions=3,
            changes_after_mark=0,
            history=history,
        )

        assert lines.rolls == ()
