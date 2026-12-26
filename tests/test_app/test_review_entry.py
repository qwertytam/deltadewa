"""The quarterly review's form logic, with plain values (9c.6, B7).

The book and the chain are invented.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from deltadewa.analysis.market_environment import assess_market_environment
from deltadewa.analysis.pricing_resolution import OverrideKind
from deltadewa.analysis.queue_items import QueueUnavailable
from deltadewa.analysis.roll_planner import NextRoll
from deltadewa.app.pages.design.review_form import (
    _CHOICE_HELP,
    _YIELD_SOURCE,
    _next_roll_help,
)
from deltadewa.app.review_entry import (
    KEEP,
    LATER,
    ReviewEntryError,
    ReviewView,
    build_review_view,
    parse_review,
)
from deltadewa.clock import program_now
from deltadewa.formatters.values import format_date
from deltadewa.reporting.page_readings import PageReadings
from deltadewa.reporting.queue_inputs import assemble_queue
from tests.feed_fixtures import DIVIDEND, make_provider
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


def _empty_view() -> ReviewView:
    return ReviewView(
        title="",
        dividend_pct="",
        dividend_words="",
        overrides=(),
        breaches=(),
    )


def _today() -> date:
    return program_now().date()


def _view(state: ProgramState) -> ReviewView:
    return build_review_view(state.record, _queue(state))


def _queue(state: ProgramState) -> Any:
    ips = state.ips_config
    assert ips is not None
    return assemble_queue(
        PageReadings(
            state,
            ips,
            market_env=lambda: assess_market_environment(
                make_provider(),
                ips.market_environment,
            ),
            as_of=_today(),
            now=program_now(ips.program.timezone),
        ),
        history=(),
    )


def _raw(view: ReviewView, **breach: str) -> dict[str, Any]:
    entry = {
        "choice": LATER,
        "reason": "",
        "revisit": "",
        "act_by": "",
        **breach,
    }
    return {
        "dividend": view.dividend_pct,
        "overrides": {o.key: KEEP for o in view.overrides},
        "breaches": {b.metric: dict(entry) for b in view.breaches},
    }


def _parse(view: ReviewView, raw: dict[str, Any]) -> Any:
    return parse_review(raw, view, current_yield=DIVIDEND, today=_today())


class TestTheView:
    def test_it_lists_the_breaches_that_ask(
        self,
        state: ProgramState,
    ) -> None:
        view = _view(state)

        assert view.breaches, "the invented book must breach something"
        assert all(b.standing.needs_decision for b in view.breaches)
        assert view.title == "Quarterly review (no review recorded yet)"

    def test_it_says_which_roll_at_the_next_roll_means(
        self,
        state: ProgramState,
    ) -> None:
        view = _view(state)

        # A clause for a dated roll or one due now; empty with none scheduled.
        assert not view.next_roll or (
            view.next_roll.startswith(" (") and view.next_roll.endswith(")")
        )

    def test_with_no_roll_scheduled_the_form_says_so(self) -> None:
        # A non-empty "(no roll is scheduled yet)" once passed this check.
        view = replace(_empty_view(), next_roll="")

        (text,) = [
            p.children for p in _next_roll_help(view) if hasattr(p, "children")
        ]

        assert "No roll is scheduled" in text
        assert "your own act-by date" in text

    def test_with_a_roll_scheduled_the_form_names_it(self) -> None:
        view = replace(
            _empty_view(),
            next_roll=" (an invented leg, now)",
            next_roll_due_now=True,
        )

        (text,) = [p.children for p in _next_roll_help(view)]

        assert "The next roll (an invented leg, now)" in text
        assert "give an act-by date from today" in text

    @pytest.mark.parametrize(
        ("due_now", "by", "expected"),
        [
            (True, None, True),
            (False, None, True),
            (False, date(2027, 4, 1), False),
        ],
    )
    def test_the_view_reads_whether_the_roll_is_now_from_the_queue(
        self,
        state: ProgramState,
        due_now: bool,
        by: date | None,
        expected: bool,
    ) -> None:
        """A roll due now, or with no date, is now: said from the queue."""
        queue = _queue(state)
        roll = NextRoll(legs=(), opens=None, by=by, due_now=due_now)

        view = build_review_view(state.record, replace(queue, next_roll=roll))

        assert view.next_roll_due_now is expected

    def test_no_queue_means_no_form(self, state: ProgramState) -> None:
        with pytest.raises(ReviewEntryError, match="could not be built"):
            build_review_view(state.record, QueueUnavailable("RuntimeError"))


class TestParsing:
    def test_an_untouched_yield_is_confirmed_exactly(
        self,
        state: ProgramState,
    ) -> None:
        view = _view(state)

        submission, lines = _parse(view, _raw(view))

        assert submission.dividend_yield == DIVIDEND
        assert submission.decisions == ()
        assert lines[0].startswith("Dividend yield: confirm")

    def test_the_yield_says_where_to_check_it(self) -> None:
        """#558: the form names the published figure to compare with."""
        assert "S&P Dow Jones Indices publishes" in _YIELD_SOURCE
        assert "spglobal.com/spdji" in _YIELD_SOURCE

    @pytest.mark.parametrize("typed", ["", "a lot", "25", "-1", "nan"])
    def test_an_unreadable_yield(
        self,
        state: ProgramState,
        typed: str,
    ) -> None:
        view = _view(state)

        with pytest.raises(ReviewEntryError, match="dividend yield"):
            _parse(view, {**_raw(view), "dividend": typed})

    def test_a_breach_left_unchosen_is_refused(
        self,
        state: ProgramState,
    ) -> None:
        view = _view(state)

        with pytest.raises(ReviewEntryError, match="choose what to do"):
            _parse(view, _raw(view, choice=""))

    @pytest.mark.parametrize("missing", ["reason", "revisit"])
    def test_a_choice_needs_its_words(
        self,
        state: ProgramState,
        missing: str,
    ) -> None:
        view = _view(state)
        words = {"reason": "why", "revisit": "if", missing: ""}

        with pytest.raises(ReviewEntryError):
            _parse(view, _raw(view, choice="ACCEPT", **words))

    @pytest.mark.parametrize("act_by", ["", "next week", "2001-01-01"])
    def test_act_needs_a_date_still_to_come(
        self,
        state: ProgramState,
        act_by: str,
    ) -> None:
        view = _view(state)

        with pytest.raises(ReviewEntryError):
            _parse(
                view,
                _raw(
                    view,
                    choice="ACT",
                    reason="why",
                    revisit="if",
                    act_by=act_by,
                ),
            )

    def test_the_form_drawn_against_another_book_is_refused(
        self,
        state: ProgramState,
    ) -> None:
        view = _view(state)
        raw = _raw(view)
        state.set_input_override(
            OverrideKind.SPOT, 5000.0, confirm=True, reason="the close is wrong"
        )

        with pytest.raises(ReviewEntryError, match="have changed"):
            _parse(_view(state), raw)


