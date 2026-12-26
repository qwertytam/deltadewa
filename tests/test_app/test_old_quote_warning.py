"""A lot on an old quote, among current prices, is said on every surface.

The feed alarm reads the age of the close and the rate. A contract the chain
stops quoting is priced on its last good quote, however old, while those stay
current: without its own warning the header reads "Prices from today's close"
over a figure weeks old. The warning is not the alarm. The feed is
delivering, and a thinly quoted lot must not hold the alarm up for weeks.

Invented book and chain: the second lot was quoted about twenty sessions ago
and is not on today's chain.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis.market_environment import assess_market_environment
from deltadewa.analysis.pricing_resolution import feed_alarm, old_quotes
from deltadewa.analysis.provenance import build_provenance_ledger
from deltadewa.app.compliance import verdict_stale_mark
from deltadewa.app.factory import create_app
from deltadewa.app.market_data import build_market_data
from deltadewa.app.pages import monitor
from deltadewa.app.pages.design import page as design_page
from deltadewa.clock import program_now, program_trading_date
from deltadewa.constants import OptionType
from deltadewa.marketdata import default_cache_dir, write_cache_manifest
from deltadewa.marketdata.chain_history import HeldContract, append_daily_record
from deltadewa.marketdata.releases import chain_sessions_behind
from deltadewa.reporting.program_report import MARKET_TIMING_TITLE
from deltadewa.reporting.weekly_report import build_and_render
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
from tests.layout_helpers import collect_text

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.state import ProgramState

_SENTENCE = "1 lot is priced on a quote"


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))


def _stuck(tmp_path: Path) -> tuple[ProgramState, FedProvider]:
    expiry = leg_expiry().date()
    append_daily_record(
        fed_chain(expiry, STRIKES, program_day=days_from_today(-28)),
        [HeldContract(expiry, OptionType.PUT, k) for k in STRIKES],
        tmp_path / "chain-history",
    )
    provider = FedProvider(
        chains={"SPX": fed_chain(expiry, STRIKES[:1])},
        rates={"DGS1": FRED_PCT},
    )
    write_book(tmp_path, book_record(STRIKES))
    return load_state(tmp_path, feed_ips(tmp_path), provider), provider


def _app(state: ProgramState, provider: FedProvider) -> ProgramDashApp:
    write_cache_manifest(default_cache_dir(), {})
    return create_app(
        state=state,
        market_data=provider,
        ips_config=state.ips_config,
    )


class TestTheWarningIsNotTheAlarm:
    def test_the_feed_alarm_stays_quiet(self, tmp_path: Path) -> None:
        state, _ = _stuck(tmp_path)
        now = program_now()

        assert feed_alarm(state.resolution, now=now) is None
        old = old_quotes(state.resolution, now=now)
        assert old is not None
        assert old.lots == 1
        assert old.oldest_sessions > old.limit

    def test_health_reports_the_age_and_stays_ok(
        self,
        tmp_path: Path,
    ) -> None:
        state, provider = _stuck(tmp_path)

        client = _app(state, provider).server.test_client()
        payload = client.get("/health").get_json()

        assert payload["status"] == "ok", payload
        assert payload["freshness_reason"] is None
        assert payload["pricing"]["lots_on_old_quotes"] == 1
        assert payload["pricing"]["oldest_quote_sessions_behind"] > 3


class TestEverySurfaceSaysIt:
    def test_the_header(self, tmp_path: Path) -> None:
        state, provider = _stuck(tmp_path)

        header = collect_text(_app(state, provider).layout())

        assert "Prices from the" in header
        assert _SENTENCE in header

    @pytest.mark.parametrize("page", [monitor, design_page])
    def test_the_compliance_verdict(
        self,
        tmp_path: Path,
        page: object,
    ) -> None:
        state, provider = _stuck(tmp_path)
        mark = verdict_stale_mark(state.resolution, now=program_now())
        assert mark is not None
        assert mark.startswith("1 lot on a quote ")

        text = collect_text(page.render(_app(state, provider)))  # type: ignore[attr-defined]

        said = (
            f"(read {mark})" if page is monitor else f"IPS compliance ({mark}):"
        )
        assert said in text

    def test_the_digest(self, tmp_path: Path) -> None:
        state, _ = _stuck(tmp_path)
        ips = state.ips_config
        assert ips is not None
        mark = verdict_stale_mark(state.resolution, now=program_now())

        rendered = build_and_render(
            state=state,
            ips_config=ips,
            as_of=program_trading_date(ips.program.timezone).date(),
            period_label="stuck lot",
            export_dir=tmp_path,
        )

        assert rendered.report_markdown is not None
        assert rendered.report_html is not None
        report = rendered.report_markdown
        assert f"## 6. IPS Compliance ({mark})" in report
        assert f"## 7. {MARKET_TIMING_TITLE} ({mark})" in report
        assert f"IPS Compliance ({mark})" in rendered.report_html
        for body in (report, rendered.report_html):
            assert _SENTENCE in body
        # Zone 2 of the digest says its figures rest on that old quote too.
        assert f"These figures are read {mark}." in rendered.markdown
        # The feed is fine, so the subject does not say otherwise.
        assert "PRICING FEED DOWN" not in rendered.digest.headline


class TestOneLotOlderThanTheRestIsItsOwnFlag:
    def test_the_panel_flags_the_one_lot_and_not_the_whole_feed(
        self,
        tmp_path: Path,
    ) -> None:
        state, _ = _stuck(tmp_path)
        ips = state.ips_config
        assert ips is not None
        now = program_now(ips.program.timezone)
        ledger = build_provenance_ledger(
            assess_market_environment(make_provider(), ips.market_environment),
            state.record,
            ips.review,
            resolution=state.resolution,
            as_of=program_trading_date(ips.program.timezone).date(),
            now=now,
        )

        text = collect_text(
            build_market_data(
                state.record,
                state.resolution,
                ledger,
                ips,
                now=now,
            ),
        )

        assert "past the limit of 3 sessions" in text
        assert "the whole feed is" not in text


class TestARowFlagAgreesWithTheCountAtRenderTime:
    """#657: a lot that crosses the limit after start is flagged and counted.

    The resolver set the flag once, at start. A page that is not restarted
    counted the lot in the header and ``/health`` and left its row blank.
    """

    @staticmethod
    def _fresh_lot_state(
        tmp_path: Path,
    ) -> tuple[ProgramState, FedProvider]:
        """A book whose second lot was quoted two sessions ago: not old yet."""
        expiry = leg_expiry().date()
        for back in range(1, 10):
            day = days_from_today(-back)
            if chain_sessions_behind(day.date(), now=program_now()) == 2:
                break
        append_daily_record(
            fed_chain(expiry, STRIKES, program_day=day),
            [HeldContract(expiry, OptionType.PUT, k) for k in STRIKES],
            tmp_path / "chain-history",
        )
        provider = FedProvider(
            chains={"SPX": fed_chain(expiry, STRIKES[:1])},
            rates={"DGS1": FRED_PCT},
        )
        write_book(tmp_path, book_record(STRIKES))
        return load_state(tmp_path, feed_ips(tmp_path), provider), provider

    def test_the_row_is_flagged_when_the_count_counts_it(
        self,
        tmp_path: Path,
    ) -> None:
        state, _ = self._fresh_lot_state(tmp_path)
        ips = state.ips_config
        assert ips is not None
        now = program_now(ips.program.timezone)
        assert old_quotes(state.resolution, now=now) is None
        later = now + timedelta(days=14)
        counted = old_quotes(state.resolution, now=later)
        assert counted is not None

        ledger = build_provenance_ledger(
            assess_market_environment(make_provider(), ips.market_environment),
            state.record,
            ips.review,
            resolution=state.resolution,
            as_of=program_trading_date(ips.program.timezone).date(),
            now=later,
        )
        text = collect_text(
            build_market_data(
                state.record,
                state.resolution,
                ledger,
                ips,
                now=later,
            ),
        )

        assert text.count("past the limit of 3 sessions") >= counted.lots


class TestNothingOld:
    def test_a_current_book_says_nothing(self, tmp_path: Path) -> None:
        write_book(tmp_path)
        provider = FedProvider(
            chains={"SPX": fed_chain(leg_expiry().date(), STRIKES)},
            rates={"DGS1": FRED_PCT},
        )
        state = load_state(tmp_path, feed_ips(tmp_path), provider)
        app = _app(state, provider)

        assert old_quotes(state.resolution, now=program_now()) is None
        assert verdict_stale_mark(state.resolution, now=program_now()) is None
        assert "priced on a quote" not in collect_text(app.layout())
