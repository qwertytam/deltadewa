"""Tests for realized carry, the handbook's identity (#313).

Every figure is crafted from marks and fills with known values, so each
assertion is the identity worked by hand:
``gross = V0 + P - R_routine - V1``, ``net = gross - R_monetization``.
Contracts are 100 shares, so a lot of ``q`` at ``p`` is worth ``100 q p``.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime
from enum import StrEnum

import pytest

from deltadewa.analysis.realized_carry import (
    CorrectionEffect,
    RealizedCarry,
    correction_effect,
    cost_since_inception,
    hedged_return,
    latest_period,
    realized_carry,
    reconcile_book,
)
from deltadewa.portfolio.history import (
    BookMark,
    CloseReason,
    EditKind,
    FillKind,
    LegMark,
    PositionHistory,
)
from tests.history_builders import at, edit, fill, leg, mark, terms, texts

D0 = date(2026, 11, 7)
D1 = date(2026, 11, 14)
D2 = date(2026, 11, 21)

# 1000 shares at 5000: a 5,000,000 portfolio.
PORTFOLIO_VALUE = 5_000_000.0


def _mark_findings(history: PositionHistory) -> list[str]:
    """Reconciliation findings between marks, ignoring the live book."""
    return [
        finding
        for finding in reconcile_book(history, ())
        if not finding.startswith("live book")
    ]


class TestIdentity:
    """The four terms, the sign convention and the gross/net split."""

    def test_quiet_period_is_a_cost(self) -> None:
        """No trades, the book decays 10,000 -> 8,000: carry is +2,000."""
        start = mark(D0, (leg("a", 10, 10.0),))
        end = mark(D1, (leg("a", 10, 8.0),))
        result = realized_carry(PositionHistory(), start=start, end=end)
        assert (result.v0, result.v1) == (10_000.0, 8_000.0)
        assert result.gross == pytest.approx(2_000.0)
        assert result.net == pytest.approx(2_000.0)
        assert result.days == 7
        assert result.portfolio_value == PORTFOLIO_VALUE
        assert result.gross_annual_pct == pytest.approx(
            2_000.0 / PORTFOLIO_VALUE * 365 / 7 * 100,
        )
        assert result.reconcilable

    def test_crash_with_routine_close_is_a_gain(self) -> None:
        """When R - V1 dominates, carry goes negative: the hedge paid."""
        start = mark(D0, (leg("a", 10, 10.0),))
        sold = fill(
            FillKind.CLOSE,
            "a",
            -10,
            60.0,
            day=D1,
            fees=10.0,
            reason=CloseReason.ROUTINE,
        )
        end = mark(D1)
        result = realized_carry(
            PositionHistory(recorded_fills=(sold,)),
            start=start,
            end=end,
        )
        # 10,000 + 0 - 59,990 - 0
        assert result.received_routine == pytest.approx(59_990.0)
        assert result.gross == pytest.approx(-49_990.0)
        assert result.net == result.gross

    def test_monetization_is_kept_out_of_gross(self) -> None:
        """Harvested gains move net only; gross stays the premium."""
        start = mark(D0, (leg("a", 10, 10.0),))
        harvested = fill(
            FillKind.CLOSE,
            "a",
            -10,
            60.0,
            day=D1,
            fees=10.0,
            reason=CloseReason.MONETIZATION,
        )
        result = realized_carry(
            PositionHistory(recorded_fills=(harvested,)),
            start=start,
            end=mark(D1),
        )
        assert result.received_routine == pytest.approx(0.0)
        assert result.received_monetization == pytest.approx(59_990.0)
        assert result.gross == pytest.approx(10_000.0)
        assert result.net == pytest.approx(10_000.0 - 59_990.0)

    def test_roll_is_two_fills(self) -> None:
        """Close the old lot, open the new: the net debit is recoverable."""
        old, new = terms(4150.0), terms(4400.0, date(2027, 12, 17))
        start = mark(D0, (leg("old", 10, 3.0, contract=old),))
        closed = fill(
            FillKind.CLOSE,
            "old",
            -10,
            2.0,
            day=D1,
            fees=5.0,
            reason=CloseReason.ROUTINE,
            contract=old,
            roll_id="r",
        )
        opened = fill(
            FillKind.OPEN,
            "new",
            10,
            8.0,
            day=D1,
            fees=5.0,
            contract=new,
            roll_id="r",
        )
        end = mark(D1, (leg("new", 10, 7.5, contract=new),))
        history = PositionHistory(
            recorded_fills=(closed, opened),
            marks=(start, end),
        )
        result = realized_carry(history, start=start, end=end)
        assert result.paid == pytest.approx(8_005.0)
        assert result.received_routine == pytest.approx(1_995.0)
        # 3,000 + 8,005 - 1,995 - 7,500
        assert result.gross == pytest.approx(1_510.0)
        assert result.paid - result.received_routine == pytest.approx(6_010.0)
        # The two fills explain the end mark's lots exactly.
        assert _mark_findings(history) == []

    def test_partial_close(self) -> None:
        """Selling part of a lot: R is the cash, V1 the remainder."""
        start = mark(D0, (leg("a", 10, 10.0),))
        sold = fill(
            FillKind.CLOSE,
            "a",
            -4,
            12.0,
            day=D1,
            reason=CloseReason.ROUTINE,
        )
        end = mark(D1, (leg("a", 6, 11.0),))
        history = PositionHistory(recorded_fills=(sold,), marks=(start, end))
        result = realized_carry(history, start=start, end=end)
        # 10,000 + 0 - 4,800 - 6,600
        assert result.gross == pytest.approx(-1_400.0)
        assert _mark_findings(history) == []

    def test_short_open_is_a_credit_in_paid(self) -> None:
        """Selling a leg to open is negative P, not a receipt."""
        sold = fill(FillKind.OPEN, "s", -5, 2.0, day=D1)
        result = realized_carry(
            PositionHistory(recorded_fills=(sold,)),
            start=mark(D0),
            end=mark(D1, (leg("s", -5, 2.0),)),
        )
        assert result.paid == pytest.approx(-1_000.0)
        assert result.gross == pytest.approx(0.0)

    def test_fill_on_start_date_belongs_to_the_prior_period(self) -> None:
        """A mark on D includes trades dated D."""
        bought = fill(FillKind.OPEN, "a", 10, 10.0, day=D0)
        result = realized_carry(
            PositionHistory(recorded_fills=(bought,)),
            start=mark(D0, (leg("a", 10, 10.0),)),
            end=mark(D1, (leg("a", 10, 10.0),)),
        )
        assert result.paid == pytest.approx(0.0)
        assert result.gross == pytest.approx(0.0)


class TestPeriods:
    """Periods are spans between marks, and they add up."""

    def test_adjacent_periods_sum_to_the_whole(self) -> None:
        """The shared boundary mark makes quarters sum to the year."""
        m0 = mark(D0, (leg("a", 10, 10.0),), is_opening=True)
        m1 = mark(D1, (leg("a", 10, 9.0), leg("b", 5, 4.0)))
        m2 = mark(D2, (leg("b", 5, 3.0),))
        history = PositionHistory(
            recorded_fills=(
                fill(FillKind.OPEN, "b", 5, 4.2, day=D1, fees=3.0),
                fill(
                    FillKind.CLOSE,
                    "a",
                    -10,
                    8.5,
                    day=D2,
                    fees=3.0,
                    reason=CloseReason.MONETIZATION,
                ),
            ),
            marks=(m0, m1, m2),
        )
        first = realized_carry(history, start=m0, end=m1)
        second = realized_carry(history, start=m1, end=m2)
        whole = cost_since_inception(history).carry
        assert whole is not None
        assert first.gross + second.gross == pytest.approx(whole.gross)
        assert first.net + second.net == pytest.approx(whole.net)
        assert latest_period(history) == second

    def test_one_mark_is_not_a_measurement(self) -> None:
        """A single mark yields nothing, not zero."""
        history = PositionHistory(marks=(mark(D0, is_opening=True),))
        assert cost_since_inception(history).carry is None
        assert latest_period(history) is None

    def test_end_must_follow_start(self) -> None:
        """A period cannot run backwards or have zero length."""
        with pytest.raises(ValueError, match="not after start"):
            realized_carry(PositionHistory(), start=mark(D1), end=mark(D1))

    def test_mixed_basis_refused(self) -> None:
        """Two bases at the two ends would be a meaningless figure."""

        class _OtherBasis(StrEnum):
            MID = "MID"

        end = dataclasses.replace(mark(D1), basis=_OtherBasis.MID)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="one basis at both ends"):
            realized_carry(PositionHistory(), start=mark(D0), end=end)

    def test_the_end_marks_price_age_is_reported_not_graded(self) -> None:
        """How old the end mark's close was is a fact for the reader."""
        result = realized_carry(
            PositionHistory(),
            start=mark(D0),
            end=mark(D1, sessions_behind=4),
        )
        assert result.end_sessions_behind == 4
        assert result.reconcilable

    def test_no_underlying_means_no_percent(self) -> None:
        """Dollars still compute; a percent of nothing does not."""
        result = realized_carry(
            PositionHistory(),
            start=mark(D0, (leg("a", 1, 1.0),), underlying_quantity=0.0),
            end=mark(D1),
        )
        assert result.gross == pytest.approx(100.0)
        assert result.gross_annual_pct is None
        assert result.net_annual_pct is None


