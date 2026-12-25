"""Every surface names one next roll: one date, and the same legs (#650).

Invented books on a flat feed. A tie is two legs whose windows open the same
day: both are named, not the first listed. A due-now pair is two legs both
inside their window. A leg that carries no window (DELAY, CHECKED, ROLL IF
ADDING) gives the next roll no date, as it has none on the Roll plan.

The surfaces compared are the headline's countdown (which the digest's
"Next roll date" row prints too), the queue's "at the next roll", the review
form's paragraph, and the Roll plan's own ROLL BY dates.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.queue_items import ActionQueue
from deltadewa.analysis.queue_sources import describe_leg, next_roll_words
from deltadewa.analysis.roll_planner import (
    RollAction,
    build_roll_plan,
    find_next_roll,
    roll_by_day,
)
from deltadewa.analysis.roll_status import evaluate_roll_status
from deltadewa.app import queue_block
from deltadewa.app.factory import create_app
from deltadewa.app.pages.design.planning.roll_plan import _roll_plan_row
from deltadewa.app.review_entry import build_review_view
from deltadewa.clock import program_trading_date
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.formatters.values import format_date
from deltadewa.marketdata import StaticProvider
from deltadewa.reporting.headline_numbers import build_headline_numbers
from tests.clock_helpers import days_from_today
from tests.state_helpers import FlatFeedState
from tests.test_app.conftest import EXAMPLE_IPS

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.app.factory import ProgramDashApp


def _texts(node: object) -> list[str]:
    """Return every string a Dash component shows."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, list | tuple):
        return [t for child in node for t in _texts(child)]
    return _texts(getattr(node, "children", None)) if node is not None else []


@dataclass(frozen=True)
class _Book:
    """A book as (days to maturity, strike) legs, and what it should say."""

    legs: tuple[tuple[int, float], ...]
    named: frozenset[float]
    due_now: bool


#: Two legs open their window the same day, a third a week later.
_TIE = _Book(
    legs=((200, 4_500.0), (200, 4_400.0), (207, 4_300.0)),
    named=frozenset({4_500.0, 4_400.0}),
    due_now=False,
)
#: Two legs inside their window: both are due, the later one is not hidden.
_DUE_PAIR = _Book(
    legs=((100, 4_500.0), (120, 4_400.0)),
    named=frozenset({4_500.0, 4_400.0}),
    due_now=True,
)
#: One leg only: the plain case still reads one date.
_ONE = _Book(legs=((203, 4_500.0),), named=frozenset({4_500.0}), due_now=False)


def _app(tmp_path: Path, book: _Book) -> ProgramDashApp:
    state = FlatFeedState.load(
        tmp_path,
        ips_path=EXAMPLE_IPS,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    state.set_market(spot_price=5_000.0)
    state.set_underlying_quantity(1_000)
    for days, strike in book.legs:
        state.add_position(
            strike_price=strike,
            maturity_date=days_from_today(days),
            quantity=10,
            option_type=OptionType.PUT,
            entry_spot=5_000.0,
            entry_premium=10.0,
        )
    ips = state.ips_config
    assert ips is not None
    return create_app(state=state, market_data=StaticProvider(), ips_config=ips)


@pytest.mark.parametrize(
    "book",
    [_TIE, _DUE_PAIR, _ONE],
    ids=["a-tie", "a-due-now-pair", "one-leg"],
)
def test_every_surface_names_one_date_and_the_same_legs(
    tmp_path: Path,
    book: _Book,
) -> None:
    app = _app(tmp_path, book)
    ips = app.ips_config
    assert ips is not None
    portfolio = app.program_state.portfolio
    found = find_next_roll(
        evaluate_roll_status(portfolio, ips),
        ips_triggers=ips.triggers,
    )
    assert found is not None
    assert found.due_now is book.due_now
    assert {leg.option.strike_price for leg in found.legs} == book.named

    # The queue's "at the next roll", and the review form that reads it.
    outcome = queue_block.build_queue(app, ips)
    assert isinstance(outcome, ActionQueue)
    assert outcome.next_roll == found
    words = next_roll_words(found)
    for leg in found.legs:
        assert describe_leg(leg) in words
    view = build_review_view(app.program_state.record, outcome)
    assert view.next_roll == words

    # The headline countdown, which the digest's row prints as well.
    today = program_trading_date(ips.program.timezone).date()
    numbers = build_headline_numbers(app.program_state, ips, as_of=today)
    (headline,) = [n for n in numbers if n.key == "next-roll"]
    if found.due_now:
        assert headline.value == "now"
    else:
        assert found.by is not None
        assert headline.value.split()[0] == f"{(found.by - today).days:,}"
        assert headline.note is not None
        assert headline.note.startswith(f"by {format_date(found.by)}")

    # The Roll plan dates a ROLL BY leg by the day its window opens, and the
    # next roll is that day, for every leg that opens on it.
    plan = build_roll_plan(portfolio, ips)
    dated = {
        record.position.option.strike_price: record.window_opens
        for record in plan
        if record.action is RollAction.ROLL_BY
    }
    if not found.due_now:
        assert found.opens is not None
        assert found.by == roll_by_day(found.opens)
        opening_then = {
            strike for strike, opens in dated.items() if opens == found.opens
        }
        assert opening_then == book.named
    else:
        assert dated == {} or all(
            opens > today for opens in dated.values() if opens is not None
        )


#: One leg far from its window: HOLD, dated by its forecast (#656).
_HOLD_ONLY = _Book(
    legs=((500, 4_500.0),),
    named=frozenset({4_500.0}),
    due_now=False,
)


def test_a_hold_only_book_names_one_forecast_date_everywhere(
    tmp_path: Path,
) -> None:
    """#656: the headline, the queue and the Roll plan say one date."""
    app = _app(tmp_path, _HOLD_ONLY)
    ips = app.ips_config
    assert ips is not None
    portfolio = app.program_state.portfolio
    found = find_next_roll(
        evaluate_roll_status(portfolio, ips),
        ips_triggers=ips.triggers,
    )
    assert found is not None
    assert not found.due_now
    assert found.by is not None

    (record,) = build_roll_plan(portfolio, ips)
    assert record.action is RollAction.HOLD
    assert record.forecast_by == found.by
    assert record.window_opens is None
    row_text = " ".join(_texts(_roll_plan_row(record)))
    assert f"Forecast: roll by {format_date(found.by)}." in row_text

    outcome = queue_block.build_queue(app, ips)
    assert isinstance(outcome, ActionQueue)
    assert format_date(found.by) in next_roll_words(outcome.next_roll)
    today = program_trading_date(ips.program.timezone).date()
    numbers = build_headline_numbers(app.program_state, ips, as_of=today)
    (headline,) = [n for n in numbers if n.key == "next-roll"]
    assert headline.note is not None
    assert headline.note.startswith(f"by {format_date(found.by)}")


def test_a_leg_with_no_window_gives_no_date() -> None:
    """DELAY, CHECKED and ROLL IF ADDING carry no date, so none is read."""
    from deltadewa.analysis.roll_planner import _DATED_ACTIONS

    assert {RollAction.ROLL_BY, RollAction.HOLD} == _DATED_ACTIONS
    for action in (
        RollAction.DELAY,
        RollAction.CHECKED,
        RollAction.ON_BREACH,
    ):
        assert action not in _DATED_ACTIONS
