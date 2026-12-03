"""The roll answer and the roll date read the same on every surface (9c.5).

Invented book: one long put in the review buffer before its roll window, so
its action is ROLL BY a date and nothing is ROLL NOW.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.queue_items import ActionQueue, ItemSource
from deltadewa.app import queue_block
from deltadewa.app.factory import create_app
from deltadewa.app.pages.design.planning import roll_plan
from deltadewa.clock import program_trading_date
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.marketdata import StaticProvider
from deltadewa.reporting.headline_numbers import build_headline_numbers
from tests.clock_helpers import days_from_today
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
    assert next_roll.note.startswith(f"roll by {due}")
