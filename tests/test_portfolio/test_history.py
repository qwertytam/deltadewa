"""Tests for the position-history records (#313).

Covers each record's validation, the one place cash is derived
(``Fill.cash_flow``), the JSON codec and its refusal of shapes it was not
written for, correction (supersession) rules, and ``mark_book``'s reuse of
the leg-value read every other surface uses.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime

import pytest

from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.portfolio.core import OptionPortfolio
from deltadewa.portfolio.history import (
    SCHEMA_VERSION,
    BookEdit,
    BookMark,
    CloseReason,
    EditKind,
    Fill,
    FillKind,
    HistorySchemaError,
    MarkBasis,
    MarkInput,
    PositionHistory,
    fill_cash,
    is_after_mark,
    mark_book,
    record_from_json,
)
from tests.book_helpers import FlatVolPortfolio
from tests.history_builders import SIZE, at, edit, fill, leg, mark, terms

D1 = date(2026, 11, 7)
D2 = date(2026, 11, 14)


class TestFillValidation:
    """A fill no trade could have produced is refused at construction."""

    def test_close_needs_a_reason(self) -> None:
        """CLOSE without a reason cannot be partitioned into R."""
        with pytest.raises(ValueError, match="needs a reason"):
            fill(FillKind.CLOSE, "a", -1, 10.0, day=D1)

    def test_open_has_no_reason(self) -> None:
        """A reason on an OPEN fill is meaningless and refused."""
        with pytest.raises(ValueError, match="no close reason"):
            fill(
                FillKind.OPEN,
                "a",
                1,
                10.0,
                day=D1,
                reason=CloseReason.ROUTINE,
            )

    def test_settle_is_always_routine(self) -> None:
        """A settlement cannot be recorded as a monetization."""
        with pytest.raises(ValueError, match="always ROUTINE"):
            fill(
                FillKind.SETTLE,
                "a",
                -1,
                0.0,
                day=D1,
                reason=CloseReason.MONETIZATION,
            )

    @pytest.mark.parametrize(
        ("quantity", "price", "fees", "match"),
        [
            (0, 1.0, 0.0, "non-zero"),
            (1, -1.0, 0.0, "price_per_share"),
            (1, 1.0, -0.01, "fees"),
        ],
    )
    def test_impossible_values(
        self,
        quantity: int,
        price: float,
        fees: float,
        match: str,
    ) -> None:
        """Zero quantity, negative price and negative fees are refused."""
        with pytest.raises(ValueError, match=match):
            fill(FillKind.OPEN, "a", quantity, price, day=D1, fees=fees)

    def test_naive_recorded_at_refused(self) -> None:
        """A naive timestamp cannot be ordered against marks."""
        with pytest.raises(ValueError, match="timezone-aware"):
            fill(
                FillKind.OPEN,
                "a",
                1,
                1.0,
                day=D1,
                recorded_at=datetime(2026, 11, 7, 12),
            )

    def test_delete_edit_must_name_its_lot(self) -> None:
        """Only a whole-book REPLACE may omit the lot."""
        with pytest.raises(ValueError, match="must name its lot"):
            edit(EditKind.DELETE, None, day=D1)


class TestCashFlow:
    """``Fill.cash_flow``: ``+`` received, ``-`` paid, fees always cost."""

    def test_buying_pays_premium_plus_fees(self) -> None:
        """OPEN +2 @ 10.00 on 100-share contracts with 5.00 fees pays 2005."""
        assert fill(
            FillKind.OPEN,
            "a",
            2,
            10.0,
            day=D1,
            fees=5.0,
        ).cash_flow() == pytest.approx(-2005.0)

    def test_selling_receives_proceeds_less_fees(self) -> None:
        """CLOSE -2 @ 15.00 with 5.00 fees receives 2995."""
        closed = fill(
            FillKind.CLOSE,
            "a",
            -2,
            15.0,
            day=D1,
            fees=5.0,
            reason=CloseReason.ROUTINE,
        )
        assert closed.cash_flow() == pytest.approx(2995.0)

    def test_short_assignment_pays(self) -> None:
        """Settling a short lot (+1 back to flat) at 20.00 pays 2000."""
        settled = fill(FillKind.SETTLE, "a", 1, 20.0, day=D1)
        assert settled.cash_flow() == pytest.approx(-2000.0)

    def test_worthless_expiry_is_zero_not_none(self) -> None:
        """A recorded zero settlement is a measurement: 0.0."""
        settled = fill(FillKind.SETTLE, "a", -1, 0.0, day=D1)
        assert settled.cash_flow() == pytest.approx(0.0)

    @pytest.mark.parametrize(("price", "fees"), [(None, 0.0), (1.0, None)])
    def test_unknown_is_not_zero(
        self,
        price: float | None,
        fees: float | None,
    ) -> None:
        """An uncaptured price or fee yields no cash figure at all."""
        assert (
            fill(FillKind.OPEN, "a", 1, price, day=D1, fees=fees).cash_flow()
            is None
        )


class TestFillCashIsTheOneFormula:
    """A form's preview and a recorded fill cannot disagree on the cash."""

    @pytest.mark.parametrize(
        ("quantity", "price", "fees"),
        [(2, 10.0, 5.0), (-2, 15.0, 5.0), (3, 0.0, 0.0)],
        ids=["buy", "sell", "worthless settlement"],
    )
    def test_matches_a_recorded_fill(
        self,
        quantity: int,
        price: float,
        fees: float,
    ) -> None:
        recorded = fill(
            FillKind.OPEN if quantity > 0 else FillKind.SETTLE,
            "a",
            quantity,
            price,
            day=D1,
            fees=fees,
        )

        assert recorded.cash_flow() == pytest.approx(
            fill_cash(
                quantity=quantity,
                price_per_share=price,
                fees=fees,
                contract_size=SIZE,
            ),
        )

    def test_fees_reduce_cash_in_both_directions(self) -> None:
        paid = fill_cash(
            quantity=1,
            price_per_share=10.0,
            fees=2.0,
            contract_size=100,
        )
        received = fill_cash(
            quantity=-1,
            price_per_share=10.0,
            fees=2.0,
            contract_size=100,
        )

        assert paid == pytest.approx(-1002.0)
        assert received == pytest.approx(998.0)


