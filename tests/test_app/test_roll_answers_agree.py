"""The roll answer and the roll date read the same on every surface (9c.5).

Invented book: one long put in the review buffer before its roll window, so
its action is ROLL BY a date and nothing is ROLL NOW.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

import pytest

from deltadewa.analysis.queue_items import (
    ActionItem,
    ActionQueue,
    ItemSource,
    Level,
)
from deltadewa.analysis.roll_planner import RollAction
from deltadewa.analysis.roll_status import RollVerdict
from deltadewa.app import queue_block
from deltadewa.app.factory import create_app
from deltadewa.app.pages import monitor
from deltadewa.app.pages.design.planning import roll_plan
from deltadewa.clock import program_trading_date
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.formatters.values import format_date
from deltadewa.marketdata import StaticProvider
from deltadewa.reporting.headline_numbers import build_headline_numbers
from tests.clock_helpers import days_from_today
from tests.queue_helpers import NO_QUEUE
from tests.state_helpers import FlatFeedState

from .conftest import EXAMPLE_IPS
from .test_design import _collect_text

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.app.factory import ProgramDashApp


@pytest.fixture(params=range(200, 207), ids=lambda days: f"{days}d")
def app(tmp_path: Path, request: pytest.FixtureRequest) -> ProgramDashApp:
    """Seven maturities, so some windows open on a closed day."""
    state = FlatFeedState.load(
        tmp_path,
        ips_path=EXAMPLE_IPS,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    state.set_market(spot_price=5_000.0)
    state.set_underlying_quantity(1_000)
    state.add_position(
        strike_price=4_500.0,
        maturity_date=days_from_today(request.param),
        quantity=10,
        option_type=OptionType.PUT,
        entry_spot=5_000.0,
        entry_premium=10.0,
    )
    ips = state.ips_config
    assert ips is not None
    return create_app(state=state, market_data=StaticProvider(), ips_config=ips)


def test_both_pages_say_yes_to_a_dated_roll(app: ProgramDashApp) -> None:
    ips = app.ips_config
    assert ips is not None
    outcome = queue_block.build_queue(app, ips)

    monitor_answer = queue_block.roll_answer(outcome, unpriced_lots=0)
    design_text = _collect_text(
        roll_plan._render_roll_plan_panel_logic(
            portfolio=app.program_state.portfolio,
            ips_config=ips,
            queue=lambda: NO_QUEUE,
        ),
    )

    assert monitor_answer.startswith("Yes: ")
    assert "Yes: 1 leg to roll by a date." in design_text


def test_the_countdown_is_to_the_queues_due_date(app: ProgramDashApp) -> None:
    ips = app.ips_config
    assert ips is not None
    outcome = queue_block.build_queue(app, ips)
    assert isinstance(outcome, ActionQueue)
    (due,) = [i.by for i in outcome.items if i.source is ItemSource.ROLL]
    assert due is not None
    today = program_trading_date(ips.program.timezone).date()

    numbers = build_headline_numbers(app.program_state, ips, as_of=today)
    (next_roll,) = [n for n in numbers if n.key == "next-roll"]

    assert next_roll.value.split()[0] == f"{(due - today).days:,}"
    assert next_roll.note is not None
    assert next_roll.note.startswith(f"roll by {format_date(due)}")


class _Row(NamedTuple):
    """The two fields the plan's answer reads."""

    verdict: RollVerdict
    action: RollAction | None


def _queue(*levels: Level) -> ActionQueue:
    return ActionQueue(
        items=tuple(
            ActionItem(
                key=f"roll:{index}",
                level=level,
                what=f"Roll leg {index}",
                why="w",
                by=None,
                since=None,
                weeks=None,
                how="h",
                source=ItemSource.ROLL,
                where="section-roll-plan",
            )
            for index, level in enumerate(levels)
        ),
        feed_alarm=None,
    )


class TestNeitherAnswerSaysLessThanItKnows:
    """An unread lot or an undecided leg is never a "No"."""

    @pytest.mark.parametrize("verdict", [RollVerdict.REVIEW, RollVerdict.ROLL])
    @pytest.mark.parametrize("action", [RollAction.HOLD, None])
    def test_a_graded_leg_with_no_roll_decided_is_not_a_no(
        self,
        verdict: RollVerdict,
        action: RollAction | None,
    ) -> None:
        answer = roll_plan._plan_answer(
            [_Row(verdict, action)],  # type: ignore[list-item]
            unpriced=0,
        )

        assert answer.startswith("Not yet, but watch")

    def test_a_checked_leg_is_a_no(self) -> None:
        rows = [_Row(RollVerdict.REVIEW, RollAction.CHECKED)]

        assert roll_plan._plan_answer(rows, unpriced=0) == "No."  # type: ignore[arg-type]

    def test_an_unpriced_lot_is_named_behind_a_not_yet(self) -> None:
        rows = [_Row(RollVerdict.REVIEW, RollAction.DELAY)]

        plan = roll_plan._plan_answer(rows, unpriced=1)  # type: ignore[arg-type]
        queue = queue_block.roll_answer(_queue(Level.LOOK), unpriced_lots=1)

        for answer in (plan, queue):
            assert answer.startswith("Not yet, but watch")
            assert "1 lot is not priced: not checked." in answer

    def test_nothing_graded_and_a_lot_unread_is_not_measured(self) -> None:
        for answer in (
            roll_plan._plan_answer([], unpriced=1),
            queue_block.roll_answer(_queue(), unpriced_lots=1),
        ):
            assert answer.startswith("Not measured:")


def test_convexity_that_cannot_be_measured_is_never_a_no(
    tmp_path: Path,
) -> None:
    """#577: no underlying holding, so the convexity trigger reads nothing."""
    state = FlatFeedState.load(
        tmp_path,
        ips_path=EXAMPLE_IPS,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    state.set_market(spot_price=5_000.0)
    state.add_position(
        strike_price=4_500.0,
        maturity_date=days_from_today(500),
        quantity=10,
        option_type=OptionType.PUT,
        entry_spot=5_000.0,
        entry_premium=10.0,
    )
    ips = state.ips_config
    assert ips is not None
    app = create_app(state=state, market_data=StaticProvider(), ips_config=ips)
    expected = (
        "Not measured: crash convexity, because no underlying holding is "
        "recorded."
    )

    monitor_text = _collect_text(monitor.render(app))
    design_text = _collect_text(
        roll_plan._render_roll_plan_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips,
            queue=lambda: NO_QUEUE,
        ),
    )

    assert expected in monitor_text
    assert expected in design_text
