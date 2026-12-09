"""Cost since inception, from the opening mark to the latest (9d.4, #566).

Invented histories only. The span is the sum of its periods; a change of
pricing source is named wherever in the span it happened; a change of mark
basis starts the span again.
"""

from __future__ import annotations

import dataclasses
from datetime import date, timedelta
from enum import StrEnum

import pytest

from deltadewa.analysis.realized_carry import (
    CostStatus,
    cost_since_inception,
    latest_period,
    realized_carry,
)
from deltadewa.portfolio.history import (
    CloseReason,
    FillKind,
    PositionHistory,
)
from tests.history_builders import fill, leg, mark, texts

D0 = date(2026, 11, 7)
D1 = date(2026, 11, 14)
D2 = date(2026, 11, 21)
D3 = date(2026, 11, 28)


class _OtherBasis(StrEnum):
    """A stand-in: the program has one basis, and the span needs two."""

    MID = "MID"


def _other(day: date, *args: object, **kwargs: object) -> object:
    return dataclasses.replace(
        mark(day, *args, **kwargs),  # type: ignore[arg-type]
        basis=_OtherBasis.MID,  # type: ignore[arg-type]
    )


class TestTheSpanIsTheSumOfItsPeriods:
    def test_it_equals_the_end_to_end_figure_on_one_basis(self) -> None:
        marks = (
            mark(D0, (leg("a", 10, 10.0), leg("b", 5, 4.0)), is_opening=True),
            mark(D1, (leg("a", 10, 9.0), leg("b", 5, 3.5))),
            mark(D2, (leg("a", 10, 8.0), leg("b", 5, 3.0), leg("c", 2, 7.0))),
            mark(D3, (leg("b", 5, 2.5), leg("c", 2, 6.0))),
        )
        history = PositionHistory(
            recorded_fills=(
                fill(FillKind.OPEN, "c", 2, 7.2, day=D2, fees=2.0),
                fill(
                    FillKind.CLOSE,
                    "a",
                    -10,
                    7.5,
                    day=D3,
                    fees=3.0,
                    reason=CloseReason.MONETIZATION,
                ),
            ),
            marks=marks,
        )

        cost = cost_since_inception(history)
        whole = realized_carry(history, start=marks[0], end=marks[-1])

        assert cost.status is CostStatus.MEASURED
        assert cost.carry is not None
        for name in (
            "v0",
            "v1",
            "paid",
            "received_routine",
            "received_monetization",
            "gross",
            "net",
            "gross_annual_pct",
        ):
            assert getattr(cost.carry, name) == pytest.approx(
                getattr(whole, name),
            ), name
        assert (cost.carry.start, cost.carry.end) == (D0, D3)
        assert cost.carry.days == 21
        assert cost.carry.reconcilable == whole.reconcilable
        assert cost.basis_since is None

    def test_two_marks_are_the_one_period(self) -> None:
        history = PositionHistory(
            marks=(
                mark(D0, (leg("a", 10, 10.0),), is_opening=True),
                mark(D1, (leg("a", 10, 9.0),)),
            ),
        )

        cost = cost_since_inception(history)

        assert cost.carry == realized_carry(
            history,
            start=history.marks[0],
            end=history.marks[1],
        )


class TestWhereTheHistoryHasGotTo:
    def test_no_marks_is_not_started(self) -> None:
        cost = cost_since_inception(PositionHistory())

        assert cost.status is CostStatus.NOT_STARTED
        assert cost.carry is None

    def test_one_mark_is_a_starting_point_not_a_zero(self) -> None:
        cost = cost_since_inception(
            PositionHistory(marks=(mark(D0, is_opening=True),)),
        )

        assert cost.status is CostStatus.ONE_MARK
        assert cost.carry is None

    def test_a_mark_that_left_a_lot_out_leaves_the_span_over_part(self) -> None:
        unpriced = dataclasses.replace(
            leg("b", 5, 4.0),
            volatility=None,
            price_per_share=None,
            value=None,
        )
        history = PositionHistory(
            marks=(
                mark(D0, (leg("a", 10, 10.0), unpriced), is_opening=True),
                mark(D1, (leg("a", 10, 9.0), leg("b", 5, 4.0))),
                mark(D2, (leg("a", 10, 8.0), leg("b", 5, 3.0))),
            ),
        )

        cost = cost_since_inception(history)

        assert cost.status is CostStatus.LEAVES_OUT_LOTS
        assert cost.carry is not None
        assert cost.carry.leaves_out_lots


