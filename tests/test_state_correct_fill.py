"""Correcting a recorded fill, and what the held lot does (#487).

History is append-only: a correction is a new fill superseding the old one.
The points that matter: the corrected figures are what realized carry reads,
the held lot agrees with them, the contract can be fixed only before anything
rests on it, and a refused correction writes nothing.

Every strike, price, fee and date here is an invented figure.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest

from deltadewa.analysis.book_changes import build_book_change_log
from deltadewa.analysis.realized_carry import reconcile_book
from deltadewa.app import correction_entry as ce
from deltadewa.app import trade_entry as te
from deltadewa.history_cli import take_mark
from deltadewa.portfolio.history import CloseReason, FillCorrection
from deltadewa.state import ConfirmationRequiredError

from .test_state_history import _history, _load, _order

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.portfolio.book_record import LegRecord
    from deltadewa.portfolio.history import Fill
    from deltadewa.state import ProgramState


@pytest.fixture
def state(tmp_path: Path) -> ProgramState:
    return _load(tmp_path)


def _opened(state: ProgramState) -> tuple[LegRecord, Fill]:
    lot = state.open_position(_order(10))
    (fill,) = _history(state).load().fills
    return lot, fill


def _as(fill: Fill, **changes: Any) -> FillCorrection:
    """Return the correction that repeats *fill* but for *changes*."""
    fields: dict[str, Any] = {
        "trade_date": fill.trade_date,
        "price_per_share": fill.price_per_share,
        "fees": fill.fees,
        "reason": fill.reason,
        "note": fill.note,
    }
    fields.update(changes)
    return FillCorrection(**fields)


def _records(state: ProgramState) -> int:
    return len(_history(state).load().recorded_fills)


class TestPriceFeesAndDate:
    def test_the_correction_supersedes_and_is_what_is_read(
        self,
        state: ProgramState,
    ) -> None:
        _lot, wrong = _opened(state)

        fixed = state.correct_fill(
            wrong.event_id,
            _as(wrong, price_per_share=55.0, fees=7.0),
            confirm=True,
        )

        history = _history(state).load()
        assert history.fills == (fixed,)
        assert history.recorded_fills == (wrong, fixed)
        assert fixed.supersedes == wrong.event_id
        assert history.booked_at(fixed) == wrong.recorded_at
        old_row, new_row = reversed(build_book_change_log(history).rows)
        assert old_row.superseded
        assert new_row.correction

    def test_the_held_lot_takes_the_premium_and_date(
        self,
        state: ProgramState,
    ) -> None:
        lot, wrong = _opened(state)
        earlier = wrong.trade_date - timedelta(days=2)

        state.correct_fill(
            wrong.event_id,
            _as(wrong, price_per_share=55.0, trade_date=earlier),
            confirm=True,
        )

        held = state.record.leg(lot.position_id)
        assert held.entry_premium == pytest.approx(55.0)
        assert held.entry_date is not None
        assert held.entry_date.date() == earlier
        assert held.entry_spot == lot.entry_spot

    def test_a_close_can_be_corrected_after_the_lot_is_gone(
        self,
        state: ProgramState,
    ) -> None:
        lot, _opening = _opened(state)
        state.close_position(
            lot.position_id,
            contracts=10,
            price_per_share=40.0,
            fees=1.0,
            reason=CloseReason.ROUTINE,
            confirm=True,
        )
        sold = _history(state).load().fills[-1]

        fixed = state.correct_fill(
            sold.event_id,
            _as(sold, reason=CloseReason.MONETIZATION),
            confirm=True,
        )

        assert fixed.reason is CloseReason.MONETIZATION
        assert state.record.legs == ()
        assert reconcile_book(_history(state).load(), state.record.legs) == ()

    def test_a_correction_can_be_corrected(
        self,
        state: ProgramState,
    ) -> None:
        _lot, wrong = _opened(state)
        second = state.correct_fill(
            wrong.event_id,
            _as(wrong, fees=1.0),
            confirm=True,
        )
        third = state.correct_fill(
            second.event_id,
            _as(second, fees=2.0),
            confirm=True,
        )

        assert _history(state).load().fills == (third,)


class TestTheContract:
    def test_strike_expiry_and_quantity_before_any_mark(
        self,
        state: ProgramState,
    ) -> None:
        lot, wrong = _opened(state)
        expiry = wrong.terms.expiry + timedelta(days=28)

        state.correct_fill(
            wrong.event_id,
            _as(wrong, strike=4200.0, expiry=expiry, quantity=12),
            confirm=True,
        )

        held = state.record.leg(lot.position_id)
        assert (held.strike_price, held.expiry, held.quantity) == (
            4200.0,
            expiry,
            12,
        )
        assert reconcile_book(_history(state).load(), state.record.legs) == ()

    def test_still_open_to_fix_after_a_structure_grouping(
        self,
        state: ProgramState,
    ) -> None:
        lot, wrong = _opened(state)
        other = state.open_position(_order(-10, strike_price=3800.0))
        state.group_structure(
            [lot.position_id, other.position_id],
            "tranche-a",
            confirm=True,
        )

        state.correct_fill(
            wrong.event_id,
            _as(wrong, strike=4200.0),
            confirm=True,
        )

        held = state.record.leg(lot.position_id)
        assert held.strike_price == pytest.approx(4200.0)
        assert held.structure_id == "tranche-a"

    def test_refused_once_a_mark_was_taken(self, state: ProgramState) -> None:
        _lot, wrong = _opened(state)
        assert take_mark(state, written_by="test", opening=True).written
        before = state.record

        with pytest.raises(ValueError, match="a weekly mark"):
            state.correct_fill(
                wrong.event_id,
                _as(wrong, strike=4200.0),
                confirm=True,
            )

        assert state.record == before
        assert _records(state) == 1

    def test_price_can_still_be_corrected_after_a_mark(
        self,
        state: ProgramState,
    ) -> None:
        _lot, wrong = _opened(state)
        assert take_mark(state, written_by="test", opening=True).written

        state.correct_fill(
            wrong.event_id,
            _as(wrong, price_per_share=55.0),
            confirm=True,
        )

        assert _records(state) == 2

    def test_refused_after_a_later_trade(self, state: ProgramState) -> None:
        lot, wrong = _opened(state)
        state.close_position(
            lot.position_id,
            contracts=4,
            price_per_share=40.0,
            fees=1.0,
            reason=CloseReason.ROUTINE,
            confirm=True,
        )

        with pytest.raises(ValueError, match="a later trade"):
            state.correct_fill(
                wrong.event_id,
                _as(wrong, quantity=12),
                confirm=True,
            )

    def test_refused_for_a_removed_lot(self, state: ProgramState) -> None:
        _lot, wrong = _opened(state)
        state.remove_position(0, confirm=True)

        with pytest.raises(ValueError, match="no longer in the book"):
            state.correct_fill(
                wrong.event_id,
                _as(wrong, strike=4200.0),
                confirm=True,
            )


class TestRefusals:
    def test_confirm_is_required(self, state: ProgramState) -> None:
        _lot, wrong = _opened(state)
        with pytest.raises(ConfirmationRequiredError):
            state.correct_fill(wrong.event_id, _as(wrong, fees=1.0))

    @pytest.mark.parametrize(
        ("changes", "why"),
        [
            ({}, "nothing would change"),
            ({"days": 3}, "in the future"),
            ({"days": 800}, "in the future"),
        ],
    )
    def test_nothing_is_written(
        self,
        state: ProgramState,
        changes: dict[str, int],
        why: str,
    ) -> None:
        _lot, wrong = _opened(state)
        correction = (
            _as(wrong)
            if not changes
            else _as(
                wrong,
                trade_date=wrong.trade_date + timedelta(changes["days"]),
            )
        )

        with pytest.raises(ValueError, match=why):
            state.correct_fill(wrong.event_id, correction, confirm=True)

        assert _records(state) == 1

    def test_a_superseded_fill_cannot_be_corrected_again(
        self,
        state: ProgramState,
    ) -> None:
        _lot, wrong = _opened(state)
        state.correct_fill(wrong.event_id, _as(wrong, fees=1.0), confirm=True)

        with pytest.raises(ValueError, match="no longer in force"):
            state.correct_fill(
                wrong.event_id,
                _as(wrong, fees=2.0),
                confirm=True,
            )

    def test_a_close_cannot_predate_its_open(
        self,
        state: ProgramState,
    ) -> None:
        lot, opening = _opened(state)
        state.close_position(
            lot.position_id,
            contracts=4,
            price_per_share=40.0,
            fees=1.0,
            reason=CloseReason.ROUTINE,
            confirm=True,
        )
        sold = _history(state).load().fills[-1]

        with pytest.raises(ValueError, match="the lot was opened on"):
            state.correct_fill(
                sold.event_id,
                _as(sold, trade_date=opening.trade_date - timedelta(days=1)),
                confirm=True,
            )

    def test_a_journal_failure_leaves_the_lot_as_it_was(
        self,
        state: ProgramState,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _lot, wrong = _opened(state)
        before = state.record

        def _disk_full(*_args: object, **_kwargs: object) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(_history(state), "append_events", _disk_full)

        with pytest.raises(OSError, match="disk full"):
            state.correct_fill(
                wrong.event_id,
                _as(wrong, price_per_share=55.0),
                confirm=True,
            )

        assert state.record == before


class TestTheForm:
    def _raw(self, fill: Fill, **overrides: Any) -> dict[str, Any]:
        raw: dict[str, Any] = {
            "event_id": fill.event_id,
            "date": fill.trade_date.isoformat(),
            "price": fill.price_per_share,
            "fees": fill.fees,
            "note": "",
        }
        raw.update(overrides)
        return raw

    def test_the_review_says_was_and_now_with_the_cash(
        self,
        state: ProgramState,
    ) -> None:
        _lot, wrong = _opened(state)
        entry = ce.parse_correction(
            self._raw(wrong, price=55.0),
            today=te.program_today(state),
        )

        review = ce.review_correction(entry, state)

        assert "shown as superseded" in review.summary
        assert "Price per share: $50.00 → $55.00" in review.lines
        assert any(line.startswith("Cash: ") for line in review.lines)
        assert review.warnings == ()
        assert _records(state) == 1

    def test_a_blank_fee_is_refused_not_zeroed(
        self,
        state: ProgramState,
    ) -> None:
        _lot, wrong = _opened(state)
        with pytest.raises(te.TradeEntryError, match="Fees is required"):
            ce.parse_correction(
                self._raw(wrong, fees=None),
                today=te.program_today(state),
            )

    def test_a_refusal_from_the_rules_reaches_the_form(
        self,
        state: ProgramState,
    ) -> None:
        _lot, wrong = _opened(state)
        entry = ce.parse_correction(
            self._raw(wrong),
            today=te.program_today(state),
        )

        with pytest.raises(te.TradeEntryError, match="nothing would change"):
            ce.review_correction(entry, state)

    def test_the_contract_is_offered_only_while_it_can_be_fixed(
        self,
        state: ProgramState,
    ) -> None:
        _lot, wrong = _opened(state)
        before = ce.correction_form(state, wrong.event_id)
        assert before.contract_refusal is None

        assert take_mark(state, written_by="test", opening=True).written

        refusal = ce.correction_form(state, wrong.event_id).contract_refusal
        assert refusal is not None
        assert "weekly mark" in refusal

    def test_a_trade_only_the_opening_mark_holds_changes_no_period(
        self,
        state: ProgramState,
    ) -> None:
        """One mark is no period, so there is nothing to warn about."""
        _lot, wrong = _opened(state)
        assert take_mark(state, written_by="test", opening=True).written
        entry = ce.parse_correction(
            self._raw(wrong, price=55.0),
            today=te.program_today(state),
        )

        assert ce.review_correction(entry, state).warnings == ()

    def test_the_list_holds_only_fills_in_force(
        self,
        state: ProgramState,
    ) -> None:
        _lot, wrong = _opened(state)
        fixed = state.correct_fill(
            wrong.event_id,
            replace(_as(wrong), fees=1.0),
            confirm=True,
        )

        options = ce.fill_options(_history(state).load())

        assert [o["value"] for o in options] == [fixed.event_id]