class TestBreaks:
    """Each reason a period cannot tie to a statement is named."""

    def test_book_edit_breaks_the_period(self) -> None:
        """A change with no fill makes the period unreconcilable."""
        history = PositionHistory(
            edits=(
                edit(
                    EditKind.AMEND,
                    "a",
                    day=D1,
                    quantity_before=10,
                    quantity_after=12,
                ),
            ),
        )
        result = realized_carry(history, start=mark(D0), end=mark(D1))
        assert not result.reconcilable
        assert texts(result) == (
            (
                "book edited without a fill on 14 Nov 2026 (AMEND): "
                "AMEND in a test"
            ),
        )

    def test_uncaptured_fees_are_named_and_not_zeroed(self) -> None:
        """The price still counts; the missing fee is a break, not 0."""
        bought = fill(FillKind.OPEN, "a", 10, 10.0, day=D1, fees=None)
        result = realized_carry(
            PositionHistory(recorded_fills=(bought,)),
            start=mark(D0),
            end=mark(D1, (leg("a", 10, 10.0),)),
        )
        assert result.paid == pytest.approx(10_000.0)
        assert texts(result) == (
            "OPEN PUT 4,150 13 Aug 2027 on 14 Nov 2026: fees not captured",
        )

    def test_uncaptured_price(self) -> None:
        """Both missing parts are named in one break."""
        bought = fill(FillKind.OPEN, "a", 10, None, day=D1, fees=None)
        result = realized_carry(
            PositionHistory(recorded_fills=(bought,)),
            start=mark(D0),
            end=mark(D1),
        )
        assert texts(result) == (
            (
                "OPEN PUT 4,150 13 Aug 2027 on 14 Nov 2026: price and fees not "
                "captured"
            ),
        )

    def test_expired_unsettled_lot(self) -> None:
        """A lot marked past expiry without a settlement is a break."""
        result = realized_carry(
            PositionHistory(),
            start=mark(D0),
            end=mark(D1, (leg("a", 10, 0.0, expired_unsettled=True),)),
        )
        assert len(result.breaks) == 1
        assert "no settlement recorded" in result.breaks[0].text

    def test_fill_recorded_after_the_end_mark(self) -> None:
        """Cash here, lot missing from V1."""
        late = fill(
            FillKind.OPEN,
            "a",
            1,
            1.0,
            day=date(2026, 11, 13),
            recorded_at=at(date(2026, 11, 16)),
        )
        result = realized_carry(
            PositionHistory(recorded_fills=(late,)),
            start=mark(D0),
            end=mark(D1),
        )
        assert texts(result) == (
            (
                "OPEN PUT 4,150 13 Aug 2027 dated 13 Nov 2026 was recorded "
                "after the 14 Nov 2026 mark was taken, so that mark does not "
                "include it"
            ),
        )

    def test_backdated_fill_breaks_the_following_period(self) -> None:
        """Cash in an earlier period, lot appears in this one's V1."""
        backdated = fill(
            FillKind.OPEN,
            "a",
            1,
            1.0,
            day=date(2026, 11, 6),
            recorded_at=at(date(2026, 11, 10)),
        )
        history = PositionHistory(recorded_fills=(backdated,))
        result = realized_carry(history, start=mark(D0), end=mark(D1))
        assert len(result.breaks) == 1
        assert "7 Nov 2026 mark" in result.breaks[0].text

    def test_fill_recorded_after_both_marks_is_not_this_period(self) -> None:
        """Its cash and its lot are both outside this period."""
        very_late = fill(
            FillKind.OPEN,
            "a",
            1,
            1.0,
            day=date(2026, 11, 6),
            recorded_at=at(date(2026, 11, 30)),
        )
        result = realized_carry(
            PositionHistory(recorded_fills=(very_late,)),
            start=mark(D0),
            end=mark(D1),
        )
        assert result.reconcilable