class TestCodec:
    """Every record round-trips, and unknown shapes are refused."""

    def test_fill_round_trip(self) -> None:
        """A fully populated fill reads back equal."""
        original = fill(
            FillKind.CLOSE,
            "a",
            -3,
            12.5,
            day=D1,
            fees=None,
            reason=CloseReason.MONETIZATION,
            roll_id="r1",
        )
        assert record_from_json(original.to_json()) == original

    def test_edit_round_trip(self) -> None:
        """A book edit reads back equal."""
        original = edit(
            EditKind.AMEND,
            "a",
            day=D1,
            quantity_before=5,
            quantity_after=6,
        )
        assert record_from_json(original.to_json()) == original

    def test_mark_round_trip(self) -> None:
        """Origins, quote sessions and the priced close's age read back."""
        original = mark(
            D1,
            (
                leg("a", 10, 3.25, origin="LAST_GOOD", quote_session=D1),
                leg("c", 3, 1.5, origin="FILL", quote_session=D1),
                leg("b", -2, 0.0, expired_unsettled=True, origin="TYPED"),
            ),
            priced_session=D1,
            sessions_behind=4,
            is_opening=True,
        )
        assert record_from_json(original.to_json()) == original

    def test_an_unpriced_lot_round_trips_as_unknown_not_zero(self) -> None:
        unpriced = dataclasses.replace(
            leg("a", 10, 3.25, origin="UNMEASURED"),
            volatility=None,
            price_per_share=None,
            value=None,
        )
        original = mark(D1, (unpriced, leg("b", 1, 2.0)))

        restored = record_from_json(original.to_json())

        assert restored == original
        assert restored.hedge_value == pytest.approx(200.0)
        assert [lot.position_id for lot in restored.unpriced_legs] == ["a"]

    @pytest.mark.parametrize(
        "key",
        ["priced_session", "sessions_behind"],
    )
    def test_a_mark_without_a_new_key_is_refused(self, key: str) -> None:
        """No default hides a mark the converter has not converted."""
        data = mark(D1, (leg("a", 1, 1.0),)).to_json()
        del data[key]

        with pytest.raises(HistorySchemaError, match="malformed"):
            record_from_json(data)

    def test_a_schema_one_record_points_at_the_converter(self) -> None:
        data = fill(FillKind.OPEN, "a", 1, 1.0, day=D1).to_json()
        data["schema"] = 1

        with pytest.raises(HistorySchemaError, match="upgrade_to_3"):
            record_from_json(data)

    @pytest.mark.parametrize(
        ("mutate", "match"),
        [
            ({"schema": SCHEMA_VERSION + 1}, "refusing to guess"),
            ({"schema": None}, "refusing to guess"),
            ({"record": "trade"}, "unknown history record type"),
            ({"kind": "EXERCISE"}, "malformed"),
        ],
    )
    def test_refuses_what_it_was_not_written_as(
        self,
        mutate: dict[str, object],
        match: str,
    ) -> None:
        """Version, record type and enum values are checked, not trusted."""
        data = fill(FillKind.OPEN, "a", 1, 1.0, day=D1).to_json() | mutate
        with pytest.raises(HistorySchemaError, match=match):
            record_from_json(data)

    def test_missing_field_is_a_schema_error(self) -> None:
        """A dropped field surfaces as a schema error, not a KeyError."""
        data = fill(FillKind.OPEN, "a", 1, 1.0, day=D1).to_json()
        del data["terms"]
        with pytest.raises(HistorySchemaError, match="malformed"):
            record_from_json(data)

    def test_non_mapping_refused(self) -> None:
        """A JSON array or scalar is not a record."""
        with pytest.raises(HistorySchemaError, match="mapping"):
            record_from_json([1, 2])


