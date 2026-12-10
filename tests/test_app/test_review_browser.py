"""The quarterly review in a real browser (9c.6, B7).

Only a browser shows that the queue's link opens the form, that the choices
reach the callback through their pattern-matched ids, and that the queue and
the compliance strip follow the confirm. The book and the chain are
invented.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

import pytest
from werkzeug.serving import make_server

from deltadewa.analysis.pricing_resolution import OverrideKind
from deltadewa.app.factory import create_app
from tests.feed_fixtures import make_provider
from tests.review_helpers import review_state

from .conftest import open_sections, wait_until_usable

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from playwright.sync_api import Page

    from deltadewa.state import ProgramState

_LOAD_MS = 30_000
_FORM = "#section-quarterly-review"


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))


@pytest.fixture
def served(tmp_path: Path) -> Iterator[tuple[str, ProgramState]]:
    state = review_state(tmp_path)
    app = create_app(
        state=state,
        market_data=make_provider(),
        ips_config=state.ips_config,
    )
    server = make_server("127.0.0.1", 0, app.server)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", state
    server.shutdown()
    thread.join()


@pytest.fixture
def failures(page: Page) -> list[str]:
    found: list[str] = []
    page.on(
        "response",
        lambda r: (
            found.append(f"{r.status} {r.url}") if r.status >= 500 else None
        ),
    )
    page.on("pageerror", lambda error: found.append(str(error)))
    return found


def _accept_everything(page: Page) -> int:
    """Choose Accept, with words, on every breach the form lists."""
    breaches = page.locator(f"{_FORM} .review-breach").all()
    for breach in breaches:
        breach.get_by_text("Accept", exact=True).click()
        inputs = breach.locator("input[type=text]")
        inputs.nth(0).fill("an invented reason")
        inputs.nth(1).fill("something invented")
    return len(breaches)


class TestTheReview:
    def test_a_queue_link_opens_it_and_one_confirm_records_it(
        self,
        page: Page,
        served: tuple[str, ProgramState],
        failures: list[str],
    ) -> None:
        url, state = served
        page.goto(f"{url}/design", timeout=_LOAD_MS)
        wait_until_usable(page)
        page.wait_for_selector(_FORM)
        assert page.locator(_FORM).get_attribute("open") is None

        page.locator('a[href="/design#section-quarterly-review"]').first.click()
        page.wait_for_selector(f"{_FORM}[open]")
        count = _accept_everything(page)
        assert count, "the invented book must have a breach to decide"
        page.click("#review-check")
        page.wait_for_selector("#review-confirm-row:not([hidden])")
        assert "record 'Accept'" in page.inner_text("#review-text")
        assert state.history is not None
        assert not state.history.decisions_path.exists()

        page.click("#review-confirm")

        page.wait_for_selector("text=Review recorded.")
        page.wait_for_selector(".queue-group--nothing")
        log = state.history.load_reviews()
        assert (len(log.reviews), len(log.decisions)) == (1, count)
        quiet = page.inner_text(".queue-group--nothing")
        assert quiet.count("accepted") >= count
        open_sections(page)
        page.wait_for_selector("#compliance-strip >> text=(accepted")
        strip = page.inner_text("#compliance-strip")
        assert "FAIL" in strip
        assert "Review recorded." in page.inner_text(_FORM)
        assert failures == []

    def test_a_missing_choice_is_said_and_nothing_is_written(
        self,
        page: Page,
        served: tuple[str, ProgramState],
        failures: list[str],
    ) -> None:
        url, state = served
        page.goto(f"{url}/design", timeout=_LOAD_MS)
        wait_until_usable(page)
        page.locator(f"{_FORM} > summary").click()

        page.click("#review-check")

        page.wait_for_selector("#review-status >> text=choose what to do")
        assert page.locator("#review-confirm-row").is_hidden()
        assert state.history is not None
        assert not state.history.decisions_path.exists()
        assert failures == []

    def test_the_form_says_what_each_way_of_leaving_a_breach_does(
        self,
        page: Page,
        served: tuple[str, ProgramState],
        failures: list[str],
    ) -> None:
        url, _state = served
        page.goto(f"{url}/design", timeout=_LOAD_MS)
        wait_until_usable(page)
        page.locator(f"{_FORM} > summary").click()

        text = page.inner_text(_FORM)

        assert "Keep renews the decision already recorded" in text
        assert "Decide later records nothing" in text
        assert failures == []

    def test_clearing_an_override_says_the_feed_prices_the_book_again(
        self,
        page: Page,
        served: tuple[str, ProgramState],
        failures: list[str],
    ) -> None:
        url, state = served
        state.set_input_override(
            OverrideKind.SPOT,
            4000.0,
            confirm=True,
            reason="the close is wrong",
        )
        page.goto(f"{url}/design", timeout=_LOAD_MS)
        wait_until_usable(page)
        page.locator(f"{_FORM} > summary").click()
        page.wait_for_selector(f"{_FORM}[open]")
        for clear in page.locator(
            f"{_FORM} input[type=radio][value=clear]",
        ).all():
            clear.check()
        _accept_everything(page)
        page.click("#review-check")
        page.wait_for_selector("#review-confirm-row:not([hidden])")

        page.click("#review-confirm")

        page.wait_for_selector(
            "text=Override cleared: the book is priced on the feed again.",
        )
        assert failures == []