class TestAReDatedFill:
    """A correction that moves cash across a mark (#487).

    The lot entered the book when the trade was first recorded, and a
    correction cannot move it. So moving the date leaves the lot in one
    period and its cash in another, and **both** must say so: before the fix
    the source period read clean, the superseded record being unread.
    """

    @staticmethod
    def _history(
        *,
        recorded: date,
        was: date,
        now: date,
    ) -> PositionHistory:
        original = fill(
            FillKind.OPEN, "a", 1, 10.0, day=was, recorded_at=at(recorded)
        )
        fixed = fill(
            FillKind.OPEN,
            "a",
            1,
            10.0,
            day=now,
            recorded_at=at(date(2026, 11, 30)),
            supersedes=original.event_id,
        )
        return PositionHistory(recorded_fills=(original, fixed))

    def test_moved_later_breaks_both_periods(self) -> None:
        history = self._history(
            recorded=date(2026, 11, 12),
            was=date(2026, 11, 12),
            now=date(2026, 11, 18),
        )

        first = realized_carry(history, start=mark(D0), end=mark(D1))
        second = realized_carry(history, start=mark(D1), end=mark(D2))

        assert len(first.breaks) == 1
        assert "dated after the 14 Nov 2026 mark" in first.breaks[0].text
        assert len(second.breaks) == 1
        assert "14 Nov 2026 mark" in second.breaks[0].text

    def test_moved_earlier_breaks_both_periods(self) -> None:
        history = self._history(
            recorded=date(2026, 11, 18),
            was=date(2026, 11, 18),
            now=date(2026, 11, 12),
        )

        for start, end in ((D0, D1), (D1, D2)):
            result = realized_carry(history, start=mark(start), end=mark(end))
            assert len(result.breaks) == 1, (start, end)

    def test_the_span_over_both_still_ties(self) -> None:
        """The lot and its cash are both inside it."""
        history = self._history(
            recorded=date(2026, 11, 12),
            was=date(2026, 11, 12),
            now=date(2026, 11, 18),
        )

        result = realized_carry(history, start=mark(D0), end=mark(D2))

        assert result.reconcilable

    def test_moved_within_a_period_breaks_nothing(self) -> None:
        history = self._history(
            recorded=date(2026, 11, 12),
            was=date(2026, 11, 12),
            now=date(2026, 11, 10),
        )

        for start, end in ((D0, D1), (D1, D2)):
            assert realized_carry(
                history,
                start=mark(start),
                end=mark(end),
            ).reconcilable