def _set(data: dict[str, object], path: str, value: object) -> None:
    """Set a nested field, e.g. ``legs.0.terms.strike``."""
    *parents, last = path.split(".")
    target: object = data
    for part in parents:
        target = (
            target[int(part)] if part.isdigit() else target[part]  # type: ignore[index]
        )
    target[last] = value  # type: ignore[index]


def _records() -> dict[str, dict[str, object]]:
    return {
        "fill": fill(FillKind.OPEN, "a", 3, 12.5, day=D1, fees=1.0).to_json(),
        "edit": edit(
            EditKind.AMEND,
            "a",
            day=D1,
            quantity_before=5,
            quantity_after=6,
        ).to_json()
        | {"before": terms().to_json()},
        "mark": mark(
            D1,
            (leg("a", 10, 3.25),),
            priced_session=D1,
            sessions_behind=1,
        ).to_json(),
    }


_WHOLE_FIELDS = (
    ("fill", "quantity"),
    ("fill", "terms.contract_size"),
    ("edit", "quantity_before"),
    ("edit", "quantity_after"),
    ("edit", "before.contract_size"),
    ("mark", "sessions_behind"),
    ("mark", "legs.0.quantity"),
)

_NUMBER_FIELDS = (
    ("fill", "price_per_share"),
    ("fill", "fees"),
    ("fill", "terms.strike"),
    ("mark", "spot"),
    ("mark", "risk_free_rate"),
    ("mark", "dividend_yield"),
    ("mark", "underlying_quantity"),
    ("mark", "legs.0.volatility"),
    ("mark", "legs.0.price_per_share"),
    ("mark", "legs.0.value"),
)


