"""``ProgramState.record_review`` and the file it appends to (9c.6, B7)."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.pricing_resolution import OverrideKind
from deltadewa.app.review_entry import clearing_line
from deltadewa.clock import program_now
from deltadewa.history_store import HistoryCorruptError, HistoryStore
from deltadewa.portfolio.decisions import (
    BreachChoice,
    BreachDirection,
    DecisionDraft,
    ReviewRecord,
    ReviewSubmission,
)
from deltadewa.state import ConfirmationRequiredError
from tests.feed_fixtures import DIVIDEND
from tests.review_helpers import review_state

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.state import ProgramState


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))


@pytest.fixture
def state(tmp_path: Path) -> ProgramState:
    return review_state(tmp_path)


def _draft(**changes: object) -> DecisionDraft:
    draft = DecisionDraft(
        metric="Vega sufficiency",
        direction=BreachDirection.BELOW,
        choice=BreachChoice.ACCEPT,
        reason="an invented reason",
        revisit_if="something invented",
        act_by=None,
        band=(1.5, 4.0),
        reading=1.0,
    )
    return replace(draft, **changes)  # type: ignore[arg-type]


def _submission(**changes: object) -> ReviewSubmission:
    submission = ReviewSubmission(dividend_yield=DIVIDEND)
    return replace(submission, **changes)  # type: ignore[arg-type]


def _store(state: ProgramState) -> HistoryStore:
    assert state.history is not None
    return state.history


class TestConfirm:
    def test_nothing_is_written_without_it(self, state: ProgramState) -> None:
        with pytest.raises(ConfirmationRequiredError):
            state.record_review(_submission())

        assert not _store(state).decisions_path.exists()

    def test_one_confirm_records_everything(
        self,
        state: ProgramState,
    ) -> None:
        state.set_input_override(
            OverrideKind.SPOT, 5000.0, confirm=True, reason="the close is wrong"
        )

        record = state.record_review(
            _submission(
                dividend_yield=0.02,
                keep_overrides=frozenset({"book.spot"}),
                decisions=(_draft(),),
            ),
            confirm=True,
        )

        log = _store(state).load_reviews()
        (decision,) = log.decisions
        assert log.reviews == (record,)
        assert record.decision_ids == (decision.decision_id,)
        assert (record.dividend_before, record.dividend_after) == (
            DIVIDEND,
            0.02,
        )
        assert state.record.dividend_yield.value == pytest.approx(0.02)
        assert state.record.spot_override is not None
        assert state.record.spot_override.reviewed_at == record.reviewed_at
        assert state.dirty is False

    def test_the_review_date_is_interval_plus_grace(
        self,
        state: ProgramState,
    ) -> None:
        record = state.record_review(
            _submission(decisions=(_draft(),)),
            confirm=True,
        )

        (decision,) = _store(state).load_reviews().decisions
        assert decision.review_by == record.reviewed_at.date() + timedelta(
            days=91 + 14,
        )

    def test_a_second_decision_supersedes_the_first(
        self,
        state: ProgramState,
    ) -> None:
        for _ in range(2):
            state.record_review(
                _submission(decisions=(_draft(),)),
                confirm=True,
            )

        first, second = _store(state).load_reviews().decisions
        assert second.supersedes == first.decision_id

    def test_a_cleared_override_is_removed(self, state: ProgramState) -> None:
        state.set_input_override(
            OverrideKind.SPOT, 5000.0, confirm=True, reason="the close is wrong"
        )

        state.record_review(
            _submission(clear_overrides=frozenset({"book.spot"})),
            confirm=True,
        )

        assert state.record.spot_override is None


class TestRefusals:
    def test_an_override_the_review_did_not_name(
        self,
        state: ProgramState,
    ) -> None:
        state.set_input_override(
            OverrideKind.SPOT, 5000.0, confirm=True, reason="the close is wrong"
        )

        with pytest.raises(ValueError, match="overrides have changed"):
            state.record_review(_submission(), confirm=True)

        assert state.record.spot_override is not None
        assert not _store(state).decisions_path.exists()

    def test_an_act_by_date_in_the_past(self, state: ProgramState) -> None:
        yesterday = program_now().date() - timedelta(days=1)

        with pytest.raises(ValueError, match="past"):
            state.record_review(
                _submission(
                    decisions=(
                        _draft(choice=BreachChoice.ACT, act_by=yesterday),
                    ),
                ),
                confirm=True,
            )

        assert not _store(state).decisions_path.exists()

    def test_a_blank_reason(self, state: ProgramState) -> None:
        before = state.record

        with pytest.raises(ValueError, match="reason"):
            state.record_review(
                _submission(decisions=(_draft(reason=" "),)),
                confirm=True,
            )

        assert state.record == before


class TestAFailedJournalWrite:
    def test_the_book_is_put_back(
        self,
        state: ProgramState,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        before = state.record

        def _fail(*_args: object) -> None:
            msg = "disk full"
            raise OSError(msg)

        monkeypatch.setattr(HistoryStore, "append_review", _fail)

        with pytest.raises(OSError, match="disk full"):
            state.record_review(
                _submission(dividend_yield=0.02),
                confirm=True,
            )

        assert state.record == before
        assert state.portfolio.dividend_yield == pytest.approx(DIVIDEND)


class TestTheFile:
    def _review(self, number: int) -> ReviewRecord:
        return ReviewRecord(
            review_id=f"review-{number}",
            reviewed_at=program_now(),
            written_by="test",
            dividend_before=DIVIDEND,
            dividend_after=DIVIDEND,
        )

    def test_concurrent_appends_all_land_whole(self, tmp_path: Path) -> None:
        store = HistoryStore(tmp_path)
        writers = [
            threading.Thread(
                target=store.append_review,
                args=(self._review(n),),
            )
            for n in range(12)
        ]
        for writer in writers:
            writer.start()
        for writer in writers:
            writer.join()

        assert len(store.load_reviews().reviews) == 12

    def test_a_line_from_another_version_is_refused(
        self,
        tmp_path: Path,
    ) -> None:
        store = HistoryStore(tmp_path)
        store.append_review(self._review(1))
        line = json.loads(store.decisions_path.read_text())
        store.decisions_path.write_text(
            json.dumps({**line, "schema": 99}) + "\n",
        )

        with pytest.raises(HistoryCorruptError, match="schema"):
            store.load_reviews()


class TestThePricingBeforeConfirm:
    """Confirm shows what clearing an override does; it keeps nothing."""

    def _overridden(self, state: ProgramState) -> ReviewSubmission:
        state.set_input_override(
            OverrideKind.SPOT,
            2500.0,
            confirm=True,
            reason="an invented reason",
        )
        return _submission(clear_overrides=frozenset({"book.spot"}))

    def test_the_shadow_is_priced_on_the_feed_and_nothing_is_kept(
        self,
        state: ProgramState,
    ) -> None:
        submission = self._overridden(state)
        held = state.portfolio
        spot_with_override = held.spot_price

        shadow = state.priced_after_review(submission)

        assert shadow is not None
        assert shadow.spot_price != pytest.approx(spot_with_override)
        assert state.portfolio is held
        assert state.record.spot_override is not None
        assert state.history is not None
        assert not state.history.decisions_path.exists()

    def test_the_line_gives_both_readings_before_confirm(
        self,
        state: ProgramState,
    ) -> None:
        submission = self._overridden(state)
        ips = state.ips_config
        assert ips is not None

        said = clearing_line(
            state.portfolio,
            state.priced_after_review(submission),
            ips,
        )

        assert said.startswith(
            "Clearing the override reprices the book: carry "
        )
        assert " to " in said
        assert " Convexity " in said

    def test_with_nothing_to_price_it_the_line_says_unpriced(
        self,
        state: ProgramState,
    ) -> None:
        ips = state.ips_config
        assert ips is not None

        said = clearing_line(state.portfolio, None, ips)

        assert said == (
            "Clearing the override leaves the book unpriced: the feed cannot "
            "price what it stands in for."
        )