class TestAPriceCorrectedAfterAMarkReadIt:
    """A never-quoted lot is marked at the IV its opening price implies."""

    @staticmethod
    def _carry(
        *, origin: str, price: float, corrected_on: date
    ) -> tuple[str, ...]:
        original = fill(FillKind.OPEN, "a", 1, 10.0, day=date(2026, 11, 12))
        fixed = fill(
            FillKind.OPEN,
            "a",
            1,
            price,
            day=date(2026, 11, 12),
            recorded_at=at(corrected_on),
            supersedes=original.event_id,
        )
        return texts(
            realized_carry(
                PositionHistory(recorded_fills=(original, fixed)),
                start=mark(D0),
                end=mark(D1, (leg("a", 1, 10.0, origin=origin),)),
            ),
        )

    def test_the_mark_that_used_the_wrong_price_is_named(self) -> None:
        breaks = self._carry(
            origin="FILL",
            price=11.0,
            corrected_on=date(2026, 11, 30),
        )

        assert len(breaks) == 1
        assert "since corrected" in breaks[0]
        assert "14 Nov 2026 mark" in breaks[0]

    @pytest.mark.parametrize(
        ("origin", "price", "corrected_on"),
        [
            ("FETCHED", 11.0, date(2026, 11, 30)),  # priced off the chain
            ("FILL", 10.0, date(2026, 11, 30)),  # only fees or note changed
            ("FILL", 11.0, date(2026, 11, 13)),  # fixed before the mark
        ],
    )
    def test_a_mark_that_did_not_is_not(
        self,
        origin: str,
        price: float,
        corrected_on: date,
    ) -> None:
        breaks = self._carry(
            origin=origin,
            price=price,
            corrected_on=corrected_on,
        )

        assert not any("since corrected" in line for line in breaks)


