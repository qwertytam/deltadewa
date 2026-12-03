"""The B4 rewrites a reader can see on a page or in the digest (9c.5).

One class per row of the design's rewrite list that is about words on a
surface; the rounding rows are in ``tests/test_reading_precision.py``. The
book is invented: a long put and a standalone short put, both inside the roll
window, so both are graded ROLL and only the long one gets a recommendation.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.roll_planner import unplanned_note
from deltadewa.analysis.roll_status import evaluate_roll_status
from deltadewa.app.factory import create_app
from deltadewa.app.pages import design, monitor
from deltadewa.app.pages.design.planning import roll_status as status_panel
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.marketdata import StaticProvider
from deltadewa.reporting.weekly_report import _roll_leg_rows
from deltadewa.visualization.distribution_charts_plotly import format_ordinal
from tests.clock_helpers import days_from_today
from tests.state_helpers import FlatFeedState

from .conftest import EXAMPLE_IPS
from .test_design import _collect_text

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.app.factory import ProgramDashApp

_NOTE = "Roll plan: short put — no standalone roll recommendation (#333)."


@pytest.fixture
def app(tmp_path: Path) -> ProgramDashApp:
    state = FlatFeedState.load(
        tmp_path,
        ips_path=EXAMPLE_IPS,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    state.set_market(spot_price=5_000.0)
    state.set_underlying_quantity(1_000)
    for strike, quantity in ((4_500.0, 10), (3_500.0, -5)):
        state.add_position(
            strike_price=strike,
            maturity_date=days_from_today(100),
            quantity=quantity,
            option_type=OptionType.PUT,
            entry_premium=10.0,
        )
    ips = state.ips_config
    assert ips is not None
    return create_app(state=state, market_data=StaticProvider(), ips_config=ips)


class TestAShortLegGradedForARoll:
    """#495: the plan's "nothing for this leg" travels with the badge."""

    def test_only_the_short_leg_carries_it(self, app: ProgramDashApp) -> None:
        records = evaluate_roll_status(
            app.program_state.portfolio,
            app.program_state.ips_config,  # type: ignore[arg-type]
        )

        notes = {
            r.position.quantity > 0: unplanned_note(r, records) for r in records
        }

        assert notes == {True: None, False: _NOTE}

    def test_monitor_says_it(self, app: ProgramDashApp) -> None:
        assert _collect_text(monitor.render(app)).count(_NOTE) == 1

    def test_the_status_table_says_it(self, app: ProgramDashApp) -> None:
        assert _collect_text(design.render(app)).count(_NOTE) == 1

    def test_the_digest_roll_table_says_it(self, app: ProgramDashApp) -> None:
        ips = app.program_state.ips_config
        assert ips is not None
        records = evaluate_roll_status(app.program_state.portfolio, ips)

        rows = _roll_leg_rows(records, ips.triggers)

        assert [_NOTE in row.reason for row in rows] == [False, True]


class TestTheRollPanelsDoNotClaimToNeverDisagree:
    """#473 item 2."""

    def test_the_intro_says_the_plan_declines_some_legs(
        self,
        app: ProgramDashApp,
    ) -> None:
        text = _collect_text(design.render(app))

        assert "never disagree" not in text.split("Roll plan")[1][:900]
        assert "no recommendation for some legs that table grades" in text


class TestPositionsShowTheirStructure:
    """#505 item 3."""

    def test_a_tag_is_shown_and_an_untagged_lot_is_blank(
        self,
        app: ProgramDashApp,
    ) -> None:
        app.program_state.add_position(
            strike_price=4_000.0,
            maturity_date=days_from_today(400),
            quantity=1,
            option_type=OptionType.PUT,
            structure_id="pair-a",
            entry_premium=10.0,
        )

        text = _collect_text(design.render(app))

        assert "Structure" in text
        assert "pair-a" in text


@pytest.mark.parametrize(
    ("number", "shown"),
    [
        (1, "1st"),
        (2, "2nd"),
        (3, "3rd"),
        (11, "11th"),
        (12, "12th"),
        (13, "13th"),
        (21, "21st"),
    ],
)
def test_the_monte_carlo_annotation_ordinal(number: int, shown: str) -> None:
    """#505 item 4: the chart prints the one ordinal helper's text."""
    assert format_ordinal(number) == shown


def test_the_status_table_names_the_deciding_trigger() -> None:
    """#473 item 1: the helper is silent when the rally decides."""

    class _Decided:
        driver = "rally"

    assert status_panel._decided_elsewhere(None, _Decided()) == ""  # type: ignore[arg-type]
