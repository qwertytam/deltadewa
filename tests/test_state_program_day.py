"""A process that outlives midnight in the program's zone prices on the new day.

Before #578 the queue judged expiry on the program's day while the roll
records, the Roll plan and the Decisions list read the date the process
started on, so between midnight and the nightly restart a lot expiring that
day read SETTLE in one place and ROLL NOW in another. Invented book: one
long put, expiring on the second day of the run.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.crash_repricing import is_expired
from deltadewa.constants import ExerciseStyle, OptionType
from tests.state_helpers import flat_state_class

if TYPE_CHECKING:
    from pathlib import Path

_DAY_ONE = datetime(2027, 3, 8, tzinfo=UTC)
_DAY_TWO = _DAY_ONE + timedelta(days=1)


def _load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, day: datetime):
    monkeypatch.setattr(
        "deltadewa.state.program_trading_date", lambda *_a, **_k: day
    )
    state = flat_state_class().load(
        tmp_path,
        ips_path=tmp_path / "missing_ips.yaml",
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    state.add_position(
        strike_price=90.0,
        maturity_date=_DAY_TWO,
        quantity=5,
        option_type=OptionType.PUT,
    )
    return state


class TestAProcessThatOutlivesMidnight:
    def test_a_lot_expiring_tomorrow_is_live_today(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state = _load(tmp_path, monkeypatch, _DAY_ONE)

        (position,) = state.portfolio.positions
        assert state.valuation_date == _DAY_ONE
        assert not is_expired(position, valuation_date=state.valuation_date)

    def test_after_midnight_it_is_expired_everywhere_at_once(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state = _load(tmp_path, monkeypatch, _DAY_ONE)
        monkeypatch.setattr(
            "deltadewa.state.program_trading_date",
            lambda *_a, **_k: _DAY_TWO,
        )

        assert state.valuation_date == _DAY_TWO
        # The book's own date moved with it, so every reader of the priced
        # book reads the lot as the queue does: reached expiry.
        assert state.portfolio.valuation_date == _DAY_TWO
        (position,) = state.portfolio.positions
        assert is_expired(
            position, valuation_date=state.portfolio.valuation_date
        )

    def test_the_date_moves_and_no_price_is_read_again(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state = _load(tmp_path, monkeypatch, _DAY_ONE)
        feed_before = state.feed
        monkeypatch.setattr(
            "deltadewa.state.program_trading_date",
            lambda *_a, **_k: _DAY_TWO,
        )

        assert state.valuation_date == _DAY_TWO
        assert state.feed is feed_before
