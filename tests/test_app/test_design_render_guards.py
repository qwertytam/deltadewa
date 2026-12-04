"""A raise outside a panel's own builder degrades a panel, never /design (#489).

Each case makes one call raise and asserts two things: the notice appears where
that call feeds the page, and nowhere else. A page that survived by degrading
everything would pass a "does not raise" test, so the count and the place are
both pinned. The refresh callbacks and the page-level backstop are driven
through Dash's own HTTP endpoint, because a callback that raises answers with
an error there and leaves the old markup on the screen.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NoReturn

import pytest

from deltadewa.app import factory
from deltadewa.app.pages import design
from deltadewa.app.pages.design import book, page
from deltadewa.app.pages.design.exploration import spot_vol, vega_term
from deltadewa.app.pages.design.planning import compliance as compliance_panel
from deltadewa.app.pages.design.planning import (
    ladder_composer,
    monetization,
)
from deltadewa.app.pages.design.planning import market_data as market_data_panel
from deltadewa.app.pages.design.planning import market_env as market_env_panel
from deltadewa.state import ProgramState

from .test_design import _add_starter_position, _app_with_ips

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from deltadewa.app.factory import ProgramDashApp

_MARKET_PANELS = (
    "plan-market-env-panel",
    "plan-monetization-panel",
)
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


def _by_id(layout: object, element_id: str) -> Any:
    matches = [n for n in _walk(layout) if getattr(n, "id", None) == element_id]
    assert len(matches) == 1, f"{element_id}: {len(matches)} elements"
    return matches[0]


def _error_notices(layout: object) -> list[Any]:
    return [
        n
        for n in _walk(layout)
        if _ERROR_CLASS in (getattr(n, "className", None) or "").split()
    ]


def _ids(layout: object) -> set[str]:
    return {
        n.id for n in _walk(layout) if isinstance(getattr(n, "id", None), str)
    }


@pytest.fixture
def app(tmp_path: Path) -> ProgramDashApp:
    built = _app_with_ips(tmp_path)
    _add_starter_position(built.program_state)
    return built


@pytest.fixture
def healthy_ids(app: ProgramDashApp) -> set[str]:
    layout = design.render(app)
    assert _error_notices(layout) == [], "the book must render clean first"
    return _ids(layout)


class TestOneRaiseDegradesOnlyWhatItFeeds:
    """One case per call the page makes outside a panel's own builder."""

    def test_the_market_assessment(
        self,
        app: ProgramDashApp,
        healthy_ids: set[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        healthy = design.render(app)
        inside_fed_panels = set().union(
            *(_ids(_by_id(healthy, p)) - {p} for p in _MARKET_PANELS),
        )
        monkeypatch.setattr(page, "assess_market_environment", _boom)

        layout = design.render(app)

        # The two panels, and the queue block: it reads the same assessment,
        # and says so in a named line, not by going blank (9c.4). The
        # quarterly review is read off that queue, so it offers no form it
        # could not draw whole (9c.6).
        inside_fed_panels |= _ids(_by_id(healthy, "review-body"))
        assert "could not be drawn" in str(_by_id(layout, "review-body"))
        assert len(_error_notices(layout)) == len(_MARKET_PANELS) + 1
        for panel_id in (*_MARKET_PANELS, "action-queue"):
            assert len(_error_notices(_by_id(layout, panel_id))) == 1
        assert healthy_ids - _ids(layout) <= inside_fed_panels

    def test_the_two_panels_still_share_one_assessment(
        self,
        app: ProgramDashApp,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        real = page.assess_market_environment
        calls: list[None] = []

        def counting(*args: Any) -> Any:
            calls.append(None)
            return real(*args)

        monkeypatch.setattr(page, "assess_market_environment", counting)

        design.render(app)

        assert len(calls) == 1

    @pytest.mark.parametrize(
        ("module", "name", "container_id"),
        [
            (page, "shape_notice_text", "shape-notice"),
            (book, "_render_position_table_logic", "position-table"),
        ],
        ids=["shape-notice", "position-table"],
    )
    def test_a_call_with_its_own_container(
        self,
        app: ProgramDashApp,
        healthy_ids: set[str],
        monkeypatch: pytest.MonkeyPatch,
        module: object,
        name: str,
        container_id: str,
    ) -> None:
        monkeypatch.setattr(module, name, _boom)

        layout = design.render(app)

        assert len(_error_notices(layout)) == 1
        assert len(_error_notices(_by_id(layout, container_id))) == 1
        assert healthy_ids - _ids(layout) == set()

    def test_unlistable_import_files_leave_upload_working(
        self,
        app: ProgramDashApp,
        healthy_ids: set[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(ProgramState, "list_import_candidates", _boom)

        layout = design.render(app)

        assert len(_error_notices(layout)) == 1
        assert _by_id(layout, "import-source-picker").options == []
        assert _by_id(layout, "import-upload") is not None
        assert healthy_ids - _ids(layout) == set()

    def test_a_broken_market_data_view_costs_only_its_panel(
        self,
        app: ProgramDashApp,
        healthy_ids: set[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        healthy = design.render(app)
        inside = _ids(_by_id(healthy, market_data_panel._PANEL_ID))
        monkeypatch.setattr(market_data_panel, "build_market_data", _boom)

        layout = design.render(app)

        assert len(_error_notices(layout)) == 1
        panel = _by_id(layout, market_data_panel._PANEL_ID)
        assert len(_error_notices(panel)) == 1
        # The controls stay: an override can still be reviewed and cleared.
        assert healthy_ids - _ids(layout) <= inside

    def test_an_unreadable_maturity_falls_back_to_the_default_bound(
        self,
        app: ProgramDashApp,
        healthy_ids: set[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(spot_vol, "days_to_max_maturity", _boom)

        layout = design.render(app)

        assert len(_error_notices(layout)) == 1
        slider = _by_id(layout, "explore-spotvol-days-forward")
        assert slider.max == spot_vol._FALLBACK_MAX_DAYS
        assert healthy_ids - _ids(layout) == set()

    def test_a_rung_parser_failure_costs_only_the_composer(
        self,
        app: ProgramDashApp,
        healthy_ids: set[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        healthy = design.render(app)
        inside = _ids(_by_id(healthy, ladder_composer._PANEL_ID))
        monkeypatch.setattr(ladder_composer, "_parse_rungs", _boom)

        layout = design.render(app)

        assert len(_error_notices(layout)) == 1
        panel = _by_id(layout, ladder_composer._PANEL_ID)
        assert len(_error_notices(panel)) == 1
        assert healthy_ids - _ids(layout) <= inside

    def test_bad_maturity_buckets_cost_only_the_vega_term_panel(
        self,
        app: ProgramDashApp,
        healthy_ids: set[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        class _BrokenBuckets:
            from_ips = staticmethod(_boom)

        monkeypatch.setattr(vega_term, "MaturityBuckets", _BrokenBuckets)

        layout = design.render(app)

        assert len(_error_notices(layout)) == 1
        assert healthy_ids - _ids(layout) == set()


def _callback(
    app: ProgramDashApp,
    output_id: str,
    input_id: str,
    input_property: str,
    value: object,
) -> tuple[int, str]:
    """Run one single-output callback the way the browser does."""
    response = app.server.test_client().post(
        "/_dash-update-component",
        json={
            "output": f"{output_id}.children",
            "outputs": {"id": output_id, "property": "children"},
            "inputs": [
                {"id": input_id, "property": input_property, "value": value},
            ],
            "changedPropIds": [f"{input_id}.{input_property}"],
        },
    )
    return response.status_code, response.get_data(as_text=True)


class TestRefreshCallbacksReplaceStaleMarkup:
    """A failed refresh shows a notice; it never leaves the old reading."""

    @pytest.mark.parametrize(
        ("module", "name", "output_id"),
        [
            (book, "_render_position_table_logic", "position-table"),
            (page, "shape_notice_text", "shape-notice"),
            (
                compliance_panel,
                "compliance_sections_at_ips_anchor",
                "plan-compliance-panel",
            ),
            (
                market_data_panel,
                "build_market_data",
                market_data_panel._PANEL_ID,
            ),
            (
                market_env_panel,
                "assess_market_environment",
                "plan-market-env-panel",
            ),
            (
                monetization,
                "assess_market_environment",
                "plan-monetization-panel",
            ),
        ],
        ids=[
            "position-table",
            "shape-notice",
            "compliance",
            "market-data",
            "market-env",
            "monetization",
        ],
    )
    def test_the_refresh_answers_with_a_notice(
        self,
        app: ProgramDashApp,
        monkeypatch: pytest.MonkeyPatch,
        module: object,
        name: str,
        output_id: str,
    ) -> None:
        monkeypatch.setattr(module, name, _boom)

        status, body = _callback(
            app,
            output_id,
            book.BOOK_VERSION_STORE,
            "data",
            1,
        )

        assert status == 200
        assert _ERROR_CLASS in body


class TestTheOverrideTargetRefresh:
    def test_a_failed_refresh_empties_the_options(
        self,
        app: ProgramDashApp,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Old options would offer an override on a gone lot."""
        monkeypatch.setattr(market_data_panel, "target_options", _boom)
        target = market_data_panel._TARGET
        response = app.server.test_client().post(
            "/_dash-update-component",
            json={
                "output": f"{target}.options",
                "outputs": {"id": target, "property": "options"},
                "inputs": [
                    {
                        "id": book.BOOK_VERSION_STORE,
                        "property": "data",
                        "value": 1,
                    },
                ],
                "changedPropIds": [f"{book.BOOK_VERSION_STORE}.data"],
            },
        )

        assert response.status_code == 200
        body = response.get_json()["response"]
        assert body[target]["options"] == []


class TestThePageBackstop:
    """Whatever else a page evaluates, its body is never left blank."""

    @pytest.mark.parametrize("route", ["/design", "/monitor"])
    def test_a_page_that_cannot_be_built_says_so(
        self,
        app: ProgramDashApp,
        monkeypatch: pytest.MonkeyPatch,
        route: str,
    ) -> None:
        monkeypatch.setitem(factory._ROUTES, route, _boom)

        status, body = _callback(
            app,
            "page-content",
            "url",
            "pathname",
            route,
        )

        assert status == 200
        assert "This page could not be built" in body
        assert "deliberately broken" not in body