class TestWhatACorrectionWouldDo:
    """The review's warnings are this, so it has to name every period."""

    SPAN1 = (D0, D1)
    SPAN2 = (D1, D2)

    @staticmethod
    def _effect(
        *,
        latest_origin: str = "FETCHED",
        **changes: object,
    ) -> CorrectionEffect:
        original = fill(FillKind.OPEN, "a", 1, 10.0, day=date(2026, 11, 12))
        history = PositionHistory(
            recorded_fills=(original,),
            marks=(
                mark(D0),
                mark(D1, (leg("a", 1, 10.0),)),
                mark(D2, (leg("a", 1, 10.0, origin=latest_origin),)),
            ),
        )
        fixed = dataclasses.replace(
            original,
            event_id="fixed",
            recorded_at=at(date(2026, 11, 30)),
            supersedes=original.event_id,
            **changes,
        )
        return correction_effect(history, fixed)

    def test_a_price_restates_its_period(self) -> None:
        effect = self._effect(price_per_share=11.0)

        assert effect == CorrectionEffect((), (self.SPAN1,), False)

    @pytest.mark.parametrize(
        "changes",
        [{"note": "typo"}, {"trade_date": date(2026, 11, 10)}],
    )
    def test_nothing_that_moves_no_figure_is_said(
        self,
        changes: dict[str, object],
    ) -> None:
        assert self._effect(**changes) == CorrectionEffect((), (), False)

    def test_a_date_across_a_mark_breaks_both_sides(self) -> None:
        effect = self._effect(trade_date=date(2026, 11, 18))

        assert effect.broken == (self.SPAN1, self.SPAN2)
        assert not effect.next_period_broken

    def test_a_date_past_the_latest_mark_breaks_the_open_period(self) -> None:
        effect = self._effect(trade_date=date(2026, 11, 25))

        assert effect.broken == (self.SPAN1,)
        assert effect.next_period_broken

    def test_a_price_the_latest_mark_read_breaks_both_its_sides(self) -> None:
        effect = self._effect(price_per_share=11.0, latest_origin="FILL")

        assert effect.broken == (self.SPAN2,)
        assert effect.restated == (self.SPAN1,)
        assert effect.next_period_broken


class TestACorrectedQuantityReconciles:
    def test_the_book_is_checked_against_the_corrected_quantity(self) -> None:
        original = fill(FillKind.OPEN, "a", 10, 10.0, day=date(2026, 11, 10))
        fixed = dataclasses.replace(
            original,
            event_id="fixed",
            quantity=12,
            recorded_at=at(date(2026, 11, 10), 15),
            supersedes=original.event_id,
        )
        history = PositionHistory(
            recorded_fills=(original, fixed),
            marks=(mark(D0), mark(D1, (leg("a", 12, 10.0),))),
        )

        assert _mark_findings(history) == []


