"""#525's acceptance: no input is priced on a typed value on any surface.

The only typed pricing inputs left are the dividend yield and an emergency
override. One invented book is asked of the four surfaces that report on it
(``/monitor``, ``/design``, the weekly digest and ``/health``), each loading
the saved files for itself, as the app and the digest job do.

A typed value hiding anywhere would show in one of three ways, and each is
asked here:

- two surfaces would print different figures for one book;
- changing the feed, and nothing else, would leave a figure where it was;
- with no feed at all there would still be a figure to print.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

import pytest

from deltadewa.analysis.pricing_resolution import OverrideKind
from deltadewa.app.factory import create_app
from deltadewa.app.pages import design, monitor
from deltadewa.clock import program_trading_date
from deltadewa.formatters.values import format_date
from deltadewa.marketdata import default_cache_dir, write_cache_manifest
from deltadewa.reporting.compliance_sections import (
    compliance_sections_at_ips_anchor,
)
from deltadewa.reporting.program_report import build_ips_compliance
from deltadewa.reporting.weekly_report import (
    build_and_render,
    build_unpriced_notice,
)
from tests.chain_builders import RATE, SPOT, smile
from tests.clock_helpers import program_date
from tests.feed_fixtures import (
    FRED_PCT,
    STRIKES,
    FedProvider,
    fed_chain,
    feed_ips,
    leg_expiry,
    load_state,
    make_provider,
    session_of,
    write_book,
)
from tests.layout_helpers import collect_text, find_by_class

if TYPE_CHECKING:
    from pathlib import Path

    from dash.development.base_component import Component

    from deltadewa.analysis.compliance import (
        IpsComplianceSection,
    )
    from deltadewa.marketdata import MarketDataProvider
    from deltadewa.state import ProgramState

_MOVED_SPOT = 5200.0
_PINNED_SPOT = 4900.0
_PINNED_VOL = 0.40
_PINNED_LOT = f"lot-{STRIKES[1]:g}"


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep ``/health``'s write probe (#309) inside ``tmp_path``."""
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))


@dataclass(frozen=True)
class _Surfaces:
    """What each surface said about one saved book."""

    monitor_market_data: list[list[str]]
    design_market_data: list[list[str]]
    monitor: str
    design: str
    header: str
    health: dict[str, Any]
    digest: str
    page_compliance: IpsComplianceSection | None
    digest_compliance: IpsComplianceSection | None


def _table_rows(node: object) -> list[list[str]]:
    """Return every body row of the Market data view's tables, as text."""
    rows: list[list[str]] = []

    def walk(child: object) -> None:
        if isinstance(child, list | tuple):
            for item in child:
                walk(item)
            return
        if type(child).__name__ == "Tr":
            cells = child.children  # type: ignore[attr-defined]
            if cells and type(cells[0]).__name__ == "Td":
                rows.append([collect_text(cell) for cell in cells])
            return
        nested = getattr(child, "children", None)
        if nested is not None and not isinstance(nested, str):
            walk(nested)

    walk(node)
    return rows


def _market_data(page: Component) -> list[list[str]]:
    view = find_by_class(page, "market-data")
    return [] if view is None else _table_rows(view)


def _load(tmp_path: Path, provider: MarketDataProvider) -> ProgramState:
    return load_state(tmp_path, feed_ips(tmp_path), provider)


def _surfaces(tmp_path: Path, provider: MarketDataProvider) -> _Surfaces:
    """Ask all four surfaces about the book saved in *tmp_path*."""
    write_cache_manifest(default_cache_dir(), {})
    app_state = _load(tmp_path, provider)
    app = create_app(
        state=app_state,
        market_data=provider,
        ips_config=app_state.ips_config,
    )
    monitor_page = monitor.render(app)
    design_page = design.render(app)

    # The digest job is its own process: its own load of the same files.
    digest_state = _load(tmp_path, provider)
    ips = digest_state.ips_config
    assert ips is not None
    as_of = program_trading_date(ips.program.timezone).date()
    page_compliance = digest_compliance = None
    if digest_state.priced:
        rendered = build_and_render(
            state=digest_state,
            ips_config=ips,
            as_of=as_of,
            period_label="agreement",
            export_dir=tmp_path,
        )
        # The week's figures are in the full report; the digest's four zones
        # are checked against the same readings in test_queue_surfaces_agree.
        assert rendered.report_markdown is not None
        digest = rendered.report_markdown
        digest_compliance = rendered.digest.report.ips_compliance
        page_compliance = build_ips_compliance(
            *compliance_sections_at_ips_anchor(app_state.portfolio, ips),
        )
    else:
        digest = build_unpriced_notice(
            state=digest_state,
            ips_config=ips,
            as_of=as_of,
            export_dir=tmp_path,
        ).markdown

    return _Surfaces(
        monitor_market_data=_market_data(monitor_page),
        design_market_data=_market_data(design_page),
        monitor=collect_text(monitor_page),
        design=collect_text(design_page),
        header=collect_text(app.layout()),
        health=app.server.test_client().get("/health").get_json(),
        digest=digest,
        page_compliance=page_compliance,
        digest_compliance=digest_compliance,
    )


