"""Grouping held lots into a structure, and undoing it (#565).

A spread already held can be tagged so it rolls as one. The points that
matter: no cash moves, no lot's identity or entry data changes, the history
records a ``GROUP`` edit per lot, and that edit is **not** a break, so the
period it falls in still reconciles.

Every strike, price and date here is an invented figure.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.book_changes import build_book_change_log
from deltadewa.analysis.realized_carry import realized_carry, reconcile_book
from deltadewa.app import trade_entry as te
from deltadewa.history_cli import take_mark
from deltadewa.portfolio.history import EditKind
from deltadewa.state import ConfirmationRequiredError

from .test_state_history import _history, _load, _order

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.portfolio.book_record import LegRecord
    from deltadewa.state import ProgramState

_TAG = "tranche-a"


@pytest.fixture
def state(tmp_path: Path) -> ProgramState:
    return _load(tmp_path)


def _pair(state: ProgramState) -> tuple[LegRecord, LegRecord]:
    long_leg = state.open_position(_order(10))
    short_leg = state.open_position(
        _order(-10, strike_price=3800.0, price_per_share=20.0),
    )
    return long_leg, short_leg


def _ids(*legs: LegRecord) -> list[str]:
    return [leg.position_id for leg in legs]


class TestGrouping:
    def test_only_the_tag_changes(self, state: ProgramState) -> None:
        long_leg, short_leg = _pair(state)

        state.group_structure(
            _ids(long_leg, short_leg),
            f"  {_TAG}  ",
            confirm=True,
        )

        assert state.record.legs == (
            replace(long_leg, structure_id=_TAG),
            replace(short_leg, structure_id=_TAG),
        )

    def test_one_group_edit_per_lot_and_no_fill(
        self,
        state: ProgramState,
    ) -> None:
        long_leg, short_leg = _pair(state)
        fills = _history(state).load().recorded_fills

        state.group_structure(_ids(long_leg, short_leg), _TAG, confirm=True)

        history = _history(state).load()
        assert history.recorded_fills == fills
        assert [e.kind for e in history.edits] == [EditKind.GROUP] * 2
        first = history.edits[0]
        assert first.position_id == long_leg.position_id
        assert first.before == first.after
        assert first.quantity_before == first.quantity_after == 10
        assert _TAG in first.detail
        assert "no cash moved" in first.detail

    def test_it_is_saved_and_survives_a_reload(
        self,
        state: ProgramState,
        tmp_path: Path,
    ) -> None:
        state.group_structure(_ids(*_pair(state)), _TAG, confirm=True)

        reloaded = _load(tmp_path)

        assert {leg.structure_id for leg in reloaded.record.legs} == {_TAG}

    def test_the_period_still_reconciles(self, state: ProgramState) -> None:
        long_leg, short_leg = _pair(state)
        assert take_mark(state, written_by="test", opening=True).written
        state.group_structure(_ids(long_leg, short_leg), _TAG, confirm=True)
        history = _history(state).load()
        start = history.marks[0]
        end = replace(
            start,
            mark_date=start.mark_date + timedelta(days=7),
            marked_at=start.marked_at + timedelta(days=7),
            is_opening=False,
        )
        two = replace(history, marks=(start, end))

        carry = realized_carry(two, start=start, end=end)

        assert carry.breaks == ()
        assert reconcile_book(two, state.record.legs) == ()

    def test_the_book_changes_log_lists_it(self, state: ProgramState) -> None:
        state.group_structure(_ids(*_pair(state)), _TAG, confirm=True)

        newest = build_book_change_log(_history(state).load()).rows[0]

        assert (newest.kind, newest.is_fill, newest.cash) == (
            "GROUP",
            False,
            None,
        )

    def test_ungroup_is_the_undo(self, state: ProgramState) -> None:
        long_leg, short_leg = _pair(state)
        state.group_structure(_ids(long_leg, short_leg), _TAG, confirm=True)

        state.ungroup_structure(_TAG, confirm=True)

        assert state.record.legs == (long_leg, short_leg)
        assert [e.kind for e in _history(state).load().edits] == [
            EditKind.GROUP,
        ] * 4


class TestGroupingRefusals:
    @pytest.mark.parametrize(
        ("picked", "tag", "why"),
        [
            ((0,), _TAG, "at least two"),
            ((0, 0), _TAG, "named twice"),
            ((0, 1), "   ", "needs a tag"),
            ((0, 2), _TAG, "ungroup it first"),
            ((0, 1), "taken", "already in use"),
        ],
    )
    def test_nothing_changes(
        self,
        state: ProgramState,
        picked: tuple[int, ...],
        tag: str,
        why: str,
    ) -> None:
        lots = [
            *_pair(state),
            state.open_position(_order(5, structure_id="taken")),
        ]
        before = state.record
        records = len(tuple(_history(state).load().records()))

        with pytest.raises(ValueError, match=why):
            state.group_structure(
                [lots[i].position_id for i in picked],
                tag,
                confirm=True,
            )

        assert state.record == before
        assert len(tuple(_history(state).load().records())) == records

    def test_both_need_a_confirm(self, state: ProgramState) -> None:
        lots = _ids(*_pair(state))
        with pytest.raises(ConfirmationRequiredError):
            state.group_structure(lots, _TAG)
        with pytest.raises(ConfirmationRequiredError):
            state.ungroup_structure(_TAG)

    def test_an_unknown_tag_cannot_be_ungrouped(
        self,
        state: ProgramState,
    ) -> None:
        with pytest.raises(ValueError, match="no lot is in structure"):
            state.ungroup_structure(_TAG, confirm=True)

    def test_a_journal_failure_leaves_the_lots_untagged(
        self,
        state: ProgramState,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        lots = _ids(*_pair(state))

        def _disk_full(*_args: object, **_kwargs: object) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(_history(state), "append_events", _disk_full)

        with pytest.raises(OSError, match="disk full"):
            state.group_structure(lots, _TAG, confirm=True)

        assert {leg.structure_id for leg in state.record.legs} == {None}


class TestTheForm:
    def test_the_roll_form_then_offers_one_structure(
        self,
        state: ProgramState,
    ) -> None:
        lots = _ids(*_pair(state))
        assert len(te.structure_options(state.record.legs)) == 2

        te.record_group(
            te.parse_group({"selected": lots, "tag": _TAG}),
            state,
        )

        (option,) = te.structure_options(state.record.legs)
        assert option["label"].startswith(f"{_TAG}: ")

    @pytest.mark.parametrize(
        ("raw", "why"),
        [
            ({"selected": ["a"], "tag": _TAG}, "at least two"),
            ({"selected": ["a", "b"], "tag": " "}, "tag is required"),
        ],
    )
    def test_an_incomplete_form_is_refused(
        self,
        raw: dict[str, object],
        why: str,
    ) -> None:
        with pytest.raises(te.TradeEntryError, match=why):
            te.parse_group(raw)

    def test_the_review_warns_when_no_long_put_is_picked(
        self,
        state: ProgramState,
    ) -> None:
        lots = [
            state.open_position(_order(-5, price_per_share=20.0)),
            state.open_position(
                _order(-5, strike_price=3800.0, price_per_share=10.0),
            ),
        ]
        entry = te.parse_group({"selected": _ids(*lots), "tag": _TAG})

        review = te.review_group(entry, state.record.legs)

        assert any("No long put" in warning for warning in review.warnings)

    def test_ungroup_needs_exactly_one_whole_structure(
        self,
        state: ProgramState,
    ) -> None:
        long_leg, short_leg = _pair(state)
        other = state.open_position(_order(5))
        state.group_structure(_ids(long_leg, short_leg), _TAG, confirm=True)

        for picked, why in (
            (_ids(long_leg), "every lot"),
            (_ids(long_leg, short_leg, other), "no others"),
            (_ids(other), "no others"),
        ):
            entry = te.parse_ungroup({"selected": picked})
            with pytest.raises(te.TradeEntryError, match=why):
                te.review_ungroup(entry, state.record.legs)
