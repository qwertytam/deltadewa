"""The digest on a phone: four screens or fewer, on every state (12b.2).

The email is read on a phone first. D1's target is that the four zones fit in
four screens, so this renders the HTML of each cold-read state at 390 px wide
(a phone held upright) and counts how many screen heights the page is tall.
A zone that grows past the target fails here, before a partner scrolls it.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Final
from unittest import mock

import pytest

from tests import cold_read

if TYPE_CHECKING:
    from pathlib import Path

    from playwright.sync_api import Browser

#: A phone held upright: CSS pixels, not device pixels.
_WIDTH: Final = 390
_SCREEN: Final = 844
#: D1 decision 6: the target is four phone screens.
MAX_SCREENS: Final = 4


@pytest.mark.parametrize("state", cold_read.STATES)
def test_the_digest_fits_four_phone_screens(
    state: str,
    browser: Browser,
    tmp_path: Path,
) -> None:
    cache = {"DELTADEWA_CACHE_DIR": str(tmp_path / "cache")}
    with mock.patch.dict(os.environ, cache):
        built = cold_read.build(tmp_path / state, state)
    page = browser.new_page(viewport={"width": _WIDTH, "height": _SCREEN})
    try:
        page.set_content(built.digest_html)
        height = page.evaluate("document.documentElement.scrollHeight")
        width = page.evaluate("document.documentElement.scrollWidth")
    finally:
        page.close()

    # Nothing is wider than the screen: no sideways scrolling to read it.
    assert width <= _WIDTH, f"{state}: {width}px wide"
    screens = height / _SCREEN
    assert screens <= MAX_SCREENS, (
        f"{state}: the digest is {screens:.1f} phone screens tall "
        f"({height}px); the target is {MAX_SCREENS}"
    )