class TestTheWholeRound:
    def test_an_accepted_breach_is_then_offered_to_keep(
        self,
        state: ProgramState,
    ) -> None:
        view = _view(state)
        submission, lines = _parse(
            view,
            _raw(view, choice="ACCEPT", reason="why", revisit="if"),
        )
        assert any("record 'Accept'" in line for line in lines)

        state.record_review(submission, confirm=True)

        after = _view(state)
        assert [b.held is not None for b in after.breaches] == [
            True for _ in view.breaches
        ]
        assert after.title.startswith("Quarterly review (due ")
        kept, _lines = _parse(
            after,
            _raw(after, choice=KEEP, reason="why", revisit="if"),
        )
        assert [d.choice.value for d in kept.decisions] == [
            "ACCEPT" for _ in after.breaches
        ]

    def test_act_keeps_its_date(self, state: ProgramState) -> None:
        view = _view(state)
        later = (_today() + timedelta(days=30)).isoformat()
        submission, _lines = _parse(
            view,
            _raw(
                view,
                choice="ACT",
                reason="why",
                revisit="if",
                act_by=later,
            ),
        )

        state.record_review(submission, confirm=True)

        assert all(
            b.held is not None and b.held.act_by is not None
            for b in _view(state).breaches
        )


class TestWhatAHeldDecisionSays:
    def test_an_act_decision_says_both_its_dates(
        self,
        state: ProgramState,
    ) -> None:
        view = _view(state)
        act_by = _today() + timedelta(days=30)
        submission, _lines = _parse(
            view,
            _raw(
                view,
                choice="ACT",
                reason="why",
                revisit="if",
                act_by=act_by.isoformat(),
            ),
        )
        state.record_review(submission, confirm=True)

        for breach in _view(state).breaches:
            assert breach.held is not None
            said = breach.holds_until
            assert said is not None
            assert said.startswith(f"Act by {format_date(act_by)}; ")
            assert "reviewed again by" in said

    def test_an_accept_decision_says_how_long_it_holds(
        self,
        state: ProgramState,
    ) -> None:
        view = _view(state)
        submission, _lines = _parse(
            view,
            _raw(view, choice="ACCEPT", reason="why", revisit="if"),
        )
        state.record_review(submission, confirm=True)

        for breach in _view(state).breaches:
            assert breach.holds_until is not None
            assert breach.holds_until.startswith("Accepted until")

    def test_the_leave_it_help_says_when_it_lapses(self) -> None:
        assert "keeps its place until its date, then it lapses" in _CHOICE_HELP


class TestWhatTheFormSaysOfTheRecord:
    def test_an_unreadable_record_is_not_called_none_recorded(
        self,
        state: ProgramState,
    ) -> None:
        assert state.history is not None
        state.history.root.mkdir(parents=True, exist_ok=True)
        state.history.decisions_path.write_text("not json\n")

        assert _view(state).title.endswith("(the record cannot be read)")

    def test_a_decision_that_lapsed_is_shown_with_why(
        self,
        state: ProgramState,
    ) -> None:
        view = _view(state)
        submission, _lines = _parse(
            view,
            _raw(view, choice="ACCEPT", reason="why", revisit="if"),
        )
        # Recorded against a band the policy no longer states.
        drafts = tuple(
            replace(d, band=(-1.0, -1.0)) for d in submission.decisions
        )
        state.record_review(
            replace(submission, decisions=drafts),
            confirm=True,
        )

        for breach in _view(state).breaches:
            assert breach.held is None
            assert breach.lapsed is not None
            assert "the band in ips.yaml has changed" in breach.lapsed