def _row(rows: list[list[str]], starts_with: str) -> list[str]:
    (found,) = [row for row in rows if row[0].startswith(starts_with)]
    return found


def _lot(rows: list[list[str]], strike: float) -> list[str]:
    return _row(rows, f"PUT {strike:,.0f} ")


def _assert_pages_agree(seen: _Surfaces) -> None:
    """Both pages print the same figure for every input, lot by lot."""
    assert seen.monitor_market_data, "the Market data view has rows"
    assert seen.monitor_market_data == seen.design_market_data


def _assert_verdicts_agree(seen: _Surfaces) -> None:
    """The digest grades the book exactly as the pages do."""
    assert seen.page_compliance is not None
    assert seen.digest_compliance == seen.page_compliance
    for row in seen.page_compliance.rows:
        if row.passes is False:
            assert row.actual in seen.monitor
            assert row.actual in seen.design
        assert row.actual in seen.digest


class TestOneBookFourSurfaces:
    """A healthy feed: one set of figures, none of them typed."""

    @pytest.fixture
    def seen(self, tmp_path: Path) -> _Surfaces:
        write_book(tmp_path)
        return _surfaces(tmp_path, make_provider())

    def test_both_pages_print_the_feeds_inputs(self, seen: _Surfaces) -> None:
        _assert_pages_agree(seen)
        rows = seen.monitor_market_data
        assert _row(rows, "Spot")[1] == f"{SPOT:,.2f}"
        assert (
            _row(rows, "Risk-free rate")[1] == f"{RATE:.2%} a year, continuous"
        )
        for strike in STRIKES:
            cells = _lot(rows, strike)
            assert cells[1] == f"{smile(strike):.2%}"
            assert cells[2].startswith("Fetched, ")

    def test_the_only_typed_input_shown_is_the_dividend(
        self,
        seen: _Surfaces,
    ) -> None:
        typed = [
            row[0]
            for row in seen.monitor_market_data
            if len(row) > 2 and row[2].startswith("Your value")
        ]
        assert typed == ["Dividend yield"]

    def test_health_says_every_lot_is_fetched_with_no_override(
        self,
        seen: _Surfaces,
    ) -> None:
        pricing = seen.health["pricing"]

        assert seen.health["status"] == "ok", seen.health
        assert pricing["legs_by_origin"] == {"FETCHED": len(STRIKES)}
        assert pricing["overrides"] == []
        assert pricing["priced_session"] == (
            session_of(program_date()).isoformat()
        )

    def test_all_four_name_the_same_close(self, seen: _Surfaces) -> None:
        session = date.fromisoformat(seen.health["pricing"]["priced_session"])
        sentence = f"Prices from the {format_date(session)} close."

        assert sentence in seen.monitor
        assert sentence in seen.design
        assert f"| Prices | {sentence} |" in seen.digest

    def test_the_digest_grades_the_book_as_the_pages_do(
        self,
        seen: _Surfaces,
    ) -> None:
        _assert_verdicts_agree(seen)


