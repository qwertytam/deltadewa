"""A link to a section on another page lands on that section (9c.4).

The queue's "Open on /design" links leave ``/monitor`` with a ``#section-...``
fragment. The page is an empty shell when the browser looks for it, and a
callback fills it afterwards, so the browser gives up and stays at the top.
Only a real browser can see that: the anchor exists in the markup either way.

The book is the trade forms' invented one.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

# The fixtures: a served app over an invented book, and no page errors.
from .test_design_trades_browser import (  # ruff: ignore[unused-import]
    TradeApp,
    _no_page_errors,
    trade_app,
)

if TYPE_CHECKING:
    from playwright.sync_api import Page

_LOAD_MS = 30_000


def _top_of(page: Page, anchor: str) -> float:
    return float(
        page.evaluate(
            "id => document.getElementById(id).getBoundingClientRect().top",
            anchor,
        ),
    )


def _header_bottom(page: Page) -> float:
    return float(
        page.evaluate(
            "() => document.querySelector('.chrome-shell')"
            ".getBoundingClientRect().bottom",
        ),
    )


def _assert_in_view_near_the_top(page: Page, anchor: str) -> None:
    page.wait_for_selector(f"#{anchor}", state="attached", timeout=_LOAD_MS)
    page.wait_for_load_state("networkidle", timeout=_LOAD_MS)
    # The landing is a smooth scroll that ends when the target is in view and
    # clear of the sticky header: wait for that, not for a fixed time.
    page.wait_for_function(
        """id => {
            const top = document.getElementById(id).getBoundingClientRect().top;
            const bar = document.querySelector('.chrome-shell')
                .getBoundingClientRect().bottom;
            return top >= bar - 1 && top <= window.innerHeight / 2;
        }""",
        arg=anchor,
        timeout=_LOAD_MS,
    )
    height = page.viewport_size["height"]
    top = _top_of(page, anchor)
    assert -5 <= top <= height / 2, f"#{anchor} is at {top}px"
    # #609: clear of the sticky header, not under it.
    bar = _header_bottom(page)
    assert top >= bar - 1, f"#{anchor} at {top}px is under a {bar}px header"
    # A target inside a closed disclosure has no box and would read as 0px.
    assert page.locator(f"#{anchor}").is_visible(), f"#{anchor} is hidden"


@pytest.mark.parametrize("width", [1400, 900])
@pytest.mark.parametrize(
    "anchor",
    [
        "section-trades",
        "section-compliance",
        "section-roll-plan",
        "section-market-data",
    ],
)
def test_a_fresh_load_with_a_fragment_lands_on_the_section(
    page: Page,
    trade_app: TradeApp,  # ruff: ignore[redefined-while-unused]
    anchor: str,
    width: int,
) -> None:
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(f"{trade_app.url}/design#{anchor}", timeout=_LOAD_MS)

    _assert_in_view_near_the_top(page, anchor)


def test_a_queue_link_on_monitor_lands_on_its_section(
    page: Page,
    trade_app: TradeApp,  # ruff: ignore[redefined-while-unused]
) -> None:
    page.goto(f"{trade_app.url}/monitor", timeout=_LOAD_MS)
    link = page.locator("#action-queue a.queue-item__link").first
    link.wait_for(timeout=_LOAD_MS)
    anchor = (link.get_attribute("href") or "").partition("#")[2]

    link.click()

    assert anchor
    _assert_in_view_near_the_top(page, anchor)


def test_the_reader_is_not_pulled_back_after_scrolling_away(
    page: Page,
    trade_app: TradeApp,  # ruff: ignore[redefined-while-unused]
) -> None:
    page.goto(f"{trade_app.url}/design#section-compliance", timeout=_LOAD_MS)
    _assert_in_view_near_the_top(page, "section-compliance")

    page.mouse.wheel(0, -20_000)
    page.wait_for_function("window.scrollY === 0", timeout=_LOAD_MS)
    page.wait_for_load_state("networkidle", timeout=_LOAD_MS)
    # Nothing may pull the page back once the callbacks have settled: let a
    # run of frames go by, which is what a late scroll would need.
    page.evaluate(
        """() => new Promise(resolve => {
            let frames = 0;
            const tick = () => (++frames < 30 ? requestAnimationFrame(tick)
                : resolve());
            requestAnimationFrame(tick);
        })""",
    )

    assert page.evaluate("window.scrollY") == 0


def test_a_fragment_that_names_nothing_is_harmless(
    page: Page,
    trade_app: TradeApp,  # ruff: ignore[redefined-while-unused]
) -> None:
    page.goto(f"{trade_app.url}/design#no-such-section", timeout=_LOAD_MS)
    page.wait_for_selector("#section-compliance", timeout=_LOAD_MS)


def test_a_contents_link_opens_the_closed_zone_it_lands_in(
    page: Page,
    trade_app: TradeApp,  # ruff: ignore[redefined-while-unused]
) -> None:
    """9c.5: Exploration starts closed; its contents link must open it."""
    page.goto(f"{trade_app.url}/design", timeout=_LOAD_MS)
    link = page.locator('a[href="#section-vega-term"]')
    link.wait_for(timeout=_LOAD_MS)
    assert not page.locator("#section-vega-term").is_visible()

    link.click()

    page.locator("#section-vega-term").wait_for(timeout=_LOAD_MS)
