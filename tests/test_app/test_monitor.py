"""Tests for the real /monitor page: agreement, callbacks, and no-IPS.

Follows the ``live_app_url``/``browser``/``page`` fixture pattern from
``conftest.py`` (``werkzeug.serving.make_server`` + Playwright, not
``dash.testing``'s selenium-based fixtures — see that module's docstring
for why). This module needs its own module-scoped fixture rather than the
shared ``live_app_url`` because it needs a *real* IPS config (the shared
fixture deliberately loads a missing path to get ``ips_config=None``) and
needs to hand back ``state``/``app`` handles the shared fixture doesn't
expose.
"""

from __future__ import annotations

import dataclasses
import re
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from dash.development.base_component import Component
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from deltadewa import __version__
from deltadewa.analysis.base import PortfolioAnalyzer
from deltadewa.analysis.convexity_band import grade_convexity
from deltadewa.analysis.crash_repricing import (
    CrashShock,
    crash_hedge_value,
    gross_quantity,
    hedge_value,
)
from deltadewa.analysis.drawdown import grade_crash_loss
from deltadewa.analysis.hedge_efficiency import EfficiencyVerdict
from deltadewa.analysis.monitor_scenario import ScenarioResult, build_scenario
from deltadewa.analysis.pricing_resolution import OverrideKind
from deltadewa.app.factory import ProgramDashApp, create_app
from deltadewa.app.pages import monitor
from deltadewa.clock import days_between
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.formatters.values import format_date, format_multiple
from deltadewa.ips_config import IpsConvexity, IpsDrawdown
from deltadewa.marketdata import StaticProvider
from deltadewa.reporting import compliance_sections as compliance_module
from deltadewa.reporting.compliance_sections import (
    compliance_sections_at_ips_anchor,
)
from deltadewa.reporting.program_report import build_ips_compliance
from deltadewa.state import ProgramState
from tests.clock_helpers import days_from_today
from tests.layout_helpers import collect_text
from tests.state_helpers import FlatFeedState

from .conftest import open_sections

if TYPE_CHECKING:
    from collections.abc import Iterator

    from playwright.sync_api import Browser, Page

_PAGE_LOAD_TIMEOUT_MS = 10_000
_EXAMPLE_IPS_YAML = (
    Path(__file__).parent.parent.parent / "config" / "ips.example.yaml"
)  # #245: real config/ips.yaml is gitignored; use the tracked example.
_NUMBER_RE = re.compile(r"[+-]?\$[+-]?[\d,]+(?:\.\d+)?")


@dataclass
class MonitorAppHandle:
    """Everything a monitor-page test needs: URL, state, and app handles."""

    url: str
    state: ProgramState
    app: ProgramDashApp
    export_dir: Path


def _parse_dollar_amount(text: str) -> float:
    """Parse a dollar figure from *text*, sign-order-agnostic.

    ``format_money`` puts the sign ahead of the dollar sign
    (``"-$12,300"``, ``"+$45,000"``), so a bare digit-only regex would
    silently drop it.
    """
    match = _NUMBER_RE.search(text)
    if match is None:
        msg = f"No dollar figure found in {text!r}"
        raise AssertionError(msg)
    raw = match.group()
    negative = "-" in raw
    digits = raw.replace("$", "").replace("+", "").replace("-", "")
    value = float(digits.replace(",", ""))
    return -value if negative else value


def _find_component(node: object, component_id: str) -> Component | None:
    """Recursively find a Dash component by *component_id* in a layout tree."""
    if isinstance(node, Component):
        if getattr(node, "id", None) == component_id:
            return node
        return _find_component(getattr(node, "children", None), component_id)
    if isinstance(node, (list, tuple)):
        for child in node:
            found = _find_component(child, component_id)
            if found is not None:
                return found
    return None


def _find_by_class(node: object, class_name: str) -> Component | None:
    """Recursively find the first component whose ``className`` matches."""
    if isinstance(node, Component):
        if getattr(node, "className", None) == class_name:
            return node
        return _find_by_class(getattr(node, "children", None), class_name)
    if isinstance(node, (list, tuple)):
        for child in node:
            found = _find_by_class(child, class_name)
            if found is not None:
                return found
    return None


def _find_all_by_class(node: object, class_name: str) -> list[Component]:
    """Recursively find every component whose ``className`` matches."""
    found: list[Component] = []
    if isinstance(node, Component):
        if getattr(node, "className", None) == class_name:
            found.append(node)
        found.extend(
            _find_all_by_class(getattr(node, "children", None), class_name),
        )
    elif isinstance(node, (list, tuple)):
        for child in node:
            found.extend(_find_all_by_class(child, class_name))
    return found


def _hrefs(node: object) -> list[str]:
    """Every fragment ``href`` (``#...``) in *node*'s tree, in order."""
    hrefs: list[str] = []
    if isinstance(node, Component):
        href = getattr(node, "href", None)
        if isinstance(href, str) and href.startswith("#"):
            hrefs.append(href)
        hrefs.extend(_hrefs(getattr(node, "children", None)))
    elif isinstance(node, (list, tuple)):
        for child in node:
            hrefs.extend(_hrefs(child))
    return hrefs


def _classnames_in_document_order(node: object) -> list[str]:
    """Every component's ``className`` in the tree, in document order.

    #357 wraps each panel's ``safe_render`` output in its own anchor
    ``html.Div`` (``section_nav.section_wrapper``) so a degraded panel
    still has somewhere for its TOC link to land — one extra, class-less
    layer between the page and each panel's own class. A className check
    against ``layout.children`` directly would stop seeing panels once
    they're nested a level deeper; this walks the whole tree instead, so
    the ordering assertion survives that wrapper.
    """
    classnames: list[str] = []
    if isinstance(node, Component):
        class_name = getattr(node, "className", None)
        if isinstance(class_name, str):
            classnames.append(class_name)
        classnames.extend(
            _classnames_in_document_order(getattr(node, "children", None)),
        )
    elif isinstance(node, (list, tuple)):
        for child in node:
            classnames.extend(_classnames_in_document_order(child))
    return classnames