class TestTradesOnAMarksOwnDate:
    """The weekly mark is taken on a Monday, while the market is open (#520).

    A trade has a date and no time. One recorded after that day's mark
    belongs to the next period, whose opening mark was taken without it.
    """

    M0 = date(2027, 2, 1)
    M1 = date(2027, 2, 8)
    M2 = date(2027, 2, 15)

    @staticmethod
    def _utc(day: date, hour: int, minute: int = 0) -> datetime:
        return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)

    def _monday_mark(self, day: date, legs: tuple[LegMark, ...]) -> BookMark:
        return mark(day, legs, marked_at=self._utc(day, 15, 30))

    def _periods(
        self,
        history: PositionHistory,
    ) -> tuple[RealizedCarry, RealizedCarry]:
        m0, m1, m2 = history.marks
        return (
            realized_carry(history, start=m0, end=m1),
            realized_carry(history, start=m1, end=m2),
        )

    def test_a_roll_after_the_mark_breaks_neither_period(self) -> None:
        afternoon = self._utc(self.M1, 18)
        history = PositionHistory(
            recorded_fills=(
                fill(
                    FillKind.CLOSE,
                    "a",
                    -10,
                    44.0,
                    day=self.M1,
                    recorded_at=afternoon,
                    reason=CloseReason.ROUTINE,
                ),
                fill(
                    FillKind.OPEN,
                    "b",
                    10,
                    62.0,
                    day=self.M1,
                    recorded_at=afternoon,
                ),
            ),
            marks=(
                self._monday_mark(self.M0, (leg("a", 10, 50.0),)),
                self._monday_mark(self.M1, (leg("a", 10, 45.0),)),
                self._monday_mark(self.M2, (leg("b", 10, 60.0),)),
            ),
        )

        before, after = self._periods(history)

        assert before.reconcilable
        assert before.paid == pytest.approx(0.0)
        assert after.reconcilable
        assert after.paid == pytest.approx(62_000.0)
        assert after.received_routine == pytest.approx(44_000.0)

    def test_a_removal_after_the_mark_breaks_the_period_that_loses_it(
        self,
    ) -> None:
        """It used to flag the period already reported, and pass this one."""
        history = PositionHistory(
            edits=(
                edit(
                    EditKind.DELETE,
                    "a",
                    day=self.M1,
                    quantity_before=10,
                    quantity_after=0,
                    recorded_at=self._utc(self.M1, 18),
                ),
            ),
            marks=(
                self._monday_mark(self.M0, (leg("a", 10, 50.0),)),
                self._monday_mark(self.M1, (leg("a", 10, 45.0),)),
                self._monday_mark(self.M2, ()),
            ),
        )

        before, after = self._periods(history)

        assert before.reconcilable
        assert not after.reconcilable
        assert any("DELETE" in reason for reason in texts(after))

    def test_a_trade_recorded_before_the_mark_is_in_the_period_it_ends(
        self,
    ) -> None:
        morning = self._utc(self.M1, 14)
        history = PositionHistory(
            recorded_fills=(
                fill(
                    FillKind.OPEN,
                    "b",
                    10,
                    62.0,
                    day=self.M1,
                    recorded_at=morning,
                ),
            ),
            marks=(
                self._monday_mark(self.M0, ()),
                self._monday_mark(self.M1, (leg("b", 10, 61.0),)),
                self._monday_mark(self.M2, (leg("b", 10, 60.0),)),
            ),
        )

        before, after = self._periods(history)

        assert before.reconcilable
        assert before.paid == pytest.approx(62_000.0)
        assert after.paid == pytest.approx(0.0)
        # The two periods still add to the whole.
        whole = cost_since_inception(history).carry
        assert whole is not None
        assert before.gross + after.gross == pytest.approx(whole.gross)