class TestOnlyTheFeedMoves:
    """Same saved bytes, a different chain and rate: everything moves."""

    def test_every_surface_moves_with_the_feed(self, tmp_path: Path) -> None:
        write_book(tmp_path)
        saved = (tmp_path / "program_state.json").read_bytes()
        before = _surfaces(tmp_path, make_provider())
        moved = FedProvider(
            chains={
                "SPX": fed_chain(
                    leg_expiry().date(),
                    STRIKES,
                    spot=_MOVED_SPOT,
                ),
            },
            rates={"DGS1": FRED_PCT + 0.5},
        )

        after = _surfaces(tmp_path, moved)

        assert (tmp_path / "program_state.json").read_bytes() == saved
        _assert_pages_agree(after)
        _assert_verdicts_agree(after)
        rows = after.monitor_market_data
        assert _row(rows, "Spot")[1] == f"{_MOVED_SPOT:,.2f}"
        assert (
            _row(rows, "Risk-free rate")[1]
            != _row(before.monitor_market_data, "Risk-free rate")[1]
        )
        # Each IV is solved at the book's own rate, so both moves reach it.
        for strike in STRIKES:
            assert (
                _lot(rows, strike)[1]
                != _lot(before.monitor_market_data, strike)[1]
            )
        assert f"{SPOT:,.2f}" not in after.monitor
        assert f"{SPOT:,.2f}" not in after.design
        assert after.page_compliance != before.page_compliance


class TestAnOverrideIsTheSameEverywhere:
    """Your value, where you set one, and said to be yours."""

    @pytest.fixture
    def seen(self, tmp_path: Path) -> _Surfaces:
        write_book(tmp_path)
        state = _load(tmp_path, make_provider())
        state.set_input_override(
            OverrideKind.SPOT,
            _PINNED_SPOT,
            confirm=True,
            reason="the close is wrong",
        )
        state.set_input_override(
            OverrideKind.VOLATILITY,
            _PINNED_VOL,
            position_id=_PINNED_LOT,
            confirm=True,
            reason="the close is wrong",
        )
        return _surfaces(tmp_path, make_provider())

    def test_both_pages_price_on_it_and_say_so(self, seen: _Surfaces) -> None:
        _assert_pages_agree(seen)
        spot = _row(seen.monitor_market_data, "Spot")
        assert spot[1] == f"{_PINNED_SPOT:,.2f}"
        assert "override" in spot[2].lower()
        pinned = _lot(seen.monitor_market_data, STRIKES[1])
        assert pinned[1] == f"{_PINNED_VOL:.2%}"
        assert "override" in pinned[2].lower()
        assert _lot(seen.monitor_market_data, STRIKES[0])[2].startswith(
            "Fetched, ",
        )

    def test_the_header_and_the_digest_list_both(
        self,
        seen: _Surfaces,
    ) -> None:
        for text in (seen.header, seen.digest):
            assert f"{_PINNED_SPOT:,.2f}" in text
            assert f"{_PINNED_VOL:.2%}" in text
            assert f"{SPOT:,.2f}" in text, "the feed's own figure is beside it"

    def test_health_lists_both_without_degrading(
        self,
        seen: _Surfaces,
    ) -> None:
        overrides = seen.health["pricing"]["overrides"]

        assert sorted(item["value"] for item in overrides) == [
            _PINNED_VOL,
            _PINNED_SPOT,
        ]
        assert all(item["feed_value"] is not None for item in overrides)
        assert seen.health["status"] == "ok", seen.health

    def test_the_digest_grades_the_book_as_the_pages_do(
        self,
        seen: _Surfaces,
    ) -> None:
        _assert_verdicts_agree(seen)


class TestNoFeedNoFigure:
    """With nothing to price on there is no value to fall back to."""

    @pytest.fixture
    def seen(self, tmp_path: Path) -> _Surfaces:
        write_book(tmp_path)
        return _surfaces(tmp_path, FedProvider(chains={}, rates={}))

    def test_every_surface_says_nothing_is_priced(
        self,
        seen: _Surfaces,
    ) -> None:
        assert "PRICING FEED DOWN" in seen.header
        assert "PRICING FEED DOWN" in seen.digest
        assert seen.health["status"] == "degraded"
        assert seen.health["pricing"]["priced"] is False
        for rows in (seen.monitor_market_data, seen.design_market_data):
            for strike in STRIKES:
                assert _lot(rows, strike)[1] == "—"

    def test_no_surface_prints_a_spot_or_a_graded_figure(
        self,
        seen: _Surfaces,
    ) -> None:
        for text in (seen.monitor, seen.design, seen.digest, seen.header):
            assert f"{SPOT:,.2f}" not in text
            assert "IPS compliance: PASS" not in text
            assert "IPS compliance: FAIL" not in text
        assert _row(seen.monitor_market_data, "Spot")[1] == "—"
        assert "## 6. IPS Compliance" not in seen.digest
