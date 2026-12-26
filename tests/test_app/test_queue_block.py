"""The queue block on ``/monitor`` and ``/design`` (9c.4, B1).

The block is the one place either page says "do this". It is not a panel, so
it has no table-of-contents entry, and a raise anywhere in it degrades to a
named line while the rest of the page renders.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NoReturn

import pytest

from deltadewa.analysis.queue_items import Where
from deltadewa.app import queue_block
from deltadewa.app.pages import design, monitor
from deltadewa.reporting import queue_inputs

from .test_design import _add_starter_position, _app_with_ips

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from deltadewa.app.factory import ProgramDashApp

_ERROR_CLASS = "panel-notice--error"


def _boom(*_args: object, **_kwargs: object) -> NoReturn:
    msg = "deliberately broken for this test"
    raise RuntimeError(msg)


def _walk(node: object) -> Iterator[Any]:
    if isinstance(node, list | tuple):
        for child in node:
            yield from _walk(child)
        return
    if node is None or isinstance(node, str | int | float):
        return
    yield node
    yield from _walk(getattr(node, "children", None))


def _block(layout: object) -> Any:
    (found,) = [
        n for n in _walk(layout) if getattr(n, "id", None) == "action-queue"
    ]
    return found


def _text(node: object) -> str:
    return " ".join(n if isinstance(n, str) else "" for n in _walk_text(node))


def _walk_text(node: object) -> Iterator[Any]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, list | tuple):
        for child in node:
            yield from _walk_text(child)
    elif node is not None and not isinstance(node, int | float):
        yield from _walk_text(getattr(node, "children", None))


def _ids(layout: object) -> set[str]:
    return {
        n.id for n in _walk(layout) if isinstance(getattr(n, "id", None), str)
    }


@pytest.fixture
def app(tmp_path: Path) -> ProgramDashApp:
    built = _app_with_ips(tmp_path)
    _add_starter_position(built.program_state)
    return built


@pytest.mark.parametrize("page", [monitor, design], ids=["monitor", "design"])
class TestEveryPageOpensWithTheQueue:
    def test_the_block_is_there_and_says_the_answer(
        self,
        app: ProgramDashApp,
        page: Any,
    ) -> None:
        layout = page.render(app)

        text = _text(_block(layout))
        assert "Does anything need doing?" in text
        assert queue_block.build_queue(app, app.ips_config).summary() in text

    def test_it_comes_before_the_panels(
        self,
        app: ProgramDashApp,
        page: Any,
    ) -> None:
        ids = [
            n.id
            for n in _walk(page.render(app))
            if isinstance(getattr(n, "id", None), str)
        ]

        panel = "section-standing" if page is monitor else "shape-notice"
        assert ids.index("action-queue") < ids.index(panel)

    def test_it_is_not_a_panel_and_the_toc_links_to_it(
        self,
        app: ProgramDashApp,
        page: Any,
    ) -> None:
        text = _text(page.render(app))

        assert "#action-queue" in str(page.render(app).children[1])
        assert text.count("Does anything need doing?") == 1

    def test_a_raise_in_the_block_leaves_the_rest_of_the_page(
        self,
        app: ProgramDashApp,
        monkeypatch: pytest.MonkeyPatch,
        page: Any,
    ) -> None:
        rendered = page.render(app)
        # The quarterly review's fields are read off the queue, so with none
        # it offers no form (9c.6).
        drawn_from_queue = {
            i
            for node in _walk(rendered)
            if getattr(node, "id", None) == "review-body"
            for i in _ids(node) - {"review-body"}
        }
        healthy = _ids(rendered) - {"action-queue"} - drawn_from_queue
        monkeypatch.setattr(queue_block, "assemble_queue", _boom)

        layout = page.render(app)

        block = _block(layout)
        notices = [
            n
            for n in _walk(block)
            if _ERROR_CLASS in (getattr(n, "className", None) or "").split()
        ]
        assert len(notices) == 1
        assert "Something went wrong" in _text(block)
        assert healthy <= _ids(layout)

    def test_a_raise_inside_the_builder_is_named_not_blank(
        self,
        app: ProgramDashApp,
        monkeypatch: pytest.MonkeyPatch,
        page: Any,
    ) -> None:
        monkeypatch.setattr(queue_inputs, "build_action_queue", _boom)

        text = _text(_block(page.render(app)))

        assert "The action queue could not be built (RuntimeError)" in text
        assert "cannot tell you whether anything needs doing" in text
        assert "Nothing needs you" not in text


@pytest.mark.parametrize("page", [monitor, design], ids=["monitor", "design"])
class TestASnapshotThatCouldNotBeRead:
    """9d.3 (#548): the queue says so beside its items, on both pages."""

    def test_the_page_names_the_file(
        self,
        app: ProgramDashApp,
        page: Any,
    ) -> None:
        weekly = app.program_state.state_path.parent / "reports" / "weekly"
        weekly.mkdir(parents=True)
        (weekly / "snapshot-torn.json").write_text("{")

        text = _text(_block(page.render(app)))

        assert (
            "1 weekly snapshot could not be read (snapshot-torn.json)" in text
        )

    def test_a_good_history_says_nothing(
        self,
        app: ProgramDashApp,
        page: Any,
    ) -> None:
        text = _text(_block(page.render(app)))

        assert "could not be read" not in text


class TestEveryAnchorAnItemLinksToExists:
    def test_each_where_is_a_real_design_anchor(
        self,
        app: ProgramDashApp,
    ) -> None:
        ids = _ids(design.render(app))

        for anchor in Where.ALL:
            assert anchor in ids, anchor


class TestAnUnpricedPage:
    @pytest.fixture
    def unpriced(self, tmp_path: Path) -> ProgramDashApp:
        from deltadewa.app.factory import create_app
        from deltadewa.marketdata import (
            default_cache_dir,
            write_cache_manifest,
        )
        from tests.feed_fixtures import (
            FedProvider,
            feed_ips,
            load_state,
            write_book,
        )

        write_cache_manifest(default_cache_dir(), {})
        write_book(tmp_path)
        provider = FedProvider(chains={}, rates={})
        state = load_state(tmp_path, feed_ips(tmp_path), provider)
        return create_app(
            state=state,
            market_data=provider,
            ips_config=state.ips_config,
        )

    @pytest.fixture(autouse=True)
    def _cache(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))

    @pytest.mark.parametrize(
        "page", [monitor, design], ids=["monitor", "design"]
    )
    def test_the_queue_says_what_to_do_and_the_page_does_not_repeat_it(
        self,
        unpriced: ProgramDashApp,
        page: Any,
    ) -> None:
        layout = page.render(unpriced)

        text = _text(layout)
        assert "Restore the pricing feed" in _text(_block(layout))
        assert "PRICING FEED DOWN" in text
        # The instruction is the queue's alone: the page's own notice says
        # why nothing is priced, and nothing else says "do this" (the legend
        # under the queue is the key to the word, not an instruction).
        # The word key is the same kind of key: it defines the word.
        keys = [
            n
            for n in _walk(layout)
            if getattr(n, "className", None) in {"level-legend", "word-key"}
        ]
        outside = (
            text.count("Do this")
            - _text(_block(layout)).count("Do this")
            - sum(_text(key).count("Do this") for key in keys)
        )
        assert outside == 0


class TestTheDesignQueueFollowsAnEdit:
    """Settling a lot must not leave the queue saying "settle this lot"."""

    def test_a_callback_redraws_it_when_the_book_changes(
        self,
        app: ProgramDashApp,
    ) -> None:
        assert any(
            "action-queue-body.children" in key for key in app.callback_map
        ), "no callback redraws the queue on /design"

    def test_the_redraw_is_the_same_markup_the_page_opened_with(
        self,
        app: ProgramDashApp,
    ) -> None:
        opened = _block(design.render(app))

        redrawn = queue_block.queue_body(app, app.ips_config)

        assert _text(redrawn) in _text(opened)

    def test_a_redraw_that_raises_is_a_named_line(
        self,
        app: ProgramDashApp,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(queue_block, "build_queue", _boom)

        redrawn = queue_block.queue_body(app, app.ips_config)

        assert "Something went wrong" in _text(redrawn)