class TestAnUnpricedMarkInsideTheSpan:
    """#605: an inner mark's value cancels, so the span's two ends decide."""

    @staticmethod
    def _history() -> PositionHistory:
        unpriced = dataclasses.replace(
            leg("b", 5, 4.0),
            volatility=None,
            price_per_share=None,
            value=None,
        )
        a, b = leg("a", 10, 10.0), leg("b", 5, 4.0)
        return PositionHistory(
            marks=(
                mark(D0, (a, b), is_opening=True),
                mark(D1, (leg("a", 10, 9.0), unpriced)),
                mark(D2, (leg("a", 10, 8.0), leg("b", 5, 3.0))),
            ),
        )

    def test_the_span_is_measured_and_equals_the_end_to_end_figure(
        self,
    ) -> None:
        history = self._history()

        cost = cost_since_inception(history)
        ends = realized_carry(
            history,
            start=history.marks[0],
            end=history.marks[-1],
        )

        assert cost.status is CostStatus.MEASURED
        assert cost.carry is not None
        assert not cost.carry.leaves_out_lots
        assert cost.carry.gross == pytest.approx(ends.gross)
        assert cost.carry.breaks == ()

    def test_the_inner_mark_is_named_and_its_periods_are_not_exact(
        self,
    ) -> None:
        cost = cost_since_inception(self._history())

        assert cost.unpriced_inside == (D1,)
        assert [p.leaves_out_lots for p in cost.periods] == [True, True]
        for period in cost.periods:
            (reason,) = texts(period)
            assert "not priced at the 14 Nov 2026 mark" in reason


class TestARepricingAnywhereInTheSpanIsNamed:
    """#566: only the two end marks were compared before."""

    def test_a_flip_and_back_is_named_though_the_ends_agree(self) -> None:
        marks = (
            mark(D0, (leg("a", 10, 10.0, origin="FILL"),), is_opening=True),
            mark(D1, (leg("a", 10, 9.0, origin="FETCHED"),)),
            mark(D2, (leg("a", 10, 8.0, origin="FILL"),)),
        )
        history = PositionHistory(marks=marks)

        end_to_end = realized_carry(history, start=marks[0], end=marks[-1])
        cost = cost_since_inception(history)

        assert end_to_end.repricings == ()
        assert [(r.was, r.now, r.mark) for r in cost.repricings] == [
            ("its fill price", "the feed", D1),
            ("the feed", "its fill price", D2),
        ]

    def test_a_change_across_a_mark_that_could_not_price_it_is_named(
        self,
    ) -> None:
        """#606: no adjacent pair of marks shows this one."""
        unpriced = dataclasses.replace(
            leg("a", 10, 9.0),
            volatility=None,
            price_per_share=None,
            value=None,
        )
        history = PositionHistory(
            marks=(
                mark(D0, (leg("a", 10, 10.0, origin="FILL"),), is_opening=True),
                mark(D1, (unpriced,)),
                mark(D2, (leg("a", 10, 8.0, origin="FETCHED"),)),
            ),
        )

        (found,) = cost_since_inception(history).repricings

        assert (found.was, found.now) == ("its fill price", "the feed")
        assert (found.earlier_mark, found.mark) == (D0, D2)

    def test_a_change_of_basis_is_not_looked_across(self) -> None:
        history = PositionHistory(
            marks=(
                mark(D0, (leg("a", 10, 10.0, origin="FILL"),), is_opening=True),
                _other(D1, (leg("a", 10, 9.0, origin="FILL"),)),  # type: ignore[arg-type]
                mark(D2, (leg("a", 10, 8.0, origin="FETCHED"),)),
                mark(D3, (leg("a", 10, 7.0, origin="FETCHED"),)),
            ),
        )

        assert cost_since_inception(history).repricings == ()

    def test_a_lot_opened_mid_span_is_named_when_it_changes(self) -> None:
        marks = (
            mark(D0, (leg("a", 10, 10.0, origin="FETCHED"),), is_opening=True),
            mark(
                D1,
                (
                    leg("a", 10, 9.0, origin="FETCHED"),
                    leg("b", 5, 4.0, origin="FILL"),
                ),
            ),
            mark(
                D2,
                (
                    leg("a", 10, 8.0, origin="FETCHED"),
                    leg("b", 5, 3.0, origin="FETCHED"),
                ),
            ),
        )
        history = PositionHistory(
            recorded_fills=(fill(FillKind.OPEN, "b", 5, 4.2, day=D1),),
            marks=marks,
        )

        cost = cost_since_inception(history)

        assert [r.position_id for r in cost.repricings] == ["b"]
        assert cost.repricings[0].mark == D2

    def test_a_repricing_is_not_a_break_so_the_span_stays_reconcilable(
        self,
    ) -> None:
        history = PositionHistory(
            marks=(
                mark(D0, (leg("a", 10, 10.0, origin="FILL"),), is_opening=True),
                mark(D1, (leg("a", 10, 9.0, origin="FETCHED"),)),
            ),
        )

        cost = cost_since_inception(history)

        assert cost.carry is not None
        assert cost.carry.reconcilable
        assert len(cost.repricings) == 1