class TestStrictNumbers:
    """#596: a wrong-typed field means the file was damaged, so it says so."""

    @pytest.mark.parametrize(("record", "path"), _WHOLE_FIELDS)
    @pytest.mark.parametrize("value", ["3", True, 3.0])
    def test_a_whole_number_field_takes_only_an_integer(
        self,
        record: str,
        path: str,
        value: object,
    ) -> None:
        data = _records()[record]
        _set(data, path, value)

        with pytest.raises(HistorySchemaError, match="whole number"):
            record_from_json(data)

    @pytest.mark.parametrize(("record", "path"), _NUMBER_FIELDS)
    @pytest.mark.parametrize("value", ["3", True])
    def test_a_number_field_takes_no_string_or_bool(
        self,
        record: str,
        path: str,
        value: object,
    ) -> None:
        data = _records()[record]
        _set(data, path, value)

        with pytest.raises(HistorySchemaError, match="must be a number"):
            record_from_json(data)

    @pytest.mark.parametrize(("record", "path"), _NUMBER_FIELDS)
    def test_a_number_field_takes_an_integer(
        self,
        record: str,
        path: str,
    ) -> None:
        data = _records()[record]
        _set(data, path, 3)

        assert record_from_json(data)


class TestSupersession:
    """Corrections replace what was recorded, never what was traded."""

    def test_correction_replaces_the_original(self) -> None:
        """A later fill fixing the fee is the one in force."""
        original = fill(FillKind.OPEN, "a", 1, 10.0, day=D1, fees=None)
        fixed = dataclasses.replace(
            original,
            event_id="fix",
            fees=1.3,
            supersedes=original.event_id,
        )
        history = PositionHistory(recorded_fills=(original, fixed))
        assert history.fills == (fixed,)
        assert history.recorded_fills == (original, fixed)

    def test_a_correction_can_itself_be_corrected(self) -> None:
        """Chains resolve to the last correction."""
        first = fill(FillKind.OPEN, "a", 1, 10.0, day=D1)
        second = dataclasses.replace(
            first,
            event_id="2",
            price_per_share=11.0,
            supersedes=first.event_id,
        )
        third = dataclasses.replace(
            first,
            event_id="3",
            price_per_share=12.0,
            supersedes="2",
        )
        history = PositionHistory(recorded_fills=(first, second, third))
        assert history.fills == (third,)

    def test_unknown_target_refused(self) -> None:
        """A correction of nothing is refused."""
        stray = fill(FillKind.OPEN, "a", 1, 10.0, day=D1, supersedes="nope")
        with pytest.raises(ValueError, match="never recorded"):
            PositionHistory(recorded_fills=(stray,))

    @pytest.mark.parametrize(
        "change",
        [{"position_id": "b"}, {"kind": FillKind.SETTLE}],
    )
    def test_correction_cannot_change_which_trade_it_was(
        self,
        change: dict[str, object],
    ) -> None:
        original = fill(FillKind.OPEN, "a", 1, 10.0, day=D1)
        wrong = dataclasses.replace(
            original,
            event_id="x",
            supersedes=original.event_id,
            **change,
        )
        with pytest.raises(ValueError, match="changes its kind, lot"):
            PositionHistory(recorded_fills=(original, wrong))

    @staticmethod
    def _requantified(original: Fill, hour: int) -> Fill:
        return dataclasses.replace(
            original,
            event_id="x",
            quantity=2,
            recorded_at=at(D1, hour),
            supersedes=original.event_id,
        )

    def test_quantity_can_be_fixed_before_any_mark(self) -> None:
        original = fill(FillKind.OPEN, "a", 1, 10.0, day=D1)
        fixed = self._requantified(original, 15)

        # The mark at 22:00 came after the correction, so saw the fix.
        history = PositionHistory(
            recorded_fills=(original, fixed),
            marks=(mark(D1),),
        )

        assert history.fills == (fixed,)

    def test_quantity_cannot_be_fixed_once_a_mark_was_taken(self) -> None:
        original = fill(FillKind.OPEN, "a", 1, 10.0, day=D1)
        late = self._requantified(original, 23)

        with pytest.raises(ValueError, match="a weekly mark"):
            PositionHistory(recorded_fills=(original, late), marks=(mark(D1),))

    def test_quantity_cannot_be_fixed_after_a_later_trade(self) -> None:
        original = fill(FillKind.OPEN, "a", 1, 10.0, day=D1)
        closed = fill(
            FillKind.CLOSE,
            "a",
            -1,
            11.0,
            day=D1,
            reason=CloseReason.ROUTINE,
            recorded_at=at(D1, 13),
        )

        with pytest.raises(ValueError, match="a later trade"):
            PositionHistory(
                recorded_fills=(
                    original,
                    closed,
                    self._requantified(original, 15),
                ),
            )

    def test_only_an_opening_fill_has_a_contract_to_fix(self) -> None:
        sold = fill(
            FillKind.CLOSE,
            "a",
            -1,
            11.0,
            day=D1,
            reason=CloseReason.ROUTINE,
        )

        with pytest.raises(ValueError, match="only an opening fill"):
            PositionHistory(
                recorded_fills=(sold, self._requantified(sold, 15)),
            )

    def test_double_correction_refused(self) -> None:
        """Two corrections of one fill would be ambiguous."""
        original = fill(FillKind.OPEN, "a", 1, 10.0, day=D1)
        one, two = (
            dataclasses.replace(
                original,
                event_id=eid,
                supersedes=original.event_id,
            )
            for eid in ("1", "2")
        )
        with pytest.raises(ValueError, match="more than once"):
            PositionHistory(recorded_fills=(original, one, two))


