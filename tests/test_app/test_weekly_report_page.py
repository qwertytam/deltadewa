"""The full report is served read-only, and never rebuilt (12b.2)."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

import pytest

from deltadewa.app.factory import create_app
from deltadewa.app.weekly_report_page import serve_weekly_report
from deltadewa.marketdata import default_cache_dir, write_cache_manifest
from deltadewa.reporting.report_files import (
    ROUTE_PREFIX,
    parse_report_day,
    report_path,
    report_url,
)
from tests.feed_fixtures import (
    feed_ips,
    load_state,
    make_provider,
    write_book,
)

if TYPE_CHECKING:
    from pathlib import Path

DAY = date(2026, 8, 5)


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))
    write_cache_manifest(default_cache_dir(), {})


class TestTheName:
    def test_only_a_plain_date_names_a_report(self) -> None:
        assert parse_report_day("2026-08-05") == DAY
        for bad in (
            "",
            "latest",
            "2026-8-5",
            "2026-13-01",
            "2026-08-05.html",
            "../2026-08-05",
            "..%2F2026-08-05",
            "2026-08-05/../x",
        ):
            assert parse_report_day(bad) is None, bad

    def test_the_file_is_beside_the_digest(self, tmp_path: Path) -> None:
        path = report_path(tmp_path, DAY, suffix="html")

        assert path == (
            tmp_path / "reports" / "weekly" / "report-2026-08-05.html"
        )

    def test_the_link_is_built_from_the_bind_address(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("BIND_ADDR", "192.0.2.9")

        assert report_url(DAY) == (
            f"http://192.0.2.9:8050{ROUTE_PREFIX}2026-08-05"
        )

    def test_with_no_bind_address_there_is_no_link_not_a_loopback_one(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("BIND_ADDR", raising=False)

        assert report_url(DAY) is None


class TestServing:
    def _write(self, tmp_path: Path, text: str) -> None:
        path = report_path(tmp_path, DAY, suffix="html")
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")

    def test_it_serves_the_file_the_job_wrote_as_it_is(
        self,
        tmp_path: Path,
    ) -> None:
        self._write(tmp_path, "<!DOCTYPE html><p>the week</p>")

        response, status = serve_weekly_report(tmp_path, "2026-08-05")

        assert status == 200
        assert response.get_data(as_text=True) == (
            "<!DOCTYPE html><p>the week</p>"
        )
        assert response.mimetype == "text/html"

    def test_a_day_with_no_file_is_a_sentence_and_a_404(
        self,
        tmp_path: Path,
    ) -> None:
        response, status = serve_weekly_report(tmp_path, "2026-08-05")

        assert status == 404
        assert "There is no full report for 5 Aug 2026" in response.get_data(
            as_text=True,
        )
        assert "Traceback" not in response.get_data(as_text=True)

    def test_a_name_that_is_not_a_date_never_becomes_a_path(
        self,
        tmp_path: Path,
    ) -> None:
        (tmp_path / "secret.html").write_text("secret", encoding="utf-8")

        for name in ("../../secret", "secret", "..", "2026-08-05/../.."):
            response, status = serve_weekly_report(tmp_path, name)

            assert status == 404, name
            assert "secret" not in response.get_data(as_text=True).replace(
                "No report has that name",
                "",
            )

    def test_a_file_that_cannot_be_read_is_a_sentence_and_a_500(
        self,
        tmp_path: Path,
    ) -> None:
        path = report_path(tmp_path, DAY, suffix="html")
        path.parent.mkdir(parents=True)
        path.write_bytes(b"\xff\xfe\x00bad")

        response, status = serve_weekly_report(tmp_path, "2026-08-05")

        assert status == 500
        assert "could not be read" in response.get_data(as_text=True)


class TestTheRoute:
    def test_the_app_serves_it_at_the_route_and_builds_nothing(
        self,
        tmp_path: Path,
    ) -> None:
        write_book(tmp_path)
        provider = make_provider()
        state = load_state(tmp_path, feed_ips(tmp_path), provider)
        app = create_app(
            state=state,
            market_data=provider,
            ips_config=state.ips_config,
        )
        path = report_path(tmp_path, DAY, suffix="html")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("<p>as the job wrote it</p>", encoding="utf-8")
        client = app.server.test_client()

        found = client.get(f"{ROUTE_PREFIX}2026-08-05")
        missing = client.get(f"{ROUTE_PREFIX}2026-08-12")

        assert found.status_code == 200
        assert found.get_data(as_text=True) == "<p>as the job wrote it</p>"
        assert missing.status_code == 404
        assert not report_path(
            tmp_path, date(2026, 8, 12), suffix="html"
        ).exists()
