"""Fixtures for the app-level smoke suite: a live server + a browser.

``werkzeug.serving.make_server`` is used (rather than ``Dash.run()``)
because it hands back a server object with a clean ``.shutdown()`` — the
fixture can tear the server down instead of leaking a live thread/socket
past the test module. ``dash.testing``'s own browser/runner fixtures need
``selenium`` and ``multiprocess``, neither of which is a project
dependency; only bare ``dash`` and ``playwright`` are, so this drives
Playwright directly.

Two apps are served. ``live_app_url`` boots with **no IPS**, on purpose: the
no-policy gates on ``/monitor`` and ``/design`` are tests of that state.
``live_app_with_ips_url`` boots the way the deployed app does, with the shipped
example IPS and a book that exercises every roll action (``roll_book.py``), so
the roll plan, the roll status table and ``/monitor``'s Decisions panel render
in CI at all (#476). Before it, nothing in the browser suite saw them.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from deltadewa.app.factory import create_app
from deltadewa.constants import ExerciseStyle
from deltadewa.marketdata import StaticProvider
from tests.state_helpers import FlatFeedState

from .roll_book import SPOT, seed_every_roll_action

if TYPE_CHECKING:
    from collections.abc import Iterator

    from playwright.sync_api import Browser, Locator, Page

    from deltadewa.app.factory import ProgramDashApp

EXAMPLE_IPS = (
    Path(__file__).parent.parent.parent / "config" / "ips.example.yaml"
)
"""The tracked template: the real ``config/ips.yaml`` is gitignored (#245)."""

_USABLE_MS = 30_000


def open_sections(page: Page, *, skip: str = "") -> None:
    """Open every collapsed section the way a reader does: click its summary.

    /monitor's panels below "Where the program stands" are closed by default
    (9c.5), so a test that reads or drives one opens it first. *skip* names a
    class to leave closed, for a test about that disclosure itself.
    """
    page.wait_for_selector("details.collapsible > summary")
    for details in page.locator("details.collapsible").all():
        if skip and skip in (details.get_attribute("class") or ""):
            continue
        if details.get_attribute("open") is None:
            details.locator("> summary").click()


def wait_until_usable(page: Page, *fields: Locator) -> None:
    """Wait until Dash has stopped loading and each of *fields* takes input.

    A field is in the page before it can be typed into (#513): the page's
    other callbacks are still running, the date picker's script is fetched
    on demand, and the add form is locked while a submission is in flight.
    """
    page.wait_for_load_state("networkidle", timeout=_USABLE_MS)
    # Dash's title while any callback is in flight.
    page.wait_for_function(
        "document.title !== 'Updating...'",
        timeout=_USABLE_MS,
    )
    for field in fields:
        expect(field).to_be_visible(timeout=_USABLE_MS)
        expect(field).to_be_editable(timeout=_USABLE_MS)


@contextmanager
def _serving(app: ProgramDashApp) -> Iterator[str]:
    """Serve *app* on a free local port; yield its base URL, then shut down."""
    server = make_server("127.0.0.1", 0, app.server)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()


@pytest.fixture(scope="module")
def live_app_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """Boot the Dash skeleton with no IPS; yield its base URL."""
    exports_dir = tmp_path_factory.mktemp("app_smoke")
    state = FlatFeedState.load(
        exports_dir,
        ips_path=exports_dir / "does-not-exist-ips.yaml",
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    market_data = StaticProvider(spot_prices={"SPX": 5000.0}, vix=18.0)
    app = create_app(state=state, market_data=market_data)
    with _serving(app) as url:
        yield url


@pytest.fixture(scope="module")
def live_app_with_ips_url(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[str]:
    """Boot the app as deployed: the example IPS and a five-action book (#476).

    The IPS is wired the way ``wsgi.py`` wires it, from ``state.ips_config``
    into ``create_app``, so the page that renders is the page an operator
    gets, not a variant with the policy passed in by hand.
    """
    exports_dir = tmp_path_factory.mktemp("app_smoke_ips")
    state = FlatFeedState.load(exports_dir, ips_path=EXAMPLE_IPS)
    assert state.ips_config is not None
    seed_every_roll_action(state)
    market_data = StaticProvider(spot_prices={"SPX": SPOT}, vix=18.0)
    app = create_app(
        state=state,
        market_data=market_data,
        ips_config=state.ips_config,
    )
    with _serving(app) as url:
        yield url


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    """A headless Chromium instance shared across this module's tests."""
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch(headless=True)
        try:
            yield chromium
        finally:
            chromium.close()


@pytest.fixture
def page(browser: Browser) -> Iterator[Page]:
    """A fresh page/tab for each test."""
    browser_page = browser.new_page()
    try:
        yield browser_page
    finally:
        browser_page.close()