class TestABasisChangeStartsTheSpanAgain:
    def test_the_span_runs_from_the_latest_change(self) -> None:
        history = PositionHistory(
            marks=(
                mark(D0, (leg("a", 10, 10.0),), is_opening=True),
                mark(D1, (leg("a", 10, 9.0),)),
                _other(D2, (leg("a", 10, 8.0),)),  # type: ignore[arg-type]
                _other(D3, (leg("a", 10, 7.0),)),  # type: ignore[arg-type]
            ),
        )

        cost = cost_since_inception(history)

        assert cost.basis_since == D2
        assert cost.carry is not None
        assert (cost.carry.start, cost.carry.end) == (D2, D3)
        assert cost.carry.gross == pytest.approx(1_000.0)

    def test_a_change_at_the_latest_mark_leaves_one_mark_on_the_new_basis(
        self,
    ) -> None:
        history = PositionHistory(
            marks=(
                mark(D0, (leg("a", 10, 10.0),), is_opening=True),
                mark(D1, (leg("a", 10, 9.0),)),
                _other(D2, (leg("a", 10, 8.0),)),  # type: ignore[arg-type]
            ),
        )

        cost = cost_since_inception(history)

        assert cost.status is CostStatus.ONE_MARK
        assert cost.carry is None
        assert cost.basis_since == D2


class TestWhichReasonsAreCountedOnce:
    def test_a_mark_shared_by_two_periods_names_its_reason_once(self) -> None:
        stale = leg("a", 10, 8.0, expired_unsettled=True)
        history = PositionHistory(
            marks=(
                mark(D0, (leg("a", 10, 10.0),), is_opening=True),
                mark(D1, (stale,)),
                mark(D2, (leg("a", 10, 6.0),)),
            ),
        )

        cost = cost_since_inception(history)

        assert cost.carry is not None
        assert len(cost.carry.breaks) == 1
        assert "no settlement recorded" in cost.carry.breaks[0].text

    def test_two_like_fills_with_no_fee_are_two_reasons(self) -> None:
        opens = tuple(
            fill(FillKind.OPEN, f"x{i}", 1, 1.0, day=D1, fees=None)
            for i in range(2)
        )
        history = PositionHistory(
            recorded_fills=opens,
            marks=(
                mark(D0, is_opening=True),
                mark(D1, tuple(leg(f"x{i}", 1, 1.0) for i in range(2))),
                mark(D2, tuple(leg(f"x{i}", 1, 1.0) for i in range(2))),
            ),
        )

        cost = cost_since_inception(history)

        assert cost.carry is not None
        assert len(texts(cost.carry)) == 2

    def test_a_redated_fill_across_an_inner_mark_leaves_the_span_tied(
        self,
    ) -> None:
        """Its lot and its cash both fall inside the span's two ends."""
        late = fill(
            FillKind.OPEN,
            "b",
            5,
            4.0,
            day=D1 - timedelta(days=1),
            fees=0.0,
            recorded_at=mark(D2).marked_at - timedelta(hours=16),
        )
        history = PositionHistory(
            recorded_fills=(late,),
            marks=(
                mark(D0, is_opening=True),
                mark(D1, (leg("b", 5, 4.0),)),
                mark(D2, (leg("b", 5, 3.0),)),
            ),
        )

        cost = cost_since_inception(history)

        assert cost.carry is not None
        assert cost.carry.reconcilable


class TestTheLatestPeriodAcrossABasisChange:
    def test_there_is_none_and_nothing_raises(self) -> None:
        history = PositionHistory(
            marks=(
                mark(D0, (leg("a", 10, 10.0),), is_opening=True),
                _other(D1, (leg("a", 10, 9.0),)),  # type: ignore[arg-type]
            ),
        )

        assert latest_period(history) is None


class TestTwoLotsOnOneContract:
    def test_a_mark_that_cannot_price_both_names_both(self) -> None:
        """A sentence names the contract, not the lot: two lots, two reasons."""
        stale = (
            leg("a", 10, 8.0, expired_unsettled=True),
            leg("b", 10, 8.0, expired_unsettled=True),
        )
        history = PositionHistory(
            marks=(
                mark(
                    D0,
                    (leg("a", 10, 10.0), leg("b", 10, 10.0)),
                    is_opening=True,
                ),
                mark(D1, stale),
                mark(D2, (leg("a", 10, 6.0), leg("b", 10, 6.0))),
            ),
        )

        cost = cost_since_inception(history)

        assert cost.carry is not None
        assert len(cost.carry.breaks) == 2


class TestAHoldingThatChanged:
    def test_it_is_said_so_the_rate_is_not_read_as_one_books(self) -> None:
        history = PositionHistory(
            marks=(
                mark(D0, (leg("a", 10, 10.0),), is_opening=True),
                mark(D1, (leg("a", 10, 9.0),), underlying_quantity=2000.0),
                mark(D2, (leg("a", 10, 8.0),), underlying_quantity=1000.0),
            ),
        )

        assert cost_since_inception(history).holding_changed
