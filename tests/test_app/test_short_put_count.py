"""A short put under the book's convexity shortfall asks nothing (9e.6).

The shortfall is the book's, decided once (``ON_BREACH``); since 9e.6 it is no
leg's verdict. A standalone short put has no roll recommendation, so the note
"Roll plan: short put — no standalone roll recommendation" travels only with
a verdict that reads as an instruction. These pins read the three surfaces
that count or flag such a leg (the `/design` status panel's question, the
`/monitor` row, the digest's roll table) on an invented book, so the count
cannot drift from the grade.

The book is invented: a long put and a standalone short put, both far from
their roll window and entered at today's spot, with crash convexity pinned
below the band's floor.
"""

from __future__ import annotations

import pytest

from deltadewa.analysis.roll_planner import unplanned_note
from deltadewa.analysis.roll_status import RollVerdict, evaluate_roll_status
from deltadewa.app.pages import monitor
from deltadewa.app.pages.design.planning import roll_status
from deltadewa.reporting.weekly_report import _roll_leg_rows
from tests.queue_helpers import NO_QUEUE

from ..test_analysis.test_roll_by import (
    _BELOW_BAND,
    _ENTRY,
    _convexity,
    _ips,
    _put,
)
from ..test_analysis.test_roll_by import _book as _book_of
from .test_roll_action_surfaces_agree import _all_text

_NOTE = "no standalone roll recommendation"


def _legs(*, short_days: int) -> tuple[object, ...]:
    """A quiet long put and a standalone short put (quantity -5)."""
    return (
        _put(days=400, spot=_ENTRY, strike=5_300.0),
        _put(days=short_days, spot=_ENTRY, strike=5_000.0, quantity=-5),
    )


class TestAShortPutUnderAShortfallOnly:
    """Nothing but the convexity shortfall: no leg is asking."""

    @pytest.fixture
    def records(self, monkeypatch: pytest.MonkeyPatch) -> list:
        _convexity(monkeypatch, _BELOW_BAND)
        return evaluate_roll_status(
            _book_of(*_legs(short_days=400)),
            _ips(),
        )

    def test_neither_leg_is_graded_for_it(self, records: list) -> None:
        assert {r.verdict for r in records} == {RollVerdict.HOLD}
        assert {r.convexity_trigger.verdict for r in records} == {
            RollVerdict.ROLL,
        }

    def test_the_short_put_carries_no_note(self, records: list) -> None:
        assert [unplanned_note(r, records) for r in records] == [None, None]

    def test_the_design_question_counts_no_leg_asking(
        self,
        records: list,
    ) -> None:
        answer = roll_status._roll_answer(
            records,
            _ips().triggers,
            NO_QUEUE,
        )

        assert answer.startswith("None of the 2 priced legs.")

    def test_the_monitor_row_says_nothing_of_the_plan(
        self,
        records: list,
    ) -> None:
        triggers = _ips().triggers
        short = next(r for r in records if r.position.quantity < 0)

        row = _all_text(
            monitor._decision_row(
                short,
                triggers,
                unplanned=unplanned_note(short, records),
            ),
        )

        assert _NOTE not in row

    def test_the_digest_roll_table_says_nothing_of_the_plan(
        self,
        records: list,
    ) -> None:
        rows = _roll_leg_rows(records, _ips().triggers)

        assert all(_NOTE not in row.reason for row in rows)


class TestAShortPutGradedOnItsOwnTimeIsStillCounted:
    """The same book, the short put inside its roll window: still flagged."""

    @pytest.fixture
    def records(self, monkeypatch: pytest.MonkeyPatch) -> list:
        _convexity(monkeypatch, _BELOW_BAND)
        return evaluate_roll_status(
            _book_of(*_legs(short_days=100)),
            _ips(),
        )

    def test_it_is_graded_on_time_and_carries_the_note(
        self,
        records: list,
    ) -> None:
        short = next(r for r in records if r.position.quantity < 0)

        assert short.verdict is RollVerdict.ROLL
        assert short.time_trigger.verdict is RollVerdict.ROLL
        note = unplanned_note(short, records)
        assert note is not None
        assert _NOTE in note

    def test_the_design_question_counts_it(self, records: list) -> None:
        answer = roll_status._roll_answer(
            records,
            _ips().triggers,
            NO_QUEUE,
        )

        assert answer.startswith("1 of 2 priced legs.")

    def test_the_digest_roll_table_says_it(self, records: list) -> None:
        rows = _roll_leg_rows(records, _ips().triggers)

        assert [_NOTE in row.reason for row in rows] == [False, True]