def _app_with_spot(
    tmp_path: Path,
    *,
    book_spot: float,
    market_spot: float | None,
) -> ProgramDashApp:
    """Build a minimal /monitor app with a real IPS and a chosen spot pair.

    *market_spot* is the index close the provider caches (``None`` caches
    none). It never prices anything.
    """
    state = FlatFeedState.load(
        tmp_path,
        ips_path=_EXAMPLE_IPS_YAML,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    state.set_market(spot_price=book_spot)
    state.add_position(
        strike_price=book_spot * 0.9,
        maturity_date=days_from_today(180),
        quantity=10,
        option_type=OptionType.PUT,
    )
    spot_prices = {} if market_spot is None else {"SPX": market_spot}
    market_data = StaticProvider(spot_prices=spot_prices, vix=18.0)
    return create_app(
        state=state,
        market_data=market_data,
        ips_config=state.ips_config,
    )


def _app_with_convexity_band(
    tmp_path: Path,
    *,
    band: str,
) -> ProgramDashApp:
    """Build a /monitor app whose IPS convexity band is forced pass/fail.

    Measures the book's *own* crash convexity first, then places the IPS
    band above it (``band="above"`` — the book is under-hedged, forcing a
    FAIL) or straddling it (``band="around"`` — forcing a PASS). Deriving
    the band from the measured value, rather than asserting against the
    IPS example's own 10-20% band, is what keeps this fixture correct
    however Batch 4 (or any future change) moves that band — see
    CLAUDE.md's clock/fixture notes on not pinning a test to a policy
    value that is itself expected to move.
    """
    state = FlatFeedState.load(
        tmp_path,
        ips_path=_EXAMPLE_IPS_YAML,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    state.set_market(spot_price=5000.0)
    # 5,000 shares against 10 puts keeps carry comfortably within the
    # example IPS's 1% budget (~0.5%) regardless of which way the
    # convexity band is forced below — otherwise a forced-PASS convexity
    # band could still read overall FAIL on the carry row alone.
    state.set_underlying_quantity(5_000.0)
    state.add_position(
        strike_price=4500.0,
        maturity_date=days_from_today(180),
        quantity=10,
        option_type=OptionType.PUT,
    )
    market_data = StaticProvider(spot_prices={"SPX": 5000.0}, vix=18.0)
    ips_config = state.ips_config
    assert ips_config is not None
    measured_pct = PortfolioAnalyzer(
        state.portfolio,
    ).calculate_crash_convexity_pct(CrashShock.from_ips(ips_config.convexity))
    if band == "above":
        target_min_pct = measured_pct + 5.0
        target_max_pct = measured_pct + 10.0
    else:
        target_min_pct = measured_pct - 5.0
        target_max_pct = measured_pct + 5.0
    # The vega band is derived from the book the same way, and for the same
    # reason (#409): vega sufficiency is now a third compliance row, so a
    # fixture that only forces the convexity band would read FAIL on vega
    # whichever way convexity was forced — and "a passing book" would no
    # longer be what this fixture builds. Straddling the measured reading
    # keeps the pass/fail under the caller's `band` argument, where the
    # tests expect it.
    measured_vega_pct = PortfolioAnalyzer(
        state.portfolio,
    ).calculate_vega_sufficiency_pct()
    # And the drawdown tolerance (#547), always clear of the measured loss:
    # the convexity band is the one thing `band` forces.
    loss_pct = grade_crash_loss(state.portfolio, ips_config).loss_pct
    assert loss_pct is not None
    forced_ips_config = dataclasses.replace(
        ips_config,
        drawdown=IpsDrawdown(max_tolerance_pct=loss_pct + 5.0),
        convexity=dataclasses.replace(
            ips_config.convexity,
            target_min_pct=target_min_pct,
            target_max_pct=target_max_pct,
        ),
        vega=dataclasses.replace(
            ips_config.vega,
            sufficiency_min_pct=measured_vega_pct - 1.0,
            sufficiency_max_pct=measured_vega_pct + 1.0,
        ),
    )
    return create_app(
        state=state,
        market_data=market_data,
        ips_config=forced_ips_config,
    )


def _app_with_expired_long_put(tmp_path: Path) -> ProgramDashApp:
    """Build a /monitor app whose book holds one already-expired long put.

    Mirrors ``_app_with_convexity_band``'s carry-budget headroom (5,000
    shares vs. the live put) so the compliance verdict stays legible, plus
    a second long put already past its maturity — the #375 fixture for
    the compliance strip's expired-leg caveat.
    """
    state = FlatFeedState.load(
        tmp_path,
        ips_path=_EXAMPLE_IPS_YAML,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    state.set_market(spot_price=5000.0)
    state.set_underlying_quantity(5_000.0)
    state.add_position(
        strike_price=4500.0,
        maturity_date=days_from_today(180),
        quantity=10,
        option_type=OptionType.PUT,
    )
    state.add_position(
        strike_price=4000.0,
        maturity_date=days_from_today(-5),
        quantity=5,
        option_type=OptionType.PUT,
    )
    market_data = StaticProvider(spot_prices={"SPX": 5000.0}, vix=18.0)
    return create_app(
        state=state,
        market_data=market_data,
        ips_config=state.ips_config,
    )


def _assert_renders_cleanly(page: Page, url: str) -> None:
    """Load *url* and assert no client-side error or leaked traceback."""
    js_errors: list[str] = []
    page.on("pageerror", lambda exc: js_errors.append(str(exc)))

    page.goto(url, timeout=_PAGE_LOAD_TIMEOUT_MS)
    page.wait_for_selector("#react-entry-point", timeout=_PAGE_LOAD_TIMEOUT_MS)

    assert js_errors == []
    root_content = page.inner_html("#react-entry-point")
    assert root_content.strip() != ""
    assert "Traceback" not in page.content()


@pytest.fixture(scope="module")
def monitor_app(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[MonitorAppHandle]:
    """Boot a real /monitor app (with a real IPS + a mixed-leg book)."""
    export_dir = tmp_path_factory.mktemp("monitor_app")
    state = FlatFeedState.load(
        export_dir,
        ips_path=_EXAMPLE_IPS_YAML,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    state.set_market(spot_price=5000.0)
    # Mixed legs: long puts plus a covered call, so the all-legs-vs-
    # long-puts-only distinction between crash_value_curve and
    # compute_crash_convexity is actually exercised. The call is small
    # enough that the book still costs theta: one that earns it has no
    # hedge-efficiency ratio (#588).
    state.add_position(
        strike_price=4500.0,
        maturity_date=datetime.now(tz=UTC) + timedelta(days=180),
        quantity=10,
        option_type=OptionType.PUT,
    )
    state.add_position(
        strike_price=5500.0,
        maturity_date=datetime.now(tz=UTC) + timedelta(days=90),
        quantity=-1,
        option_type=OptionType.CALL,
    )
    market_data = StaticProvider(spot_prices={"SPX": 5000.0}, vix=18.0)
    app = create_app(
        state=state,
        market_data=market_data,
        ips_config=state.ips_config,
    )

    server = make_server("127.0.0.1", 0, app.server)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield MonitorAppHandle(
            url=f"http://127.0.0.1:{server.server_port}",
            state=state,
            app=app,
            export_dir=export_dir,
        )
    finally:
        server.shutdown()
        thread.join()


@pytest.fixture(scope="module")
def monitor_app_paid_gain(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[MonitorAppHandle]:
    """Boot a real /monitor app whose long put has an entry_premium set.

    ``ProgramState.add_position``/``OptionPortfolio.add_position`` don't
    expose ``entry_premium`` as a kwarg, so — matching the pattern used
    elsewhere in the suite (e.g. ``tests/test_persistence.py``) — it's set
    directly on the position after creation. This gives ``gain_basis`` a
    ``"paid"`` value, exercising the branch ``monitor_app``'s fixture
    (whose long put has no ``entry_premium``, hence always ``"unknown"``)
    cannot reach.
    """
    export_dir = tmp_path_factory.mktemp("monitor_app_paid_gain")
    state = FlatFeedState.load(
        export_dir,
        ips_path=_EXAMPLE_IPS_YAML,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    state.set_market(spot_price=5000.0)
    state.add_position(
        strike_price=4500.0,
        maturity_date=datetime.now(tz=UTC) + timedelta(days=180),
        quantity=10,
        option_type=OptionType.PUT,
    )
    state.portfolio.positions[-1].entry_premium = 100.0
    market_data = StaticProvider(spot_prices={"SPX": 5000.0}, vix=18.0)
    app = create_app(
        state=state,
        market_data=market_data,
        ips_config=state.ips_config,
    )

    server = make_server("127.0.0.1", 0, app.server)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield MonitorAppHandle(
            url=f"http://127.0.0.1:{server.server_port}",
            state=state,
            app=app,
            export_dir=export_dir,
        )
    finally:
        server.shutdown()
        thread.join()


@pytest.fixture(scope="module")
def monitor_app_conforming(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[MonitorAppHandle]:
    """Boot a real /monitor app whose book is a conforming protective put.

    Unlike ``monitor_app`` (puts + a short call, no underlying set — off
    -shape by construction), this sets an underlying quantity, so #261's
    shape notice has a quiet case to be tested against too.
    """
    export_dir = tmp_path_factory.mktemp("monitor_app_conforming")
    state = FlatFeedState.load(
        export_dir,
        ips_path=_EXAMPLE_IPS_YAML,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    state.set_market(spot_price=5000.0)
    state.set_underlying_quantity(1_000.0)
    state.add_position(
        strike_price=4500.0,
        maturity_date=datetime.now(tz=UTC) + timedelta(days=180),
        quantity=10,
        option_type=OptionType.PUT,
    )
    market_data = StaticProvider(spot_prices={"SPX": 5000.0}, vix=18.0)
    app = create_app(
        state=state,
        market_data=market_data,
        ips_config=state.ips_config,
    )

    server = make_server("127.0.0.1", 0, app.server)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield MonitorAppHandle(
            url=f"http://127.0.0.1:{server.server_port}",
            state=state,
            app=app,
            export_dir=export_dir,
        )
    finally:
        server.shutdown()
        thread.join()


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


class TestMonitorRenders:
    """The real /monitor page must boot and render without error."""

    def test_renders_cleanly(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        _assert_renders_cleanly(page, f"{monitor_app.url}/monitor")


class TestASignedChangeReadsAsAVerb:
    """A loss is "loses $X", never "a loss of -$X" (#652)."""

    @pytest.mark.parametrize(
        ("value", "words"),
        [
            (-12_000.0, "loses $12.0K"),
            (12_000.0, "gains $12.0K"),
            (0.0, "gains $0.00"),
        ],
    )
    def test_the_sign_is_the_verb(self, value: float, words: str) -> None:
        assert monitor._gains_or_loses(value) == words


class TestSliderTooltips:
    """Slider values must stay visible while dragging, not just on hover.

    A structural (non-Playwright) check on ``render()``'s own component
    tree — no browser needed to confirm the tooltip config is set.
    """

    def test_spot_and_vol_sliders_report_always_visible(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        layout = monitor.render(monitor_app.app)

        for slider_id in ("spot-slider", "vol-slider"):
            slider = _find_component(layout, slider_id)
            assert slider is not None, f"{slider_id} not found in layout"
            assert slider.tooltip["always_visible"] is True


def _big_number_label_titles(layout: object) -> dict[str, str | None]:
    """Every ``.big-number-label`` span's text -> its ``title``, in order.

    Used only to assert a hover definition exists and says something
    specific — not to pin the exact wording, which would make the test
    brittle to a copyedit.
    """
    labels = _find_all_by_class(layout, "big-number-label")
    return {
        getattr(label, "children", None): getattr(label, "title", None)
        for label in labels
    }


class TestScenarioNumberTooltips:
    """#315: hover definitions on the five scenario-numbers headline figures.

    A returning operator/partner needs to re-load context without
    re-reading the source — each label's own ``title=`` (the existing,
    established idiom on this page: Offset ratio already had one) is
    the memory aid; the value spans keep their separate, unrelated
    precision tooltip.
    """

    def test_every_headline_label_has_a_hover_definition(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        layout = monitor.render(monitor_app.app)

        titles = _big_number_label_titles(layout)
        expected_labels = {
            "Hedge value (shocked)",
            "Hedge gain",
            "Underlying loss",
            "Net",
            "Offset ratio",
        }
        assert expected_labels <= titles.keys()
        for label in expected_labels:
            title = titles[label]
            assert title, f"{label!r} has no hover definition"

    def test_hedge_gain_tooltip_names_the_roll_plan_as_the_action_signal(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """The issue's own example: a big loss here, away from the crash
        scenario, is normal decay/rally erosion, not a reason to act on
        its own -- and the tooltip has to say what *does* decide that.
        """
        layout = monitor.render(monitor_app.app)

        titles = _big_number_label_titles(layout)
        hedge_gain_title = titles["Hedge gain"]
        assert hedge_gain_title is not None
        assert "roll plan" in hedge_gain_title.lower()

    def test_label_tooltip_is_independent_of_the_value_tooltip(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """The label's definition and the value's precision figure are
        two different elements with two different title=s -- confirming
        adding the former didn't clobber the latter.
        """
        layout = monitor.render(monitor_app.app)

        value_span = _find_component(layout, "hedge-value-shocked")
        assert value_span is not None
        assert "$" in (value_span.title or "")


class TestBasisChip:
    """Main plan mechanism 3: /monitor names its basis, shared with PLANNING."""

    def test_crash_scenario_header_shows_the_basis_chip(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        layout = monitor.render(monitor_app.app)

        assert "basis: crash-skew (IPS anchor)" in str(layout)


class TestSectionNav:
    """#357: /monitor gets the same "jump to" TOC idiom as /design, flat."""

    def test_toc_links_every_section_in_render_order(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        layout = monitor.render(monitor_app.app)

        toc = _find_by_class(layout, "section-nav")
        assert toc is not None
        assert _hrefs(toc) == [
            "#action-queue",
            "#section-compliance",
            "#section-crash-scenario",
            "#section-roll-status",
            "#section-position-detail",
            "#section-market-data",
        ]

    def test_h1_carries_the_shared_top_anchor(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        layout = monitor.render(monitor_app.app)

        assert _find_component(layout, "page-top") is not None


class TestMarketDataSection:
    """A4: /monitor shows the Market data view, read-only and collapsed."""

    def test_it_is_collapsed_and_has_no_controls(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        layout = monitor.render(monitor_app.app)

        details = _find_by_class(layout, "collapsible market-data-details")
        assert details is not None
        assert type(details).__name__ == "Details"
        assert not getattr(details, "open", False)
        assert _find_component(layout, "market-data-apply") is None
        assert _find_component(layout, "market-data-target") is None

    def test_the_collapsed_summary_is_the_answer(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """Read without opening it, and asked only once."""
        layout = monitor.render(monitor_app.app)

        details = _find_by_class(layout, "collapsible market-data-details")
        assert details is not None
        summary = collect_text(details.children[0])
        assert summary.startswith(
            "Market data What is the book priced on?   Prices from",
        )
        body = collect_text(details.children[1:])
        assert "What is the book priced on?" not in body

    def test_one_heading_and_one_toc_link(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """N8a: one heading (the page's), not a heading + a <summary>."""
        layout = monitor.render(monitor_app.app)

        def titles(node: object) -> list[str]:
            found: list[str] = []
            if isinstance(node, Component):
                children = getattr(node, "children", None)
                if (
                    type(node).__name__ in {"H2", "H3", "Summary"}
                    and children == "Market data"
                ):
                    found.append(children)
                found.extend(titles(children))
            elif isinstance(node, (list, tuple)):
                for child in node:
                    found.extend(titles(child))
            return found

        assert titles(layout) == ["Market data"]
        toc = _find_by_class(layout, "section-nav")
        assert _hrefs(toc).count("#section-market-data") == 1


class TestComplianceStrip:
    """#298: /monitor's one-line IPS compliance strip.

    Structural checks on ``render()``'s own component tree — a FAIL book
    must not be able to render the page without ``id="compliance-strip"``
    present, per the issue's acceptance criterion, which this asserts
    structurally rather than by pinning a rendered string.
    """

    def test_a_failing_book_cannot_render_monitor_without_the_strip(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_convexity_band(tmp_path, band="above")

        layout = monitor.render(app)

        strip = _find_component(layout, "compliance-strip")
        assert strip is not None
        text = str(strip)
        assert "FAIL" in text
        assert "Crash convexity" in text

    def test_a_passing_book_renders_a_pass_strip(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_convexity_band(tmp_path, band="around")

        layout = monitor.render(app)

        strip = _find_component(layout, "compliance-strip")
        assert strip is not None
        text = str(strip)
        assert "PASS" in text
        assert "FAIL" not in text

    def test_the_pass_line_names_every_metric_it_graded(
        self,
        tmp_path: Path,
    ) -> None:
        """#409: the PASS sentence is derived from the rows, not written.

        The old wording enumerated "carry and crash convexity" as a
        literal, which stayed narrowly true while ``build_ips_compliance``
        silently omitted a third banded IPS metric. Asserting against the
        rows themselves — rather than against a pinned sentence — is what
        makes this catch the *next* omission rather than only this one.
        """
        app = _app_with_convexity_band(tmp_path, band="around")
        ips_config = app.ips_config
        assert ips_config is not None
        sections = compliance_sections_at_ips_anchor(
            app.program_state.portfolio,
            ips_config,
        )
        compliance = build_ips_compliance(*sections)

        layout = monitor.render(app)
        strip = _find_component(layout, "compliance-strip")

        assert strip is not None
        text = str(strip)
        assert compliance.rows  # a PASS over nothing would prove nothing
        for row in compliance.rows:
            first_word = row.metric.split()[0].lower()
            assert first_word in text.lower(), (
                f"the PASS line does not name the {row.metric!r} row"
            )

    def test_expired_leg_caveat_present_when_book_has_one(
        self,
        tmp_path: Path,
    ) -> None:
        """#375: the strip names an expired long put excluded from convexity."""
        app = _app_with_expired_long_put(tmp_path)

        layout = monitor.render(app)

        strip = _find_component(layout, "compliance-strip")
        assert strip is not None
        text = str(strip)
        assert "Convexity excludes 1 expired leg" in text
        assert "4,000 PUT" in text

    def test_expired_leg_caveat_absent_when_book_has_none(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """The other direction: no caveat when nothing was excluded."""
        layout = monitor.render(monitor_app.app)

        strip = _find_component(layout, "compliance-strip")
        assert strip is not None
        assert "Convexity excludes" not in str(strip)

    def test_strip_is_present_before_the_scenario_explorer(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """The strip must not be scrollable-past before the rest loads."""
        layout = monitor.render(monitor_app.app)
        classes_in_order = _classnames_in_document_order(layout)

        assert "compliance-strip" in classes_in_order
        assert "scenario-explorer" in classes_in_order
        assert classes_in_order.index(
            "compliance-strip",
        ) < classes_in_order.index("scenario-explorer")

    def test_dials_never_change_the_compliance_strip(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector(
            "#compliance-strip",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        before_strip = page.inner_text("#compliance-strip")
        before_numbers = page.inner_text("#scenario-numbers")

        spot_slider = page.locator('#spot-slider [role="slider"]')
        spot_slider.focus()
        for _ in range(5):
            page.keyboard.press("ArrowLeft")
        page.wait_for_function(
            "(before) => document.getElementById('scenario-numbers')"
            ".innerText !== before",
            arg=before_numbers,
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        assert page.inner_text("#compliance-strip") == before_strip


class TestPanelIsolation:
    """#363: a raise in one panel's analysis calls must not blank the page.

    Structural checks on ``render()``'s own component tree, per the
    issue's acceptance criterion ("a structural test — not a string
    match"): each check monkeypatches one of ``monitor.py``'s own
    module-level names — the same names its panel-builder closures call
    — to raise, then confirms the failing panel's known component ids
    are gone while every other panel's ids are still present.
    """

    def test_scenario_explorer_failure_leaves_other_panels_intact(
        self,
        monkeypatch: pytest.MonkeyPatch,
        monitor_app: MonitorAppHandle,
    ) -> None:
        def _raise(*_args: object, **_kwargs: object) -> ScenarioResult:
            msg = "synthetic scenario failure"
            raise RuntimeError(msg)

        monkeypatch.setattr(monitor, "build_scenario", _raise)

        layout = monitor.render(monitor_app.app)

        # The failing panel's own components are gone...
        assert _find_component(layout, "spot-slider") is None
        assert _find_component(layout, "payoff-curve") is None
        assert _find_component(layout, "cost-panel") is None
        # ...every other panel is still present...
        assert _find_component(layout, "shape-notice") is not None
        assert _find_component(layout, "compliance-strip") is not None
        assert "Roll status" in str(layout)
        assert "Position detail" in str(layout)
        # ...and the failure is visible on the page, not only in the log.
        assert "Something went wrong" in str(layout)

    def test_decisions_panel_failure_leaves_other_panels_intact(
        self,
        monkeypatch: pytest.MonkeyPatch,
        monitor_app: MonitorAppHandle,
    ) -> None:
        def _raise(*_args: object, **_kwargs: object) -> None:
            msg = "synthetic monetization failure"
            raise RuntimeError(msg)

        monkeypatch.setattr(monitor, "build_monetization_plan", _raise)

        layout = monitor.render(monitor_app.app)

        assert _find_component(layout, "monetization-panel") is None
        assert _find_component(layout, "compliance-strip") is not None
        assert _find_component(layout, "spot-slider") is not None
        assert "Position detail" in str(layout)
        assert "Something went wrong" in str(layout)

    def test_shared_crash_convexity_call_degrades_both_its_panels(
        self,
        monkeypatch: pytest.MonkeyPatch,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """The #362 shape: the crash-convexity call itself raises.

        ``compute_crash_convexity`` (via
        ``compliance_sections.compliance_sections_at_ips_anchor``) is called
        independently by both the compliance strip and the scenario
        explorer's cost panel — each inside its own ``safe_render``
        closure — so *both* degrade here, and correctly so: neither
        panel has a real convexity figure to show. Decisions and
        position detail don't touch this call and stay intact.
        """

        def _raise(*_args: object, **_kwargs: object) -> None:
            msg = "synthetic crash convexity failure"
            raise RuntimeError(msg)

        monkeypatch.setattr(
            compliance_module,
            "compute_crash_convexity",
            _raise,
        )

        layout = monitor.render(monitor_app.app)

        assert _find_component(layout, "compliance-strip") is None
        assert _find_component(layout, "spot-slider") is None
        assert _find_component(layout, "shape-notice") is not None
        assert "Roll status" in str(layout)
        assert "Position detail" in str(layout)
        assert "Something went wrong" in str(layout)

    def test_shared_call_failing_degrades_only_its_own_panels(
        self,
        monkeypatch: pytest.MonkeyPatch,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """assess_market_environment is called independently by two panels.

        Each panel's own call sits inside its own ``safe_render`` closure
        (#363's isolation), so the decisions section and the Market data
        section degrade independently. The compliance strip reads only the
        priced book, and the scenario explorer, shape notice and position
        table call none of it.
        """

        def _raise(*_args: object, **_kwargs: object) -> None:
            msg = "synthetic market-data failure"
            raise RuntimeError(msg)

        monkeypatch.setattr(monitor, "assess_market_environment", _raise)

        layout = monitor.render(monitor_app.app)

        assert _find_component(layout, "monetization-panel") is None
        # The heading and its answer line stand outside the guard, and the
        # answer says it was not checked rather than answering.
        details = _find_by_class(layout, "collapsible market-data-details")
        assert details is not None
        assert "Could not be read" in collect_text(details.children[0])
        assert "panel-notice" in str(details.children[1:])
        assert _find_component(layout, "compliance-strip") is not None
        assert _find_component(layout, "shape-notice") is not None
        assert _find_component(layout, "spot-slider") is not None
        assert "Position detail" in str(layout)

    def test_value_error_renders_incomplete_text_not_a_traceback(
        self,
        monkeypatch: pytest.MonkeyPatch,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """A structural ValueError degrades to plain text, per panel_guard."""

        def _raise(*_args: object, **_kwargs: object) -> None:
            raise ValueError("crash skew anchor delta is not bracketed")

        monkeypatch.setattr(monitor, "evaluate_roll_status", _raise)

        layout = monitor.render(monitor_app.app)

        assert "crash skew anchor delta is not bracketed" in str(layout)
        assert "Traceback" not in str(layout)
        assert _find_component(layout, "spot-slider") is not None

    def test_degraded_panels_keep_their_toc_anchor(
        self,
        monkeypatch: pytest.MonkeyPatch,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """#357: a panel's TOC anchor lives on a wrapper outside its own
        ``safe_render`` closure — see ``section_nav``'s module docstring
        on why /monitor needs this (unlike /design, where the heading
        itself always renders). This is the test that pins it: even
        with ``build_scenario`` raising and the Crash scenario panel
        fully degraded, its ``section-crash-scenario`` anchor — the
        target of the TOC's "Crash scenario" link — must still be
        reachable on the page.
        """

        def _raise(*_args: object, **_kwargs: object) -> ScenarioResult:
            msg = "synthetic scenario failure"
            raise RuntimeError(msg)

        monkeypatch.setattr(monitor, "build_scenario", _raise)

        layout = monitor.render(monitor_app.app)

        # The panel itself degraded (same assertion the sibling test above
        # makes)...
        assert _find_component(layout, "payoff-curve") is None
        assert "Something went wrong" in str(layout)
        # ...but its anchor is still there for the TOC link to land on.
        assert _find_component(layout, "section-crash-scenario") is not None


class TestExpiredLegDoesNotBreakMonitor:
    """#362 + #363 together: the live-droplet incident, reproduced and fixed.

    An expired leg used to take out the compliance strip, the scenario
    explorer, and the weekly digest with one ``ValueError`` from the
    crash-skew wing solve. #362 fixes the root cause — the wing solve no
    longer raises for a non-positive tenor — so this confirms /monitor
    renders every panel *normally* with an expired leg in the book: not
    merely that a degraded panel is visible (that's ``TestPanelIsolation``
    above), but that no panel needs to degrade at all.
    """

    def test_book_with_an_expired_leg_renders_every_panel(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_spot(tmp_path, book_spot=5000.0, market_spot=5000.0)
        # An invented lot far from the money and already past its expiry.
        app.program_state.add_position(
            strike_price=150.0,
            maturity_date=days_from_today(-10),
            quantity=1,
            option_type=OptionType.PUT,
        )

        layout = monitor.render(app)

        assert "Something went wrong" not in str(layout)
        assert _find_component(layout, "compliance-strip") is not None
        assert _find_component(layout, "spot-slider") is not None
        assert "Roll status" in str(layout)
        assert "Position detail" in str(layout)


class TestOneSpotLine:
    """A2: one spot everywhere, and no page cross-checks it.

    The index-close cross-check is on ``/health`` alone: even a divergent
    index close puts no second figure on the page.
    """

    def test_it_names_the_priced_close(self, tmp_path: Path) -> None:
        app = _app_with_spot(tmp_path, book_spot=5000.0, market_spot=5250.0)
        session = app.program_state.resolution.spot.session

        text = str(monitor.render(app))

        assert (
            f"Book SPX spot: 5,000.00, the index level at the "
            f"{format_date(session)} "
            "close. The shocks below move from it." in text
        )
        assert "vs book" not in text
        assert "5,250" not in text

    def test_an_override_is_named_as_yours(self, tmp_path: Path) -> None:
        app = _app_with_spot(tmp_path, book_spot=5000.0, market_spot=None)
        app.program_state.set_input_override(
            OverrideKind.SPOT, 4900.0, confirm=True, reason="the close is wrong"
        )

        text = str(monitor.render(app))

        assert "Book SPX spot: 4,900.00, your override of the feed's." in (text)


class TestAgreement:
    """The rendered hedge value must match crash_hedge_value exactly."""

    def test_hedge_value_shocked_matches_crash_hedge_value(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector(
            "#hedge-value-shocked",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        # Visible text is now a 3-s.f. compact figure; the exact value
        # (what used to be the visible inner_text) lives in the ``title``
        # tooltip attribute — see Prompt E decision 1.
        title_text = page.get_attribute("#hedge-value-shocked", "title")
        assert title_text is not None
        displayed_value = _parse_dollar_amount(title_text)

        ips_config = monitor_app.state.ips_config
        assert ips_config is not None
        expected = crash_hedge_value(
            monitor_app.state.portfolio,
            shock=CrashShock.from_ips(ips_config.convexity),
        )

        assert displayed_value == pytest.approx(expected, abs=0.01)


class TestCallbacksFireAndReturnValues:
    """Each dial must actually change what's rendered, not just re-render."""

    def test_vol_slider_reshapes_curve_and_updates_numbers(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector("#payoff-curve", timeout=_PAGE_LOAD_TIMEOUT_MS)

        # The hedge-value trace: the net is unmeasured on this book, which
        # holds no underlying (#591), so it cannot show a vol move.
        before_numbers = page.inner_text("#scenario-numbers")
        before_curve = page.evaluate(
            "() => document.querySelector("
            "'#payoff-curve .js-plotly-plot').data[1].y",
        )

        slider = page.locator('#vol-slider [role="slider"]')
        slider.focus()
        for _ in range(5):
            page.keyboard.press("ArrowRight")
        page.wait_for_function(
            "(before) => document.getElementById('scenario-numbers')"
            ".innerText !== before",
            arg=before_numbers,
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        after_numbers = page.inner_text("#scenario-numbers")
        after_curve = page.evaluate(
            "() => document.querySelector("
            "'#payoff-curve .js-plotly-plot').data[1].y",
        )

        assert after_numbers != before_numbers
        assert after_curve != before_curve

    def test_qty_input_changes_curve_not_just_numbers(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """Regression: underlying_loss/net now scale with quantity (item c).

        Before this change the curve only depended on the vol dial (hedge
        value alone doesn't scale with quantity); now net/underlying_loss
        do, so the curve must reshape when only the quantity dial moves.
        """
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector("#payoff-curve", timeout=_PAGE_LOAD_TIMEOUT_MS)

        before_curve = page.evaluate(
            "() => document.querySelector("
            "'#payoff-curve .js-plotly-plot').data[0].y",
        )

        qty_input = page.locator("#qty-input")
        qty_input.fill("500")
        qty_input.press("Tab")
        page.wait_for_function(
            "(before) => JSON.stringify(document.querySelector("
            "'#payoff-curve .js-plotly-plot').data[0].y) !== "
            "JSON.stringify(before)",
            arg=before_curve,
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        after_curve = page.evaluate(
            "() => document.querySelector("
            "'#payoff-curve .js-plotly-plot').data[0].y",
        )

        assert after_curve != before_curve

    def test_spot_slider_updates_scenario_numbers(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector("#payoff-curve", timeout=_PAGE_LOAD_TIMEOUT_MS)

        before = page.inner_text("#scenario-numbers")

        slider = page.locator('#spot-slider [role="slider"]')
        slider.focus()
        for _ in range(5):
            page.keyboard.press("ArrowLeft")
        page.wait_for_function(
            "(before) => document.getElementById('scenario-numbers')"
            ".innerText !== before",
            arg=before,
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        after = page.inner_text("#scenario-numbers")
        assert after != before

    def test_qty_input_updates_scenario_numbers(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector("#payoff-curve", timeout=_PAGE_LOAD_TIMEOUT_MS)

        before = page.inner_text("#scenario-numbers")

        qty_input = page.locator("#qty-input")
        qty_input.fill("500")
        qty_input.press("Tab")
        page.wait_for_function(
            "(before) => document.getElementById('scenario-numbers')"
            ".innerText !== before",
            arg=before,
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        after = page.inner_text("#scenario-numbers")
        assert after != before


class TestCostSection:
    """The dollar annual-carry figure must be correct and dial-invariant."""

    def test_carry_theta_annual_matches_build_scenario(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector(
            "#carry-theta-annual",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        # Visible text is now a 3-s.f. compact figure; the exact value
        # lives in the ``title`` tooltip attribute — see Prompt E
        # decision 1.
        title_text = page.get_attribute("#carry-theta-annual", "title")
        assert title_text is not None
        displayed_value = _parse_dollar_amount(title_text)

        ips_config = monitor_app.state.ips_config
        assert ips_config is not None
        result = build_scenario(
            monitor_app.state.portfolio,
            ips_config,
            spot_pct=ips_config.convexity.crash_scenario_pct,
            vol_points=ips_config.convexity.crash_vol_shock,
            quantity=monitor_app.state.portfolio.underlying_quantity,
        )

        # The figure is a magnitude, and the word says which way it points:
        # "earned" for a gain, nothing for a cost. It rounds to a dollar.
        theta = result.carry.theta_annual
        assert displayed_value == pytest.approx(abs(theta), abs=1.0)
        assert ("earned" in title_text) is bool(theta > 0)

    def test_cost_panel_band_bar_matches_within_budget(
        self,
        page: Page,
        monitor_app_conforming: MonitorAppHandle,
    ) -> None:
        page.goto(
            f"{monitor_app_conforming.url}/monitor",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        open_sections(page)
        page.wait_for_selector("#cost-panel", timeout=_PAGE_LOAD_TIMEOUT_MS)

        ips_config = monitor_app_conforming.state.ips_config
        assert ips_config is not None
        result = build_scenario(
            monitor_app_conforming.state.portfolio,
            ips_config,
            spot_pct=ips_config.convexity.crash_scenario_pct,
            vol_points=ips_config.convexity.crash_vol_shock,
            quantity=monitor_app_conforming.state.portfolio.underlying_quantity,
        )

        marker_class = page.get_attribute(
            "#cost-panel .band-marker",
            "class",
        )
        assert marker_class is not None
        expected_modifier = (
            "band-marker--within"
            if result.carry.within_budget
            else "band-marker--outside"
        )
        assert expected_modifier in marker_class

    def test_a_book_with_no_underlying_draws_no_carry_bar(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """No notional, so no share: no bar is drawn, and it says why (#607)."""
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector("#cost-panel", timeout=_PAGE_LOAD_TIMEOUT_MS)

        text = page.inner_text("#cost-panel")

        assert "not measured: the book holds no underlying" in text
        assert page.locator("#cost-panel .band-marker").count() == 0

    def test_qty_dial_changes_cost_panel_but_not_dollar_carry(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector(
            "#carry-theta-annual",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        before_theta = page.inner_text("#carry-theta-annual")
        before_cost_panel = page.inner_text("#cost-panel")

        qty_input = page.locator("#qty-input")
        qty_input.fill("500")
        qty_input.press("Tab")
        page.wait_for_function(
            "(before) => document.getElementById('cost-panel')"
            ".innerText !== before",
            arg=before_cost_panel,
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        after_theta = page.inner_text("#carry-theta-annual")
        after_cost_panel = page.inner_text("#cost-panel")

        # The dollar figure is byte-identical; the percent-of-notional
        # line (part of the same panel) is what actually moved.
        assert after_theta == before_theta
        assert after_cost_panel != before_cost_panel

    def test_spot_and_vol_dials_never_change_dollar_carry(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector(
            "#carry-theta-annual",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        before_theta = page.inner_text("#carry-theta-annual")

        before_numbers = page.inner_text("#scenario-numbers")
        spot_slider = page.locator('#spot-slider [role="slider"]')
        spot_slider.focus()
        for _ in range(5):
            page.keyboard.press("ArrowLeft")
        page.wait_for_function(
            "(before) => document.getElementById('scenario-numbers')"
            ".innerText !== before",
            arg=before_numbers,
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        assert page.inner_text("#carry-theta-annual") == before_theta

        before_numbers = page.inner_text("#scenario-numbers")
        vol_slider = page.locator('#vol-slider [role="slider"]')
        vol_slider.focus()
        for _ in range(5):
            page.keyboard.press("ArrowRight")
        page.wait_for_function(
            "(before) => document.getElementById('scenario-numbers')"
            ".innerText !== before",
            arg=before_numbers,
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        assert page.inner_text("#carry-theta-annual") == before_theta


class TestHedgeEfficiencySentence:
    """Part X #5/#15 on /monitor: one sentence, not a sixth headline.

    Driven by calling ``_efficiency_sentence`` directly rather than through
    a browser — it is a pure function of a ``ScenarioResult``, so a live
    page would only slow down what it can already prove. The one thing that
    genuinely needs the page (that the sentence is *in* the cost panel and
    moves with the dials) is the last test in this class.
    """

    @staticmethod
    def _scenario(
        handle: MonitorAppHandle,
        *,
        spot_pct: float | None = None,
    ) -> ScenarioResult:
        ips_config = handle.state.ips_config
        assert ips_config is not None
        return build_scenario(
            handle.state.portfolio,
            ips_config,
            spot_pct=(
                ips_config.convexity.crash_scenario_pct
                if spot_pct is None
                else spot_pct
            ),
            vol_points=ips_config.convexity.crash_vol_shock,
            quantity=handle.state.portfolio.underlying_quantity,
        )

    @staticmethod
    def _sentence(
        result: ScenarioResult,
        *,
        convexity_pct: float | None = 100.0,
        convexity_target_min_pct: float | None = 0.0,
        vega_sufficiency_pct: float | None = 100.0,
        vega_sufficiency_min_pct: float = 0.0,
    ) -> str:
        """Call ``_efficiency_sentence`` with safely in-band book facts.

        Defaults keep convexity/vega well clear of their floors, so a
        test that isn't exercising the "cheap but too small" combination
        (#304) never accidentally triggers its caveat text. Returns the
        rendered ``<p>``'s text content directly, since it is always a
        single paragraph (the caveat is appended into the same sentence,
        never a second ``<p>`` — see that function's docstring).
        """
        # The sentence reads the referee's grading, so the fixture builds one
        # from the (reading, floor) pair these tests are written in terms of.
        convexity = (
            None
            if convexity_pct is None or convexity_target_min_pct is None
            else grade_convexity(
                convexity_pct,
                IpsConvexity(
                    crash_scenario_pct=-25.0,
                    target_min_pct=convexity_target_min_pct,
                    target_max_pct=1_000.0,
                    cliff_threshold_days=180,
                    cliff_review_days=90,
                    cliff_urgent_days=30,
                    crash_vol_shock=0.15,
                    skew_steepening=0.0,
                    skew_reference_delta=0.10,
                    crash_floor_reported=True,
                    efficiency_min_ratio=3.0,
                    efficiency_max_ratio=6.0,
                ),
                at_shock_pct=-25.0,
            )
        )
        return str(
            monitor._efficiency_sentence(
                result,
                convexity=convexity,
                vega_sufficiency_pct=vega_sufficiency_pct,
                vega_sufficiency_min_pct=vega_sufficiency_min_pct,
            ).children,
        )

    def test_states_the_ratio_and_its_verdict(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        result = self._scenario(monitor_app)
        text = self._sentence(result)

        assert "as a multiple of a year's carry" in text
        assert result.efficiency.verdict.value.lower() in text

    def test_names_the_scenario_not_just_the_ratio(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """The figure is scenario-local, so the sentence has to say so.

        Otherwise a reader who has moved the spot dial to -5% reads a much
        smaller ratio as if it were the program's headline efficiency.
        """
        result = self._scenario(monitor_app, spot_pct=-5.0)
        text = self._sentence(result)

        assert "-5.0% SPX scenario" in text

    def test_quotes_the_ips_band_not_a_hardcoded_one(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        result = self._scenario(monitor_app)
        text = self._sentence(result)
        ips_config = monitor_app.state.ips_config
        assert ips_config is not None

        assert (
            f"{ips_config.convexity.efficiency_min_ratio:g}-"
            f"{ips_config.convexity.efficiency_max_ratio:g}\u00d7 band"
        ) in text

    def test_zero_carry_says_why_rather_than_printing_a_number(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """An undefined ratio must never render as 0.00x or n/a."""
        result = self._scenario(monitor_app)
        no_carry = dataclasses.replace(
            result,
            efficiency=dataclasses.replace(
                result.efficiency,
                ratio=None,
                verdict=None,
            ),
        )

        text = self._sentence(no_carry)

        assert "no denominator" in text
        assert "band" not in text
        assert not re.search(r"\d[\u2013-]\d+(?:\.\d+)?\u00d7", text)

    def test_negative_payoff_is_not_dressed_up_as_a_small_ratio(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """A hedge that loses in the crash reads as that, not as "poor"."""
        result = self._scenario(monitor_app)
        losing = dataclasses.replace(
            result,
            efficiency=dataclasses.replace(
                result.efficiency,
                ratio=-0.5,
                crash_payoff=-50_000.0,
                verdict=EfficiencyVerdict.POOR,
            ),
        )

        text = self._sentence(losing)

        assert "loses" in text
        assert "$-" not in text

    def test_below_band_says_below_not_against(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """#304: a POOR reading must say which side of the band it's on."""
        result = self._scenario(monitor_app)
        poor = dataclasses.replace(
            result,
            efficiency=dataclasses.replace(
                result.efficiency,
                ratio=1.0,
                verdict=EfficiencyVerdict.POOR,
                band_min_ratio=3.0,
                band_max_ratio=6.0,
            ),
        )

        text = self._sentence(poor)

        assert "below the IPS 3-6\u00d7 band" in text
        assert "against" not in text

    def test_in_band_says_within_not_against(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """#304: an ACCEPTABLE reading genuinely is "against" the band."""
        result = self._scenario(monitor_app)
        acceptable = dataclasses.replace(
            result,
            efficiency=dataclasses.replace(
                result.efficiency,
                ratio=4.5,
                verdict=EfficiencyVerdict.ACCEPTABLE,
                band_min_ratio=3.0,
                band_max_ratio=6.0,
            ),
        )

        text = self._sentence(acceptable)

        assert "within the IPS 3-6\u00d7 band" in text
        assert "against" not in text

    def test_above_band_states_the_multiple_not_against(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """#304: a ratio far above a 3-6x band must not read "against" it.

        "Against" implies in-band. The sentence must instead say how far
        above the ceiling the reading is.
        """
        result = self._scenario(monitor_app)
        attractive = dataclasses.replace(
            result,
            efficiency=dataclasses.replace(
                result.efficiency,
                ratio=14.19,
                verdict=EfficiencyVerdict.ATTRACTIVE,
                band_min_ratio=3.0,
                band_max_ratio=6.0,
            ),
        )

        text = self._sentence(attractive)

        assert "against" not in text
        assert "above the IPS 3-6\u00d7 band, at 2.36\u00d7 its ceiling" in text

    def test_cheap_but_too_small_when_convexity_is_short(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """#304: an extreme ratio from a tiny, under-hedged book."""
        result = self._scenario(monitor_app)
        attractive = dataclasses.replace(
            result,
            efficiency=dataclasses.replace(
                result.efficiency,
                ratio=14.19,
                verdict=EfficiencyVerdict.ATTRACTIVE,
                band_min_ratio=3.0,
                band_max_ratio=6.0,
            ),
        )

        text = self._sentence(
            attractive,
            convexity_pct=8.0,
            convexity_target_min_pct=10.0,
        )

        assert "price is low because the book is small" in text
        assert "crash convexity is below its target band" in text
        assert "Low, but too small" in text

    def test_cheap_but_too_small_when_vega_is_short(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        result = self._scenario(monitor_app)
        attractive = dataclasses.replace(
            result,
            efficiency=dataclasses.replace(
                result.efficiency,
                ratio=14.19,
                verdict=EfficiencyVerdict.ATTRACTIVE,
                band_min_ratio=3.0,
                band_max_ratio=6.0,
            ),
        )

        text = self._sentence(
            attractive,
            vega_sufficiency_pct=0.8,
            vega_sufficiency_min_pct=1.5,
        )

        assert "price is low because the book is small" in text
        assert "vega sufficiency is below its floor" in text

    def test_no_caveat_when_attractive_and_everything_in_band(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        result = self._scenario(monitor_app)
        attractive = dataclasses.replace(
            result,
            efficiency=dataclasses.replace(
                result.efficiency,
                ratio=14.19,
                verdict=EfficiencyVerdict.ATTRACTIVE,
                band_min_ratio=3.0,
                band_max_ratio=6.0,
            ),
        )

        text = self._sentence(attractive)

        assert "price is low because the book is small" not in text

    def test_no_caveat_when_short_but_not_attractive(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """The caveat is specific to ATTRACTIVE — POOR is already the flag."""
        result = self._scenario(monitor_app)
        acceptable = dataclasses.replace(
            result,
            efficiency=dataclasses.replace(
                result.efficiency,
                ratio=4.5,
                verdict=EfficiencyVerdict.ACCEPTABLE,
                band_min_ratio=3.0,
                band_max_ratio=6.0,
            ),
        )

        text = self._sentence(
            acceptable,
            convexity_pct=8.0,
            convexity_target_min_pct=10.0,
        )

        assert "price is low because the book is small" not in text

    def test_sentence_is_in_the_cost_panel_and_moves_with_the_spot_dial(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector("#cost-panel", timeout=_PAGE_LOAD_TIMEOUT_MS)

        before = page.inner_text("#cost-panel")
        assert "as a multiple of a year's carry" in before

        spot_slider = page.locator('#spot-slider [role="slider"]')
        spot_slider.focus()
        for _ in range(5):
            page.keyboard.press("ArrowRight")
        page.wait_for_function(
            "(before) => document.getElementById('cost-panel')"
            ".innerText !== before",
            arg=before,
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        assert page.inner_text("#cost-panel") != before

    def test_dial_path_at_defaults_equals_the_composer_scorecard(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """#442: /monitor's efficiency and the scorecard's are one number.

        The opening render and the dial callback (after the spot dial moves
        and Reset puts it back) both start from ``ips_anchor_dials``, the
        same dials ``scorecard`` grades the composer with, so the efficiency
        figure the cost panel prints at defaults is the scorecard's.
        """
        from deltadewa.app.compliance import scorecard

        ips_config = monitor_app.state.ips_config
        assert ips_config is not None
        expected = scorecard(monitor_app.state.portfolio, ips_config)
        assert expected.efficiency.ratio is not None
        figure = format_multiple(expected.efficiency.ratio, places=2)

        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector("#cost-panel", timeout=_PAGE_LOAD_TIMEOUT_MS)
        assert figure in page.inner_text("#cost-panel")

        before = page.inner_text("#cost-panel")
        spot_slider = page.locator('#spot-slider [role="slider"]')
        spot_slider.focus()
        for _ in range(5):
            page.keyboard.press("ArrowRight")
        page.wait_for_function(
            "(before) => document.getElementById('cost-panel')"
            ".innerText !== before",
            arg=before,
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        assert figure not in page.inner_text("#cost-panel")

        page.click("#reset-button")
        page.wait_for_function(
            "(figure) => document.getElementById('cost-panel')"
            ".innerText.includes(figure)",
            arg=figure,
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        assert figure in page.inner_text("#cost-panel")

    def test_stays_a_sentence_not_a_sixth_headline(
        self,
        page: Page,
        monitor_app_conforming: MonitorAppHandle,
    ) -> None:
        """M2.4's through-line: /monitor must read legibly cold.

        The ratio is a bridge between the cost and payoff sections, not a
        competing headline — so it gets no ``big-number`` and no band bar of
        its own. Pinned because "just make it a gauge" is the natural drift.
        """
        page.goto(
            f"{monitor_app_conforming.url}/monitor",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        open_sections(page)
        page.wait_for_selector("#cost-panel", timeout=_PAGE_LOAD_TIMEOUT_MS)

        efficiency_line = page.locator(
            "#cost-panel p", has_text="as a multiple of a year's carry"
        )
        assert efficiency_line.count() == 1
        assert efficiency_line.locator(".big-number").count() == 0
        assert efficiency_line.locator(".band-bar").count() == 0
        # The carry bar is the panel's only band bar, before and after.
        assert page.locator("#cost-panel .band-bar").count() == 1


class TestMonetizationUnavailableState:
    """The monetization panel must say "unknown", never a fake "0%"."""

    def test_unknown_gain_basis_shows_explicit_sentence_not_na(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """monitor_app's long put has no entry_premium -> gain_basis is
        "unknown", so the panel must name that explicitly, never "n/a".
        """
        long_puts = [
            p for p in monitor_app.state.portfolio.positions if p.quantity > 0
        ]
        assert long_puts
        assert all(p.entry_premium is None for p in long_puts)

        _assert_renders_cleanly(page, f"{monitor_app.url}/monitor")
        open_sections(page)
        page.wait_for_selector(
            "#monetization-panel",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        panel_text = page.inner_text("#monetization-panel")
        assert "n/a" not in panel_text
        assert "can't be evaluated" in panel_text

    def test_paid_gain_basis_shows_real_percentages(
        self,
        page: Page,
        monitor_app_paid_gain: MonitorAppHandle,
    ) -> None:
        """With entry_premium set, gain_basis is "paid" and real numbers
        (not the unavailable sentence) render.
        """
        long_puts = [
            p
            for p in monitor_app_paid_gain.state.portfolio.positions
            if p.quantity > 0
        ]
        assert long_puts
        assert all(p.entry_premium is not None for p in long_puts)

        _assert_renders_cleanly(page, f"{monitor_app_paid_gain.url}/monitor")
        open_sections(page)
        page.wait_for_selector(
            "#monetization-panel",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        panel_text = page.inner_text("#monetization-panel")
        assert "can't be evaluated" not in panel_text
        assert "Current hedge gain" in panel_text
        assert "%" in panel_text


class TestScenarioLocalGuard:
    """No dial may reach a ProgramState mutator."""

    def test_dials_never_mutate_state_or_write_exports(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        before_dirty = monitor_app.state.dirty
        before_files = set(monitor_app.export_dir.iterdir())

        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector("#payoff-curve", timeout=_PAGE_LOAD_TIMEOUT_MS)

        vol_slider = page.locator('#vol-slider [role="slider"]')
        vol_slider.focus()
        for _ in range(4):
            page.keyboard.press("ArrowRight")

        spot_slider = page.locator('#spot-slider [role="slider"]')
        spot_slider.focus()
        for _ in range(4):
            page.keyboard.press("ArrowLeft")

        qty_input = page.locator("#qty-input")
        qty_input.fill("1234")
        qty_input.press("Tab")

        page.wait_for_timeout(500)

        assert monitor_app.state.dirty == before_dirty
        after_files = set(monitor_app.export_dir.iterdir())
        assert after_files == before_files


class TestCollapsedPositionTable:
    """The position-detail table: collapsed by default, a plain ledger."""

    def test_starts_collapsed(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page, skip="position-detail")
        page.wait_for_selector(
            "details.position-detail",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        assert page.get_attribute("details.position-detail", "open") is None

    def test_expands_on_summary_click(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page, skip="position-detail")
        page.wait_for_selector(
            "details.position-detail summary",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        page.click("details.position-detail summary")

        assert page.get_attribute("details.position-detail", "open") is not None

    def test_row_matches_portfolio_position(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page, skip="position-detail")
        page.wait_for_selector(
            "details.position-detail summary",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        page.click("details.position-detail summary")
        page.wait_for_selector(
            ".position-detail-table tbody tr",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        portfolio = monitor_app.state.portfolio
        position = portfolio.positions[0]
        row = page.locator(".position-detail-table tbody tr").first
        cells = row.locator("td")

        assert (
            cells.nth(0).inner_text() == f"{position.option.strike_price:,.0f}"
        )
        assert cells.nth(1).inner_text() == position.option.option_type.value
        assert cells.nth(2).inner_text() == (
            format_date(position.option.maturity_date)
        )
        # days_between(), not raw subtraction (#267): the fixture's
        # maturity_date carries today's time-of-day, and subtracting it
        # from the midnight valuation_date floors a day short exactly
        # like the bug #182 fixed in the app itself — the panel renders
        # DTE via days_between(), so the test must compute it the same
        # way to avoid a time-of-day-dependent flake.
        expected_dte = days_between(
            portfolio.valuation_date,
            position.option.maturity_date,
        )
        assert cells.nth(3).inner_text() == f"{expected_dte}"
        assert cells.nth(4).inner_text() == f"{position.quantity:,.0f}"

        expected_value = hedge_value(portfolio, positions=[position])
        title = cells.nth(5).get_attribute("title")
        assert title is not None
        # signed_currency rounds to the nearest whole dollar.
        assert _parse_dollar_amount(title) == pytest.approx(
            expected_value,
            abs=1.0,
        )

    def test_footer_totals_reconcile_with_hedge_value(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """#337: the total row, not a sum of the rendered row strings."""
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page, skip="position-detail")
        page.wait_for_selector(
            "details.position-detail summary",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        page.click("details.position-detail summary")
        page.wait_for_selector(
            ".position-detail-table tfoot tr",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        portfolio = monitor_app.state.portfolio
        footer_cells = page.locator(
            ".position-detail-table tfoot tr td",
        )

        # monitor_app's book is long 10 puts and short 1 call (#334-style
        # mixed leg fixture) -- a real long/short mix, not a coincidental
        # net that would pass even if the sides were silently netted.
        long_contracts, short_contracts = gross_quantity(
            portfolio.positions,
        )
        assert long_contracts == 10
        assert short_contracts == -1
        quantity_text = footer_cells.nth(1).inner_text()
        assert f"Long {long_contracts:,.0f}" in quantity_text
        assert f"short {abs(short_contracts):,.0f}" in quantity_text

        expected_total = hedge_value(portfolio)
        title = footer_cells.nth(2).get_attribute("title")
        assert title is not None
        assert _parse_dollar_amount(title) == pytest.approx(
            expected_total,
            abs=1.0,
        )


class TestPageFooter:
    """#359: the version stamp is the page's own last element.

    Previously nested inside scenario_explorer, styled identically to
    the surrounding financial prose — easy to render correctly and still
    be missed by a human scanning the page. Now the true last child of
    the page, after Position detail, in its own footer style.
    """

    def test_footer_is_the_last_top_level_child(
        self,
        monitor_app: MonitorAppHandle,
    ) -> None:
        layout = monitor.render(monitor_app.app)

        last_child = layout.children[-1]
        assert getattr(last_child, "className", None) == "page-footer"
        assert f"Running v{__version__}" in str(last_child)

    def test_footer_visible_regardless_of_position_detail_state(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector(".page-footer", timeout=_PAGE_LOAD_TIMEOUT_MS)
        assert page.locator(".page-footer").is_visible()

        page.click("details.position-detail summary")

        assert page.locator(".page-footer").is_visible()


class TestShapeNotice:
    """#261: the shape guard, restored — quiet unless the book is off-shape."""

    def test_non_conforming_book_shows_the_notice(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """``monitor_app``'s book has puts but no underlying set."""
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector(
            ".shape-notice",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        text = page.locator(".shape-notice").inner_text()
        assert "No underlying position to protect" in text

    def test_conforming_book_is_quiet(
        self,
        page: Page,
        monitor_app_conforming: MonitorAppHandle,
    ) -> None:
        page.goto(
            f"{monitor_app_conforming.url}/monitor",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        open_sections(page)
        # #react-entry-point is the pre-render mount point — it exists in
        # the raw HTML shell before the pathname callback populates the
        # page, so waiting on it alone races the client-side render (the
        # same trap TestNoIpsRender's comment above documents, and the one
        # the clock-shift-probe memory flags). The notice div is empty
        # here (CSS hides it via .shape-notice:empty), so the default
        # visible-wait would time out — wait for it merely attached
        # instead, which is what "the route callback has actually run"
        # means for a div with no visible content.
        page.wait_for_selector(
            ".shape-notice",
            state="attached",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        # An empty <div> is still in the DOM (a fixed id for the
        # book-version-driven callback on /design; harmless here) — CSS
        # hides it via .shape-notice:empty, so it must not be visible.
        assert page.locator(".shape-notice").count() == 1
        assert not page.locator(".shape-notice").is_visible()
        assert "Portfolio shape:" not in page.content()


class TestNoIpsRender:
    """With no IPS loaded, /monitor must show the no-policy state only."""

    def test_shows_no_ips_message_and_no_dials(
        self,
        page: Page,
        live_app_url: str,
    ) -> None:
        page.goto(f"{live_app_url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        # Wait for the actual rendered message, not just the mount point:
        # #react-entry-point exists in the raw HTML shell before React
        # hydrates, so waiting on it alone races the client-side render
        # (this is what let this test flake under load — see the
        # clock-shift-probe memory).
        page.wait_for_selector(
            ".no-ips-message",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        content = page.content()
        assert "no ips policy" in content.lower()
        assert page.locator("#spot-slider").count() == 0
        assert page.locator("#vol-slider").count() == 0
        assert page.locator("#qty-input").count() == 0
        assert page.locator("#payoff-curve").count() == 0


class TestSectionsOpenedByAReader:
    """9c.5: the panels start closed, and work once opened."""

    def test_the_chart_fills_its_section_once_opened(
        self,
        page: Page,
        monitor_app: MonitorAppHandle,
    ) -> None:
        """A chart drawn while hidden must not stay at a default width."""
        page.set_viewport_size({"width": 1400, "height": 900})
        page.goto(f"{monitor_app.url}/monitor", timeout=_PAGE_LOAD_TIMEOUT_MS)
        page.wait_for_selector(
            "#payoff-curve .js-plotly-plot",
            state="attached",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        assert not page.locator("#payoff-curve").is_visible()

        open_sections(page)
        page.wait_for_function(
            "() => { const box = document.querySelector('#payoff-curve');"
            " const svg = box.querySelector('.main-svg');"
            " return svg && box.clientWidth > 0 && Math.abs("
            "svg.getBoundingClientRect().width - box.clientWidth) < 2; }",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
