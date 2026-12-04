"""The quarterly checklist names places that exist (9c.6, B9).

Every page address in ``docs/quarterly-review.md`` must land on an element the
page really renders: a partner follows them with no one to ask.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from deltadewa.app.factory import create_app
from deltadewa.app.pages import design, monitor
from tests.feed_fixtures import make_provider
from tests.review_helpers import review_state

_DOC = Path(__file__).parent.parent / "docs" / "quarterly-review.md"
_LINK = re.compile(r"`(/monitor|/design)#([a-z0-9-]+)`")
_PAGES = {"/monitor": monitor, "/design": design}


def _ids(node: Any, found: set[str]) -> set[str]:
    if isinstance(node, list | tuple):
        for child in node:
            _ids(child, found)
    elif node is not None and not isinstance(node, str | int | float):
        if isinstance(getattr(node, "id", None), str):
            found.add(node.id)
        _ids(getattr(node, "children", None), found)
    return found


def test_every_page_link_has_its_anchor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))
    state = review_state(tmp_path)
    app = create_app(
        state=state,
        market_data=make_provider(),
        ips_config=state.ips_config,
    )
    links = set(_LINK.findall(_DOC.read_text(encoding="utf-8")))
    assert {page for page, _ in links} == set(_PAGES)
    rendered = {
        path: _ids(page.render(app), set()) for path, page in _PAGES.items()
    }

    missing = [
        f"{path}#{anchor}"
        for path, anchor in sorted(links)
        if anchor not in rendered[path]
    ]

    assert missing == []
