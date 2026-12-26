"""The smoke fixture exercises every zone of /monitor (#476, item 1).

``live_app_with_ips_url`` boots with the shipped example IPS, wired as
``wsgi.py`` wires it, and a book that holds a roll of each kind. This page
read through a browser must show all five zones with something in each, so a
zone that renders empty on the deployed policy fails here and not in the
field.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .conftest import open_sections

if TYPE_CHECKING:
    from playwright.sync_api import Page

_LOAD_MS = 15_000


def test_every_zone_renders_something_on_the_deployed_policy(
    page: Page,
    live_app_with_ips_url: str,
) -> None:
    page.goto(f"{live_app_with_ips_url}/monitor", timeout=_LOAD_MS)
    page.wait_for_selector("#action-queue", timeout=_LOAD_MS)
    open_sections(page)

    # Zone 1: at least one queue line, each a verdict and a subject.
    assert page.locator("#action-queue li").count() > 0
    # Zone 2: five cards, each with a value, and the market line.
    cards = page.locator("#reading-cards .reading-card")
    assert cards.count() == 5
    for index in range(5):
        assert cards.nth(index).locator(".reading-card__value").inner_text()
    assert page.locator("#market-line").count() == 1
    # Zones 3-5: each has its answer and its body.
    for anchor in (
        "section-crash-scenario",
        "section-positions",
        "section-market-data",
    ):
        zone = page.locator(f"#{anchor}")
        assert zone.locator("summary .panel-question").count() == 1, anchor
        assert zone.inner_text().strip(), anchor
    assert page.locator("#payoff-curve").count() == 1
    assert page.locator("#cost-block").count() == 1