class TestHedgedReturn:
    """Before- and after-hedge return over one period."""

    def test_after_hedge_subtracts_net_carry(self) -> None:
        """Spot -20%, net carry is a 100,000 gain on 5,000,000: +2pp."""
        start = mark(D0, (leg("a", 10, 10.0),))
        end = mark(D1, spot=4000.0)
        harvested = fill(
            FillKind.CLOSE,
            "a",
            -10,
            110.0,
            day=D1,
            reason=CloseReason.MONETIZATION,
        )
        carry = realized_carry(
            PositionHistory(recorded_fills=(harvested,)),
            start=start,
            end=end,
        )
        assert carry.net == pytest.approx(-100_000.0)
        result = hedged_return(carry, start=start, end=end)
        assert result.before_hedge_pct == pytest.approx(-20.0)
        assert result.after_hedge_pct == pytest.approx(-18.0)
        assert result.unavailable_reason is None

    def test_changed_holding_is_unavailable(self) -> None:
        """Underlying flows are not recorded, so no return is invented."""
        start = mark(D0)
        end = mark(D1, underlying_quantity=1200.0)
        carry = realized_carry(PositionHistory(), start=start, end=end)
        result = hedged_return(carry, start=start, end=end)
        assert result.before_hedge_pct is None
        assert result.after_hedge_pct is None
        assert result.unavailable_reason is not None
        assert "holding changed" in result.unavailable_reason

    def test_no_holding_is_unavailable(self) -> None:
        """A zero-value portfolio has no return."""
        start = mark(D0, underlying_quantity=0.0)
        end = mark(D1, underlying_quantity=0.0)
        carry = realized_carry(PositionHistory(), start=start, end=end)
        result = hedged_return(carry, start=start, end=end)
        assert result.unavailable_reason == "no underlying holding is recorded"

    def test_marks_must_match_the_carry(self) -> None:
        """A return over other marks than the carry's is refused."""
        carry = realized_carry(PositionHistory(), start=mark(D0), end=mark(D1))
        with pytest.raises(ValueError, match="marks carry was computed on"):
            hedged_return(carry, start=mark(D0), end=mark(D2))


class TestReconcileBook:
    """The history must explain every lot each mark and the book hold."""

    def test_consistent_history_has_no_findings(self) -> None:
        """Opening mark plus fills reproduces every later mark."""
        m0 = mark(D0, (leg("a", 10, 1.0),), is_opening=True)
        bought = fill(FillKind.OPEN, "b", 5, 1.0, day=D1)
        m1 = mark(D1, (leg("a", 10, 1.0), leg("b", 5, 1.0)))
        history = PositionHistory(recorded_fills=(bought,), marks=(m0, m1))
        assert reconcile_book(history, ()) == (
            "live book: lot a — the history implies 10 contracts, 0 held",
            "live book: lot b — the history implies 5 contracts, 0 held",
        )

    def test_unrecorded_change_between_marks(self) -> None:
        """A lot that grew with no fill or edit is a finding."""
        m0 = mark(D0, (leg("a", 10, 1.0),))
        m1 = mark(D1, (leg("a", 12, 1.0),))
        history = PositionHistory(marks=(m0, m1))
        findings = reconcile_book(history, ())
        assert findings[0] == (
            "14 Nov 2026 mark: lot a — the history implies 10 contracts, "
            "12 held"
        )

    def test_edits_are_applied(self) -> None:
        """AMEND sets the quantity, DELETE clears the lot."""
        m0 = mark(D0, (leg("a", 10, 1.0), leg("b", 3, 1.0)))
        history = PositionHistory(
            edits=(
                edit(
                    EditKind.AMEND,
                    "a",
                    day=D1,
                    quantity_before=10,
                    quantity_after=12,
                ),
                edit(EditKind.DELETE, "b", day=D1, quantity_before=3),
            ),
            marks=(m0, mark(D1, (leg("a", 12, 1.0),))),
        )
        assert reconcile_book(history, ()) == (
            "live book: lot a — the history implies 12 contracts, 0 held",
        )

    def test_replace_makes_the_segment_uncheckable(self) -> None:
        """After an import the lots are new; say so instead of guessing."""
        history = PositionHistory(
            edits=(edit(EditKind.REPLACE, None, day=D1),),
            marks=(mark(D0, (leg("a", 10, 1.0),)),),
        )
        findings = reconcile_book(history, ())
        assert findings == (
            (
                "live book: the book was replaced by an import on "
                "14 Nov 2026, so its lots cannot be checked against the "
                "history until the next mark"
            ),
        )

    def test_no_mark_no_findings(self) -> None:
        """Before the history starts there is nothing to check against."""
        assert reconcile_book(PositionHistory(), ()) == ()
