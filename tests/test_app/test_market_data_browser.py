"""Changes to the priced book, seen from a page that is already open.

Things only a browser shows:

- The header is drawn outside the page, so a change on /design must redraw it
  or the override it promises "every page" lists is missing from the one in
  front of you.
- An override can be all that prices a book. Crossing between priced and
  unpriced must load the page again, because redrawing the open panels asks
  them for a book that is not there and each one fails.
- A ``/monitor`` page opened before a lot stopped pricing must not keep its
  whole-book figures once a dial is moved.

The book and the chain are invented.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from werkzeug.serving import make_server

from deltadewa.app.factory import create_app
from deltadewa.state import STATE_FILENAME
from tests.feed_fixtures import (
    FRED_PCT,
    FedProvider,
    feed_ips,
    held_lot,
    load_state,
    make_provider,
    write_book,
)

from .conftest import open_sections, wait_until_usable

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from playwright.sync_api import Page

    from deltadewa.marketdata import MarketDataProvider
    from deltadewa.state import ProgramState

_LOAD_MS = 30_000
#: A strike the standard chain does not list.
_UNLISTED = 3750.0
_HEADER = "#chrome-slot"
#: A panel only a priced book's page has.
_PRICED_ONLY = "#plan-hedge-triggers-panel"


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))


@pytest.fixture
def serve(
    tmp_path: Path,
) -> Iterator[Callable[[MarketDataProvider], tuple[str, ProgramState]]]:
    """Serve the app over an invented book priced through a given feed."""
    running = []

    def _serve(provider: MarketDataProvider) -> tuple[str, ProgramState]:
        write_book(tmp_path)
        state = load_state(tmp_path, feed_ips(tmp_path), provider)
        app = create_app(
            state=state,
            market_data=provider,
            ips_config=state.ips_config,
        )
        server = make_server("127.0.0.1", 0, app.server)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        running.append((server, thread))
        return f"http://127.0.0.1:{server.server_port}", state

    yield _serve
    for server, thread in running:
        server.shutdown()
        thread.join()


@pytest.fixture
def failures(page: Page) -> list[str]:
    """Collect every server error and uncaught page error."""
    found: list[str] = []
    page.on(
        "response",
        lambda r: (
            found.append(f"{r.status} {r.url}") if r.status >= 500 else None
        ),
    )
    page.on("pageerror", lambda error: found.append(str(error)))
    return found


def _open(page: Page, url: str) -> None:
    page.goto(url, timeout=_LOAD_MS)
    page.wait_for_selector("#market-data-apply", state="attached")
    wait_until_usable(page)
    # Survives a redraw in place, and is gone after a page load.
    page.evaluate("window.sameDocument = true")


def _same_document(page: Page) -> bool:
    return page.evaluate("window.sameDocument === true")


def _override_spot(page: Page, *, value: str | None) -> None:
    """Review and confirm a spot override, or with no value, clear it."""
    disclosure = page.locator("details.market-data-override-controls")
    if disclosure.get_attribute("open") is None:
        disclosure.locator("summary").click()
    page.click("#market-data-target")
    page.locator(".dash-dropdown-option", has_text="Spot").first.click()
    if value is None:
        page.get_by_text("Clear my override").click()
    else:
        page.fill("#market-data-value", value)
        page.fill("#market-data-reason", "a bad print")
    page.click("#market-data-review")
    page.wait_for_selector("#market-data-confirm-row:not([hidden])")
    page.click("#market-data-apply")


class TestTheHeaderFollowsAnEdit:
    def test_an_override_is_listed_without_a_page_load(
        self,
        page: Page,
        serve: Callable[[MarketDataProvider], tuple[str, ProgramState]],
        failures: list[str],
    ) -> None:
        url, _ = serve(make_provider())
        _open(page, f"{url}/design")
        assert "Override active" not in page.inner_text(_HEADER)

        _override_spot(page, value="4900")

        page.wait_for_selector(f"{_HEADER} >> text=Override active")
        assert "the feed says" in page.inner_text(_HEADER)
        assert "Reason given: a bad print." in page.inner_text(_HEADER)
        assert _same_document(page)

        _override_spot(page, value=None)

        page.wait_for_function(
            "!document.querySelector('#chrome-slot')"
            ".innerText.includes('Override active')",
        )
        assert _same_document(page)
        assert failures == []


class TestCrossingBetweenPricedAndUnpriced:
    def test_the_page_loads_again_and_nothing_errors(
        self,
        page: Page,
        serve: Callable[[MarketDataProvider], tuple[str, ProgramState]],
        failures: list[str],
    ) -> None:
        """A rate but no chain: your spot is all that can price the book."""
        url, _ = serve(FedProvider(chains={}, rates={"DGS1": FRED_PCT}))
        _open(page, f"{url}/design")
        assert page.locator(_PRICED_ONLY).count() == 0

        _override_spot(page, value="4900")

        page.wait_for_selector(_PRICED_ONLY, state="attached")
        assert not _same_document(page)
        assert "PRICING FEED DOWN: no option chain" in page.inner_text(_HEADER)

        page.evaluate("window.sameDocument = true")
        _override_spot(page, value=None)

        page.wait_for_selector(_PRICED_ONLY, state="detached")
        page.wait_for_selector("#market-data-apply", state="attached")
        assert not _same_document(page)
        assert "nothing is priced" in page.inner_text(_HEADER)
        assert "Something went wrong" not in page.inner_text("body")
        assert failures == []


class TestAMonitorPageOpenedBeforeALotStoppedPricing:
    def test_a_dial_loads_it_again_and_nothing_old_stays(
        self,
        page: Page,
        serve: Callable[[MarketDataProvider], tuple[str, ProgramState]],
        failures: list[str],
        tmp_path: Path,
    ) -> None:
        url, state = serve(make_provider())
        page.goto(f"{url}/monitor", timeout=_LOAD_MS)
        open_sections(page)
        page.wait_for_selector("#scenario-numbers")
        assert "vol points nets" in page.inner_text(".scenario-explorer")
        page.evaluate("window.sameDocument = true")

        # A third lot the chain does not list, with no fill to price it.
        record = replace(
            state.record,
            legs=(*state.record.legs, held_lot(_UNLISTED)),
        )
        incoming = tmp_path / "incoming"
        incoming.mkdir()
        write_book(incoming, record)
        state.import_portfolio(incoming / STATE_FILENAME, confirm=True)
        assert state.portfolio.unpriced_legs
        page.fill("#qty-input", "900")

        # The reloaded page has its sections closed again.
        page.wait_for_selector(
            ".scenario-explorer .unpriced-note",
            state="attached",
        )
        assert not _same_document(page)
        open_sections(page)
        body = page.inner_text("body")
        assert "vol points nets" not in body
        assert "1 lot is not priced" in page.inner_text(_HEADER)
        # The cards say what the open lot leaves out: every reading is unread.
        assert "Not measured: " in page.inner_text("#section-standing")
        assert failures == []