class TestPositionHistory:
    """Marks are ordered, unique per date, and only the first opens."""

    def test_marks_sorted_and_start_reported(self) -> None:
        """Out-of-order marks are sorted; the first date is the start."""
        history = PositionHistory(marks=(mark(D2), mark(D1, is_opening=True)))
        assert [m.mark_date for m in history.marks] == [D1, D2]
        assert history.history_start == D1
        assert history.opening_mark is history.marks[0]

    def test_empty_history_has_no_start(self) -> None:
        """Nothing recorded means no start date, not a default one."""
        assert PositionHistory().history_start is None

    def test_two_marks_one_date_refused(self) -> None:
        """A boundary is computed once; two for one date is a corruption."""
        with pytest.raises(ValueError, match="share a mark_date"):
            PositionHistory(marks=(mark(D1), mark(D1)))

    def test_opening_mark_must_be_first(self) -> None:
        """Only the earliest mark can start the history."""
        with pytest.raises(ValueError, match="only the earliest"):
            PositionHistory(marks=(mark(D1), mark(D2, is_opening=True)))

    def test_period_membership_is_half_open(self) -> None:
        """A fill recorded before the start mark is in the prior period."""
        on_start = fill(FillKind.OPEN, "a", 1, 1.0, day=D1)
        on_end = fill(FillKind.OPEN, "b", 1, 1.0, day=D2)
        history = PositionHistory(recorded_fills=(on_start, on_end))
        # The builders record at noon and mark at 22:00 UTC.
        assert history.fills_between(mark(D1), mark(D2)) == (on_end,)

    @pytest.mark.parametrize(
        ("recorded_hour", "after"),
        [(15, False), (16, True)],
    )
    def test_on_the_marks_own_date_recording_time_decides(
        self,
        recorded_hour: int,
        after: bool,
    ) -> None:
        """A mark taken at 15:30 UTC splits its own day."""
        boundary = mark(D1, marked_at=at(D1, 15).replace(minute=30))

        assert is_after_mark(D1, at(D1, recorded_hour), boundary) is after

    @pytest.mark.parametrize(
        ("day", "after"),
        [(date(2026, 11, 6), False), (date(2026, 11, 8), True)],
    )
    def test_on_any_other_date_the_date_decides(
        self,
        day: date,
        after: bool,
    ) -> None:
        """Whenever it was recorded."""
        for recorded in (at(date(2026, 11, 1)), at(date(2026, 11, 30))):
            assert is_after_mark(day, recorded, mark(D1)) is after

    def test_a_correction_keeps_the_originals_place(self) -> None:
        """Fixing a fee weeks later must not move the trade."""
        original = fill(
            FillKind.OPEN,
            "a",
            1,
            1.0,
            day=D1,
            recorded_at=at(D1, 9),
            fees=None,
        )
        corrected = fill(
            FillKind.OPEN,
            "a",
            1,
            1.0,
            day=D1,
            recorded_at=at(D2, 9),
            fees=2.0,
            supersedes=original.event_id,
        )
        history = PositionHistory(recorded_fills=(original, corrected))

        assert history.booked_at(history.fills[0]) == at(D1, 9)
        assert history.fills_between(mark(D1), mark(D2)) == ()

    def test_edit_kinds_cover_the_unfilled_changes(self) -> None:
        """AMEND, DELETE, REPLACE and GROUP are the whole vocabulary."""
        assert {k.value for k in EditKind} == {
            "AMEND",
            "DELETE",
            "REPLACE",
            "GROUP",
        }
        assert isinstance(edit(EditKind.REPLACE, None, day=D1), BookEdit)


