"""Old prices are said where they are read, not only in the header (#554)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from deltadewa.app.factory import create_app
from deltadewa.app.pages import design, monitor
from deltadewa.app.pages.design import page as design_page
from tests.clock_helpers import days_from_today
from tests.feed_fixtures import (
    FRED_PCT,
    STRIKES,
    FedProvider,
    fed_chain,
    feed_ips,
    leg_expiry,
    load_state,
    write_book,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from deltadewa.app.factory import ProgramDashApp

#: Far enough back to be past a three-session limit on any weekday.
_OLD_DAYS = 14


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))


def _app(tmp_path: Path, *, days_old: int) -> ProgramDashApp:
    write_book(tmp_path)
    chain = fed_chain(
        leg_expiry().date(),
        STRIKES,
        program_day=days_from_today(-days_old),
    )
    provider = FedProvider(chains={"SPX": chain}, rates={"DGS1": FRED_PCT})
    state = load_state(tmp_path, feed_ips(tmp_path), provider)
    return create_app(
        state=state,
        market_data=provider,
        ips_config=state.ips_config,
    )


def _nodes(node: Any) -> Iterator[Any]:
    if isinstance(node, list | tuple):
        for child in node:
            yield from _nodes(child)
    elif node is not None and not isinstance(node, str | int | float):
        yield node
        yield from _nodes(getattr(node, "children", None))


def _text(node: Any) -> str:
    if isinstance(node, str):
        return node
    if isinstance(node, list | tuple):
        return " ".join(_text(child) for child in node)
    return _text(getattr(node, "children", None) or [])


def _heading_marks(rendered: Any) -> dict[str, str]:
    """Return each section heading's price-age chip, "" for none."""
    wanted = {
        spec.anchor_id
        for spec in (
            *design_page._PLANNING_SECTIONS,
            *design_page._EXPLORATION_SECTIONS,
        )
    }
    found: dict[str, str] = {}
    for node in _nodes(rendered):
        anchor = getattr(node, "id", None)
        if type(node).__name__ == "H3" and anchor in wanted:
            found[anchor] = " ".join(
                _text(child)
                for child in _nodes(node.children)
                if "price-age-chip" in (getattr(child, "className", "") or "")
            )
    return found


def test_every_design_section_says_whether_its_heading_needs_the_age() -> None:
    declared = [
        *design_page._HEADING_SAYS_PRICE_AGE,
        *design_page._NEEDS_NO_PRICE_AGE_HEADING,
    ]
    sections = [
        *design_page._PLANNING_SECTIONS,
        *design_page._EXPLORATION_SECTIONS,
    ]

    assert sorted(s.anchor_id for s in declared) == sorted(
        s.anchor_id for s in sections
    )


def test_old_prices_are_said_on_each_priced_heading(tmp_path: Path) -> None:
    app = _app(tmp_path, days_old=_OLD_DAYS)

    marks = _heading_marks(design.render(app))

    for spec in design_page._HEADING_SAYS_PRICE_AGE:
        assert "sessions old" in marks[spec.anchor_id], spec.anchor_id
    for spec in design_page._NEEDS_NO_PRICE_AGE_HEADING:
        assert not marks.get(spec.anchor_id), spec.anchor_id


def test_current_prices_add_no_mark(tmp_path: Path) -> None:
    app = _app(tmp_path, days_old=0)

    assert not any(_heading_marks(design.render(app)).values())


@pytest.mark.parametrize("days_old", [0, _OLD_DAYS])
def test_monitor_answers_say_it_when_it_is_old(
    tmp_path: Path,
    days_old: int,
) -> None:
    app = _app(tmp_path, days_old=days_old)

    lines = {
        _text(node)
        for node in _nodes(monitor.render(app))
        if getattr(node, "className", None) == "panel-question"
    }

    for question in (
        "Where does the program stand?",
        "What does the hedge do in the IPS crash?",
        "Do any legs need rolling?",
        "What is held, and what rolls next?",
    ):
        line = next(text for text in lines if text.startswith(question))
        assert ("sessions old" in line) is bool(days_old), line
