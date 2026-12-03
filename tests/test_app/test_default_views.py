"""What each page shows before a reader opens anything (9c.5, B5).

``/monitor`` shows the queue and "Where the program stands"; every other panel
is closed with its answer on the line that opens it. ``/design``'s three zones
are closed, except one a queue item points into, decided when the page is
built. The book is invented.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest

from deltadewa.analysis.queue_items import ActionQueue, Level
from deltadewa.app import queue_block
from deltadewa.app.factory import create_app
from deltadewa.app.pages import design, monitor
from deltadewa.app.pages.design import page as design_page
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.marketdata import StaticProvider
from tests.clock_helpers import days_from_today
from tests.state_helpers import FlatFeedState

from .conftest import EXAMPLE_IPS
from .test_design import _collect_text

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.app.factory import ProgramDashApp


@pytest.fixture
def app(tmp_path: Path) -> ProgramDashApp:
    """A priced book with a long put inside its roll window."""
    state = FlatFeedState.load(
        tmp_path,
        ips_path=EXAMPLE_IPS,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    state.set_market(spot_price=5_000.0)
    state.set_underlying_quantity(1_000)
    state.add_position(
        strike_price=4_500.0,
        maturity_date=days_from_today(100),
        quantity=10,
        option_type=OptionType.PUT,
        entry_premium=10.0,
    )
    ips = state.ips_config
    assert ips is not None
    return create_app(state=state, market_data=StaticProvider(), ips_config=ips)


def _walk(node: object) -> Any:
    if isinstance(node, list | tuple):
        for child in node:
            yield from _walk(child)
        return
    if node is None or isinstance(node, str | int | float):
        return
    yield node
    yield from _walk(getattr(node, "children", None))


def _collapsibles(page: object) -> dict[str, tuple[bool, str]]:
    """Each disclosure by its heading: whether open, and its answer line."""
    found: dict[str, tuple[bool, str]] = {}
    for node in _walk(page):
        classes = str(getattr(node, "className", "") or "").split()
        if "collapsible" not in classes:
            continue
        summary = node.children[0]
        heading, line = summary.children
        title = _collect_text(heading).split("basis:")[0].strip()
        found[title] = (bool(node.open), _collect_text(line))
    return found


class TestMonitor:
    def test_only_where_the_program_stands_is_open(
        self,
        app: ProgramDashApp,
    ) -> None:
        sections = _collapsibles(monitor.render(app))

        assert set(sections) == {
            "Crash scenario",
            "Roll status",
            "Position detail",
            "Market data",
        }
        assert not any(is_open for is_open, _ in sections.values())

    def test_each_closed_section_says_its_answer(
        self,
        app: ProgramDashApp,
    ) -> None:
        sections = _collapsibles(monitor.render(app))

        assert "It gains" in sections["Crash scenario"][1]
        assert "Do any legs need rolling?" in sections["Roll status"][1]
        assert "Yes:" in sections["Roll status"][1]
        assert "1 lot." in sections["Position detail"][1]
        assert "Prices from" in sections["Market data"][1]


class TestDesign:
    def test_a_zone_opens_only_when_the_queue_points_into_it(
        self,
        app: ProgramDashApp,
    ) -> None:
        outcome = queue_block.build_queue(app, app.ips_config)  # type: ignore[arg-type]
        assert isinstance(outcome, ActionQueue)
        pointed = {
            item.where
            for item in outcome.items
            if item.level is not Level.NOTHING
        }
        assert pointed & design_page._PLANNING_ANCHORS
        assert not pointed & design_page._BOOK_ANCHORS

        zones = _collapsibles(design.render(app))

        assert zones["Planning"][0] is True
        assert zones["Book"][0] is False
        assert zones["Exploration"][0] is False
        assert "Nothing above points here." in zones["Book"][1]
        assert "above point" in zones["Planning"][1]

    def test_an_expired_lot_opens_the_book_zone(
        self,
        app: ProgramDashApp,
    ) -> None:
        """Its item links to the Settle form, which is in Book."""
        state = app.program_state
        state.set_market(
            valuation_date=state.portfolio.valuation_date,
        )
        state.add_position(
            strike_price=4_000.0,
            maturity_date=days_from_today(0) - timedelta(days=3),
            quantity=1,
            option_type=OptionType.PUT,
            entry_premium=10.0,
        )

        zones = _collapsibles(design.render(app))

        assert zones["Book"][0] is True

    def test_an_unbuilt_queue_opens_nothing_and_says_so(
        self,
        app: ProgramDashApp,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def boom(*_args: object, **_kwargs: object) -> object:
            msg = "synthetic"
            raise RuntimeError(msg)

        monkeypatch.setattr(design_page, "build_queue", boom)

        zones = _collapsibles(design.render(app))

        assert not any(is_open for is_open, _ in zones.values())
        assert "Could not be read" in zones["Planning"][1]


class TestThePanelsAsk:
    """B4: a panel's first line is its question, then the answer."""

    def test_graded_panels_answer_and_views_say_they_do_not_grade(
        self,
        app: ProgramDashApp,
    ) -> None:
        lines = [
            _collect_text(node)
            for node in _walk(design.render(app))
            if getattr(node, "className", None) == "panel-question"
        ]

        for question in (
            "Is the book inside policy?",
            "Is now a good time to buy protection?",
            "What would a new ladder look like, and would it pass?",
            "Do any legs need rolling, and to what?",
            "Which legs have a trigger asking for attention?",
            "What has changed in the book?",
            "Is the book still hedged the way policy says?",
            "How long before the hedge starts losing convexity?",
            "Are there gains to take?",
        ):
            assert any(line.startswith(question) for line in lines), question
        views = [
            line for line in lines if "nothing here passes or fails" in line
        ]
        assert len(views) >= 8
