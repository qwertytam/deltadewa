"""``cost_lines``: the one wording of the cost since inception (9d.4).

Invented histories. Every surface reads these lines, so a sentence changes
here or it does not change.
"""

from __future__ import annotations

import dataclasses
from datetime import date, timedelta

from deltadewa.analysis.realized_carry import (
    Break,
    BreakKind,
    cost_since_inception,
)
from deltadewa.portfolio.history import (
    CloseReason,
    FillKind,
    PositionHistory,
)
from deltadewa.reporting.program_cost import (
    NOT_YET,
    cost_lines,
    grouped_reasons,
    money,
)
from tests.history_builders import fill, leg, mark

D0 = date(2026, 11, 7)
D1 = date(2026, 11, 14)
D2 = date(2026, 11, 21)


def _lines(history: PositionHistory, budget_pct: float | None = 1.0):
    return cost_lines(
        cost_since_inception(history),
        budget_pct=budget_pct,
        limit_sessions=3,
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
        assert lines.note == "a lot was unpriced at the 2026-11-07 mark"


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
        assert "unpriced at the 2026-11-14 mark inside the span" in lines.note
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
            f"the {D0} mark was priced 5 sessions old, past the 3-session "
            "limit" in lines.note
        )
        assert lines.ages == (
            f"On {D0} the book was marked on prices 5 sessions old.",
        )
        assert set(lines.ages) <= set(lines.detail)

    def test_both_ends_past_the_limit_are_both_said(self) -> None:
        lines = _lines(self._history(4, 6))

        assert f"the {D0} mark was priced 4 sessions old and " in lines.note
        assert f"the {D1} mark was priced 6 sessions old, past" in lines.note

    def test_inside_the_limit_it_is_listed_under_the_figure_only(
        self,
    ) -> None:
        lines = _lines(self._history(1, 2))

        assert "sessions old" not in lines.note
        assert lines.ages == (
            f"The {D0} mark was priced on a close 1 session old.",
            f"The {D1} mark was priced on a close 2 sessions old.",
        )

    def test_a_current_close_says_nothing(self) -> None:
        assert _lines(self._history(0, 0)).ages == ()

    def test_an_unrecorded_age_is_said_and_not_read_as_current(self) -> None:
        lines = _lines(self._history(None, 6))

        assert lines.ages == (
            f"The {D0} mark does not record how old its prices were.",
            f"On {D1} the book was marked on prices 6 sessions old.",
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
            "since 2026-11-07, to the 2026-11-14 mark, before monetization"
        )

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
            "not reconciled: 1 reason, see the digest" in _lines(history).note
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

        assert "includes 2 re-pricings, the first: " in lines.note
        assert (
            "its fill price to the feed, at the 2026-11-14 mark" in lines.note
        )
        assert len(lines.repricings) == 2
        assert "your override" in lines.repricings[1]

    def test_a_negative_figure_keeps_its_sign_ahead_of_the_symbol(self) -> None:
        assert money(-1234.4) == "-$1,234"
        assert money(1234.6) == "$1,235"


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
        assert "not graded yet" in lines.budget
        assert "364 days" in lines.budget

    def test_the_year_itself_is_graded(self) -> None:
        within = _lines(self._span(365), budget_pct=1.0).budget
        over = _lines(self._span(365), budget_pct=0.0001).budget

        assert within is not None
        assert over is not None
        assert "0.04% a year of the portfolio's value on 2026-11-07" in within
        assert within.endswith(
            "within it. The theta carry row stays the budget's one grade.",
        )
        assert ": over it." in over

    def test_no_policy_no_sentence(self) -> None:
        assert _lines(self._span(365), budget_pct=None).budget is None

    def test_it_sits_in_the_detail_a_page_prints(self) -> None:
        lines = _lines(self._span(365))

        assert lines.detail == (lines.budget,)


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
        assert "1.002% a year" in lines.budget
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
            "within it. It includes 1 re-pricing(s), which are not carry."
            in (lines.budget)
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

        lead = next(
            d for d in lines.detail if "re-pricing(s) in this span" in d
        )
        assert "Part of the figure is that, not carry" in lead
        assert "not a break in the reconciliation" in lead
