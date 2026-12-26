"""What is graded, and what is sent, when something is not priced (9c.3).

One unpriced lot leaves every whole-book reading unmeasured, never graded on
the part that is priced. A book nothing prices still gets its digest, which
still pings its dead-man's switch, and writes no weekly snapshot.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from deltadewa.analysis.base import PortfolioAnalyzer
from deltadewa.analysis.compliance import (
    ComplianceStanding,
)
from deltadewa.analysis.crash_repricing import CrashShock, crash_convexity_pct
from deltadewa.analysis.monitor_scenario import build_scenario
from deltadewa.analysis.queue_items import Level
from deltadewa.app.compliance import compliance_sections_at_ips_anchor
from deltadewa.clock import program_trading_date
from deltadewa.reporting import queue_inputs as queue_inputs_module
from deltadewa.reporting import weekly_report as weekly_report_module
from deltadewa.reporting.program_report import (
    build_ips_compliance,
)
from deltadewa.reporting.weekly_report import build_and_render, main
from tests.feed_fixtures import (
    STRIKES,
    FedProvider,
    book_record,
    feed_ips,
    load_state,
    make_provider,
    write_book,
)

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.state import ProgramState

#: A strike the standard chain does not list, with no fill recorded.
_UNLISTED = 3750.0


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))


@pytest.fixture
def partly_priced(tmp_path: Path) -> ProgramState:
    """A priced book with one lot nothing can price."""
    write_book(tmp_path, book_record((STRIKES[0], _UNLISTED)))
    state = load_state(tmp_path, feed_ips(tmp_path), make_provider())
    assert len(state.portfolio.unpriced_legs) == 1
    return state


class TestOneUnpricedLot:
    """No whole-book reading is taken on the lots that remain."""

    def test_every_compliance_row_is_unmeasured(
        self,
        partly_priced: ProgramState,
    ) -> None:
        ips = partly_priced.ips_config
        assert ips is not None

        compliance = build_ips_compliance(
            *compliance_sections_at_ips_anchor(partly_priced.portfolio, ips),
        )

        assert compliance.rows
        for row in compliance.rows:
            assert row.passes is None, row.metric
            assert row.actual == "—", row.metric
            assert "1 lot" in (row.action or ""), row.metric
        assert compliance.standing is ComplianceStanding.INCOMPLETE

    def test_the_readings_behind_them_are_none(
        self,
        partly_priced: ProgramState,
    ) -> None:
        ips = partly_priced.ips_config
        assert ips is not None
        book = partly_priced.portfolio

        assert (
            crash_convexity_pct(book, shock=CrashShock.from_ips(ips.convexity))
            is None
        )
        assert PortfolioAnalyzer(book).calculate_vega_sufficiency_pct() is None

    def test_the_scenario_grades_nothing_and_counts_the_lot(
        self,
        partly_priced: ProgramState,
    ) -> None:
        ips = partly_priced.ips_config
        assert ips is not None

        result = build_scenario(
            partly_priced.portfolio,
            ips,
            spot_pct=ips.convexity.crash_scenario_pct,
            vol_points=ips.convexity.crash_vol_shock,
            quantity=partly_priced.portfolio.underlying_quantity,
        )

        assert result.unpriced_lots == 1
        assert result.carry.within_budget is None
        assert result.efficiency.verdict is None

    def test_the_digest_names_the_unpriced_lot_and_says_what_is_left_out(
        self,
        partly_priced: ProgramState,
        tmp_path: Path,
    ) -> None:
        ips = partly_priced.ips_config
        assert ips is not None

        rendered = build_and_render(
            state=partly_priced,
            ips_config=ips,
            as_of=program_trading_date(ips.program.timezone).date(),
            period_label="unpriced",
            export_dir=tmp_path,
        )

        # The unmeasured rows are the lot's doing, so the queue says the
        # lot, once, and not "INCOMPLETE" beside it (9c.4, dedup rule 2).
        # (No review has ever been recorded here, so that leads the queue.)
        looks = rendered.digest.queue.top(Level.LOOK)
        assert looks[0].what == "Price 1 lot the feed cannot price"
        assert "measure:compliance" not in [
            item.key for item in rendered.digest.queue.items
        ]
        assert rendered.report_markdown is not None
        assert "no figure for the whole book is shown" in (
            rendered.report_markdown
        )
        assert "✓ PASS" not in rendered.report_markdown


class TestADigestWithNothingPriced:
    """The message that says the feed is down must itself arrive."""

    @pytest.fixture
    def sent(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> tuple[int, object, object]:
        write_book(tmp_path)
        for name, value in (
            ("SMTP_HOST", "smtp.example.com"),
            ("SMTP_PORT", "587"),
            ("SMTP_USERNAME", "hedge-program@example.com"),
            ("SMTP_PASSWORD", "fake-smtp-password"),
            ("REPORT_EMAIL_TO", "ic@example.com"),
            ("REPORT_EMAIL_FROM", "hedge-program@example.com"),
            ("DIGEST_HEARTBEAT_URL", "https://hc-ping.com/x"),
        ):
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(
            weekly_report_module,
            "read_only_provider_for",
            lambda _ips: FedProvider(chains={}, rates={}),
        )
        with (
            patch.object(weekly_report_module, "send_email") as send,
            patch.object(weekly_report_module, "ping") as ping,
        ):
            exit_code = main(
                [
                    "--export-dir",
                    str(tmp_path),
                    "--ips-path",
                    str(feed_ips(tmp_path)),
                    "--send-email",
                ],
            )
        return exit_code, send, ping

    def test_it_is_sent_and_pings(
        self,
        sent: tuple[int, object, object],
    ) -> None:
        exit_code, send, ping = sent

        assert exit_code == 0
        send.assert_called_once()  # type: ignore[attr-defined]
        ping.assert_called_once()  # type: ignore[attr-defined]

    def test_the_subject_is_the_alarm_and_no_figure_is_shown(
        self,
        sent: tuple[int, object, object],
    ) -> None:
        message = sent[1].call_args.args[0]  # type: ignore[attr-defined]

        assert "PRICING FEED DOWN (not priced)" in message.subject
        assert "No figure is shown" in message.html_body
        # No section is rendered, so nothing may point a reader at one.
        assert ", above)" not in message.html_body
        assert "IPS Compliance" not in message.html_body

    def test_it_writes_the_digest_and_no_snapshot(
        self,
        sent: tuple[int, object, object],
        tmp_path: Path,
    ) -> None:
        names = sorted(
            path.name for path in (tmp_path / "reports" / "weekly").iterdir()
        )

        assert sent[0] == 0
        assert [name.split("-")[0] for name in names] == ["digest", "digest"]
        assert {name.rsplit(".", 1)[1] for name in names} == {"html", "md"}


class TestAnUnpricedDigestWhoseQueueRaises:
    """The notice still carries the one instruction, and still arrives."""

    @pytest.fixture
    def sent(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> tuple[int, object, object]:
        write_book(tmp_path)
        for name, value in (
            ("SMTP_HOST", "smtp.example.com"),
            ("SMTP_PORT", "587"),
            ("SMTP_USERNAME", "hedge-program@example.com"),
            ("SMTP_PASSWORD", "fake-smtp-password"),
            ("REPORT_EMAIL_TO", "ic@example.com"),
            ("REPORT_EMAIL_FROM", "hedge-program@example.com"),
            ("DIGEST_HEARTBEAT_URL", "https://hc-ping.com/x"),
        ):
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(
            weekly_report_module,
            "read_only_provider_for",
            lambda _ips: FedProvider(chains={}, rates={}),
        )

        def boom(*_args: object, **_kwargs: object) -> object:
            msg = "synthetic queue failure"
            raise RuntimeError(msg)

        monkeypatch.setattr(queue_inputs_module, "build_action_queue", boom)
        with (
            patch.object(weekly_report_module, "send_email") as send,
            patch.object(weekly_report_module, "ping") as ping,
        ):
            exit_code = main(
                [
                    "--export-dir",
                    str(tmp_path),
                    "--ips-path",
                    str(feed_ips(tmp_path)),
                    "--send-email",
                ],
            )
        return exit_code, send, ping

    def test_it_is_still_sent_and_pings(
        self,
        sent: tuple[int, object, object],
    ) -> None:
        exit_code, send, ping = sent

        assert exit_code == 0
        send.assert_called_once()  # type: ignore[attr-defined]
        ping.assert_called_once()  # type: ignore[attr-defined]

    def test_it_says_the_feed_is_down_and_the_queue_is_not_built(
        self,
        sent: tuple[int, object, object],
    ) -> None:
        message = sent[1].call_args.args[0]  # type: ignore[attr-defined]

        assert "PRICING FEED DOWN" in message.subject
        assert "ACTION QUEUE NOT BUILT" in message.subject
        assert "NOTHING NEEDS YOU" not in message.subject
        # The queue is what says what to do, so without it the notice does.
        assert "Run the market-data refresh" in message.html_body
