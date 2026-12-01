"""What degrades ``/health``'s ``status`` for freshness (9c.3, A3).

One rule: the feed alarm, graded at the time of the request. It fires when
the priced session is more than ``pricing_feed.feed_down_after_sessions``
behind, or nothing is priced. Stale market-environment readings, an active
override and a due dividend are shown and never degrade it: a permanently
red dead-man's switch is a false green from the other side.

Every test drives the real resolver (a synthetic chain) and the real
request path.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.pricing_resolution import OverrideKind
from deltadewa.app.factory import create_app
from deltadewa.clock import program_now
from deltadewa.marketdata import Source, default_cache_dir, write_cache_manifest
from deltadewa.portfolio.book_record import DividendYield
from tests.chain_builders import DIVIDEND
from tests.clock_helpers import days_from_today
from tests.feed_fixtures import (
    FRED_PCT,
    STRIKES,
    FedProvider,
    book_record,
    fed_chain,
    feed_ips,
    leg_expiry,
    load_state,
    make_provider,
    write_book,
)
from tests.state_helpers import FlatFeedState

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.marketdata import MarketDataProvider
    from deltadewa.portfolio.book_record import BookRecord


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep #309's real write-then-unlink probe inside tmp_path."""
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))


def _app(
    tmp_path: Path,
    provider: MarketDataProvider,
    *,
    record: BookRecord | None = None,
) -> ProgramDashApp:
    """A wired app over a saved book, priced through *provider*."""
    write_book(tmp_path, record)
    ips = feed_ips(tmp_path)
    state = load_state(tmp_path, ips, provider)
    write_cache_manifest(default_cache_dir(), {})
    return create_app(
        state=state,
        market_data=provider,
        ips_config=state.ips_config,
    )


def _health(app: ProgramDashApp) -> dict:
    response = app.server.test_client().get("/health")
    # 200 throughout: degraded means investigate, never restart.
    assert response.status_code == 200
    return response.get_json()


def _old_chain_provider() -> FedProvider:
    """The chain cache stopped being renewed two weeks ago."""
    day = days_from_today(-14)
    return FedProvider(
        chains={
            "SPX": fed_chain(
                leg_expiry().date(),
                STRIKES,
                program_day=day,
            ),
        },
        rates={"DGS1": FRED_PCT},
    )


class TestOnlyTheFeedAlarmDegrades:
    def test_current_prices_read_ok(self, tmp_path: Path) -> None:
        payload = _health(_app(tmp_path, make_provider()))

        assert payload["status"] == "ok", payload
        assert payload["freshness_reason"] is None
        assert payload["pricing"]["sessions_behind"] <= 1

    def test_prices_past_the_limit_degrade_and_say_why(
        self,
        tmp_path: Path,
    ) -> None:
        payload = _health(_app(tmp_path, _old_chain_provider()))

        assert payload["status"] == "degraded"
        assert payload["freshness_reason"].startswith("PRICING FEED DOWN")
        assert payload["pricing"]["sessions_behind"] > 3

    def test_nothing_priced_degrades(self, tmp_path: Path) -> None:
        payload = _health(
            _app(tmp_path, FedProvider(chains={}, rates={})),
        )

        assert payload["status"] == "degraded"
        assert "nothing is priced" in payload["freshness_reason"]
        assert payload["pricing"]["priced"] is False

    def test_stale_market_readings_do_not(self, tmp_path: Path) -> None:
        """VIX and SKEW do not price the book."""
        provider = make_provider()
        provider.source = Source.STALE
        provider.feed_source = Source.CACHED

        payload = _health(_app(tmp_path, provider))

        assert payload["status"] == "ok", payload
        assert payload["market_data"]["source"] == "STALE"

    def test_an_override_and_a_due_dividend_do_not(
        self,
        tmp_path: Path,
    ) -> None:
        overdue = DividendYield(DIVIDEND, confirmed_at=days_from_today(-400))
        app = _app(
            tmp_path,
            make_provider(),
            record=replace(book_record(), dividend_yield=overdue),
        )
        app.program_state.set_input_override(
            OverrideKind.SPOT,
            4900.0,
            confirm=True,
        )

        payload = _health(app)

        assert payload["status"] == "ok", payload
        assert payload["pricing"]["overrides"]

    def test_it_is_aged_at_the_request_with_no_restart(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A refresh that stopped must show without an app restart."""
        app = _app(tmp_path, make_provider())
        assert _health(app)["status"] == "ok"

        later = program_now() + timedelta(days=10)
        monkeypatch.setattr(
            "deltadewa.app.factory.program_now",
            lambda *_args: later,
        )

        payload = _health(app)

        assert payload["status"] == "degraded"
        assert payload["freshness_reason"].startswith("PRICING FEED DOWN")


class TestStatusStaysTwoValued:
    def test_a_wiring_fault_leaves_freshness_reason_null(
        self,
        tmp_path: Path,
    ) -> None:
        """The reason fields keep the causes apart under one word."""
        state = FlatFeedState.load(
            tmp_path,
            ips_path=tmp_path / "does-not-exist-ips.yaml",
        )
        write_cache_manifest(default_cache_dir(), {})
        app = create_app(state=state, market_data=make_provider())

        payload = _health(app)

        assert payload["status"] == "degraded"
        assert payload["freshness_reason"] is None
        assert payload["boot_wiring"]["ips_loaded"]["ok"] is False