def _mark(book: OptionPortfolio, **kwargs: object) -> BookMark:
    """Mark *book* with every lot fetched from its own day's close."""
    return mark_book(
        book,
        inputs={
            position.position_id: MarkInput("FETCHED", date(2026, 11, 6))
            for position in book.positions
        },
        priced_session=date(2026, 11, 6),
        sessions_behind=0,
        **kwargs,  # type: ignore[arg-type]
    )


class TestMarkBook:
    """``mark_book`` prices through the shared leg-value read."""

    @pytest.fixture
    def book(self) -> OptionPortfolio:
        """A pinned two-lot SPX book, one lot already expired."""
        valuation = datetime(2026, 11, 6, tzinfo=UTC)
        portfolio = FlatVolPortfolio(
            underlying_quantity=2000.0,
            spot_price=5000.0,
            volatility=0.2,
            risk_free_rate=0.04,
            dividend_yield=0.015,
            valuation_date=valuation,
            symbol="SPX",
            default_exercise_style=ExerciseStyle.EUROPEAN,
            contract_size=100,
        )
        portfolio.add_position(
            strike_price=4150.0,
            maturity_date=datetime(2027, 8, 13, tzinfo=UTC),
            quantity=10,
            option_type=OptionType.PUT,
        )
        portfolio.add_position(
            strike_price=4500.0,
            maturity_date=datetime(2026, 10, 16, tzinfo=UTC),
            quantity=5,
            option_type=OptionType.PUT,
            reject_expired=False,
        )
        return portfolio

    def test_mark_reads_the_book(self, book: OptionPortfolio) -> None:
        """Date, inputs and each lot's value come from the book itself."""
        result = _mark(
            book,
            marked_at=at(date(2026, 11, 7), 3),
            written_by="weekly_report",
        )
        assert result.mark_date == date(2026, 11, 6)
        assert result.basis is MarkBasis.MODEL
        assert result.spot == pytest.approx(5000.0)
        assert result.priced_session == date(2026, 11, 6)
        assert result.sessions_behind == 0
        assert {lot.volatility_origin for lot in result.legs} == {"FETCHED"}
        assert result.portfolio_value == pytest.approx(10_000_000.0)
        assert not result.is_opening
        for lot, position in zip(result.legs, book.positions, strict=True):
            assert lot.position_id == position.position_id
            assert lot.value == pytest.approx(position.position_value())
            assert lot.terms == dataclasses.replace(
                terms(),
                strike=position.option.strike_price,
                expiry=position.option.maturity_date.date(),
            )
        assert result.hedge_value == pytest.approx(book.total_value())

    def test_expired_lot_is_flagged_unsettled(
        self,
        book: OptionPortfolio,
    ) -> None:
        """A lot past expiry still in the book has no settlement yet."""
        result = _mark(book, marked_at=at(D1), written_by="t")
        assert [lot.expired_unsettled for lot in result.legs] == [False, True]
        assert result.expired_unsettled_legs == (result.legs[1],)
