"""Tests for the /health endpoint (deltadewa.app.factory.create_app)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from deltadewa.analysis.pricing_resolution import OverrideKind
from deltadewa.app.factory import create_app
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.ips_config import load_ips_config
from deltadewa.marketdata import StaticProvider, write_cache_manifest
from deltadewa.state import ProgramState
from tests.clock_helpers import days_from_today
from tests.state_helpers import FlatFeedState
from tests.test_app.freshness_fixtures import (
    GradedProvider,
    cached_provider,
)

_MISSING_IPS = Path("does-not-exist-ips.yaml")
_EXAMPLE_IPS = (
    Path(__file__).parent.parent.parent / "config" / ("ips.example.yaml")
)
# Seeded off the program clock, not pinned: a fixed literal drifts into
# the past under the clock-shift probe and expires the book (#365).
_MATURITY = days_from_today(365)


def _write_matching_manifest(tmp_path: Path) -> None:
    """Write a #378 manifest matching the ``_isolated_cache_dir`` fixture.

    So a test asserting a genuinely fully-wired ``status: ok`` state
    isn't tripped up by ``cache_manifest_matches`` finding no manifest —
    the same reason ``_fully_wired_state`` builds a real, complete IPS.
    """
    write_cache_manifest(tmp_path / "cache", {})


@pytest.fixture(autouse=True)
def _isolated_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Point DELTADEWA_CACHE_DIR at a per-test dir, not the real machine's.

    #309's cache_dir_writable check does a real write — without this every
    test in this module would mkdir/write/unlink under the developer's
    actual ``~/.cache/deltadewa/marketdata`` (default_cache_dir()'s
    fallback), a live side effect well outside pytest's tmp_path sandbox.
    """
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))


def _state(tmp_path: Path) -> ProgramState:
    """A state with no IPS loaded — ``ips_loaded`` is False here."""
    return FlatFeedState.load(
        tmp_path,
        ips_path=tmp_path / _MISSING_IPS,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )


def _write_ips_fixture(tmp_path: Path) -> Path:
    """Copy the real example IPS to *tmp_path*, valid and self-contained."""
    fixture_path = tmp_path / "ips.yaml"
    fixture_path.write_text(
        _EXAMPLE_IPS.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    return fixture_path


def _fully_wired_state(tmp_path: Path) -> ProgramState:
    """A state with a real, complete IPS loaded — every check should pass.

    ``default_exercise_style`` is deliberately left unset so it's wired
    from ``pricing.exercise_style`` by the real boot path (#295), not
    handed in by the test — the same distinction #295's own regression
    tests insist on. Priced on current figures, so the feed alarm is quiet.
    """
    ips_path = _write_ips_fixture(tmp_path)
    return FlatFeedState.load(tmp_path, ips_path=ips_path)


def _provider() -> StaticProvider:
    return StaticProvider(spot_prices={"SPX": 5000.0}, vix=18.0)


def _fresh_provider() -> GradedProvider:
    """A provider grading ``CACHED``: the healthy steady state."""
    return cached_provider()


class TestHealth:
    """/health is a cheap, always-registered liveness+provenance probe."""

    def test_returns_200_with_ok_status_when_fully_wired(
        self,
        tmp_path: Path,
    ) -> None:
        _write_matching_manifest(tmp_path)
        app = create_app(
            state=_fully_wired_state(tmp_path),
            market_data=_fresh_provider(),
        )
        client = app.server.test_client()

        response = client.get("/health")

        assert response.status_code == 200
        assert response.get_json()["status"] == "ok"

    def test_state_loaded_false_for_a_fresh_book(self, tmp_path: Path) -> None:
        app = create_app(state=_state(tmp_path), market_data=_provider())
        client = app.server.test_client()

        payload = client.get("/health").get_json()

        assert payload["state_loaded"] is False

    def test_state_loaded_true_once_a_save_file_exists(
        self,
        tmp_path: Path,
    ) -> None:
        seed = _state(tmp_path)
        seed.add_position(
            strike_price=5000.0,
            maturity_date=_MATURITY,
            quantity=1,
            option_type=OptionType.PUT,
        )
        reloaded = _state(tmp_path)  # picks up the autosaved file
        app = create_app(state=reloaded, market_data=_provider())

        payload = app.server.test_client().get("/health").get_json()

        assert payload["state_loaded"] is True

    def test_market_data_provenance_reflects_the_provider(
        self,
        tmp_path: Path,
    ) -> None:
        app = create_app(
            state=_state(tmp_path),
            market_data=_provider(),
            ips_config=load_ips_config(_EXAMPLE_IPS),
        )

        payload = app.server.test_client().get("/health").get_json()

        assert payload["market_data"]["source"] == "STATIC"
        assert payload["market_data"]["as_of"] is None

    def test_market_data_series_present_even_when_static(
        self,
        tmp_path: Path,
    ) -> None:
        """#368: per-series breakdown, even in the degenerate STATIC case."""
        app = create_app(
            state=_state(tmp_path),
            market_data=_provider(),
            ips_config=load_ips_config(_EXAMPLE_IPS),
        )

        payload = app.server.test_client().get("/health").get_json()

        series = payload["market_data"]["series"]
        assert set(series) == {
            "vix",
            "vix_term_structure",
            "skew_index",
            "skew_percentile",
        }
        assert all(s["quality"] == "STATIC" for s in series.values())
        # STATIC has no honest "oldest"/refresh timestamp to report.
        assert payload["market_data"]["oldest_series"] is None
        assert payload["market_data"]["fetched_at"] is None

    def test_pricing_is_a_sibling_of_market_data(
        self,
        tmp_path: Path,
    ) -> None:
        """What prices the book is reported on its own, never merged."""
        state = _fully_wired_state(tmp_path)
        state.add_position(
            strike_price=4000.0,
            maturity_date=_MATURITY,
            quantity=1,
            option_type=OptionType.PUT,
        )
        state.set_input_override(
            OverrideKind.SPOT, 120.0, confirm=True, reason="the close is wrong"
        )
        app = create_app(
            state=state,
            market_data=_provider(),
            ips_config=state.ips_config,
        )

        payload = app.server.test_client().get("/health").get_json()

        pricing = payload["pricing"]
        assert pricing["priced"] is True
        assert pricing["sessions_behind"] == 0
        assert pricing["limit"] == 3
        assert pricing["legs_by_origin"] == {"FETCHED": 1}
        (override,) = pricing["overrides"]
        assert override["key"] == "book.spot"
        assert override["value"] == pytest.approx(120.0)
        assert override["feed_value"] == pytest.approx(100.0)
        assert pricing["dividend_confirmed_at"] is None
        assert pricing["error"] is None
        # market_data's own grade has not absorbed any of it.
        assert payload["market_data"]["source"] == "STATIC"
        # An override and a never-confirmed dividend do not degrade.
        assert payload["freshness_reason"] is None

    def test_without_a_policy_there_is_no_pricing_block(
        self,
        tmp_path: Path,
    ) -> None:
        app = create_app(state=_state(tmp_path), market_data=_provider())

        payload = app.server.test_client().get("/health").get_json()

        assert payload["pricing"] is None
        assert payload["status"] == "degraded"

    def test_state_section_is_empty_for_a_fresh_book(
        self,
        tmp_path: Path,
    ) -> None:
        """#355: no file yet means nothing was written by anyone."""
        app = create_app(state=_state(tmp_path), market_data=_provider())

        payload = app.server.test_client().get("/health").get_json()

        assert payload["state"]["written_by"] is None
        assert payload["state"]["loaded_at"] is None
        assert payload["state"]["external_write_detected"] is False

    def test_state_section_reflects_who_wrote_the_file(
        self,
        tmp_path: Path,
    ) -> None:
        """#355: written_by names the process the worker itself saved as."""
        seed = _state(tmp_path)
        seed.add_position(
            strike_price=5000.0,
            maturity_date=_MATURITY,
            quantity=1,
            option_type=OptionType.PUT,
        )
        app = create_app(state=seed, market_data=_provider())

        payload = app.server.test_client().get("/health").get_json()

        assert payload["state"]["written_by"] == "app"
        assert payload["state"]["loaded_at"] is not None
        assert payload["state"]["external_write_detected"] is False

    def test_state_section_flags_a_write_from_another_process(
        self,
        tmp_path: Path,
    ) -> None:
        """#355: a file changed by another process is detectable live.

        Two independent ``ProgramState`` instances against the same
        directory — the app's (wrapped in the running ``create_app``) and
        a stand-in CLI importer — never sharing an object, matching the
        real two-process shape.
        """
        app_state = _state(tmp_path)
        app = create_app(state=app_state, market_data=_provider())

        cli_state = FlatFeedState.load(
            tmp_path,
            ips_path=tmp_path / _MISSING_IPS,
            default_exercise_style=ExerciseStyle.EUROPEAN,
            writer_label="import_portfolio_cli",
        )
        cli_state.add_position(
            strike_price=5000.0,
            maturity_date=_MATURITY,
            quantity=1,
            option_type=OptionType.PUT,
        )

        payload = app.server.test_client().get("/health").get_json()

        assert payload["state"]["external_write_detected"] is True
        # The running worker never reloaded — it still reports nothing.
        assert payload["state"]["written_by"] is None


class TestBootWiring:
    """#309: /health must catch a wiring failure, not just state presence.

    Each check gets its own regression: the healthy path (fully wired,
    ``status: ok``) plus the specific failure that check exists to catch.
    """

    def test_fully_wired_boot_reports_ok_for_every_check(
        self,
        tmp_path: Path,
    ) -> None:
        _write_matching_manifest(tmp_path)
        app = create_app(
            state=_fully_wired_state(tmp_path),
            market_data=_fresh_provider(),
        )

        payload = app.server.test_client().get("/health").get_json()

        assert payload["status"] == "ok"
        boot_wiring = payload["boot_wiring"]
        assert set(boot_wiring) == {
            "ips_loaded",
            "exercise_style_wired",
            "state_persisted",
            "state_file_undisturbed",
            "cache_dir_writable",
            "cache_manifest_matches",
        }
        assert all(check["ok"] for check in boot_wiring.values())

    def test_the_template_policy_is_said_and_never_alarmed(
        self,
        tmp_path: Path,
    ) -> None:
        """#459: a file copied from the template loads, and says so."""
        _write_matching_manifest(tmp_path)
        app = create_app(
            state=_fully_wired_state(tmp_path),
            market_data=_fresh_provider(),
        )

        payload = app.server.test_client().get("/health").get_json()

        check = payload["boot_wiring"]["ips_loaded"]
        assert payload["status"] == "ok"
        assert check["ok"] is True
        assert "still carries EXAMPLE VALUE placeholders" in check["detail"]
        assert check["value"]["example_value_lines"] > 0

    def test_a_policy_with_its_markers_deleted_is_not_said(
        self,
        tmp_path: Path,
    ) -> None:
        _write_matching_manifest(tmp_path)
        ips_path = tmp_path / "ips.yaml"
        ips_path.write_text(
            _EXAMPLE_IPS.read_text(encoding="utf-8").replace(
                "# EXAMPLE VALUE",
                "#",
            ),
            encoding="utf-8",
        )
        state = FlatFeedState.load(tmp_path, ips_path=ips_path)
        app = create_app(state=state, market_data=_fresh_provider())

        payload = app.server.test_client().get("/health").get_json()

        check = payload["boot_wiring"]["ips_loaded"]
        assert check["detail"] == "ips.yaml loaded"
        assert "value" not in check

    def test_missing_ips_degrades_status_and_flags_ips_loaded(
        self,
        tmp_path: Path,
    ) -> None:
        app = create_app(state=_state(tmp_path), market_data=_provider())

        payload = app.server.test_client().get("/health").get_json()

        assert payload["status"] == "degraded"
        assert payload["boot_wiring"]["ips_loaded"]["ok"] is False

    def test_unwired_exercise_style_degrades_status(
        self,
        tmp_path: Path,
    ) -> None:
        """#295's own bug, reproduced: no IPS and no explicit override."""
        state = FlatFeedState.load(
            tmp_path,
            ips_path=tmp_path / _MISSING_IPS,
            default_exercise_style=None,
        )
        app = create_app(state=state, market_data=_provider())

        payload = app.server.test_client().get("/health").get_json()

        assert payload["status"] == "degraded"
        assert payload["boot_wiring"]["exercise_style_wired"]["ok"] is False

    def test_wired_exercise_style_reports_ok_with_the_resolved_value(
        self,
        tmp_path: Path,
    ) -> None:
        app = create_app(
            state=_fully_wired_state(tmp_path),
            market_data=_provider(),
        )

        payload = app.server.test_client().get("/health").get_json()

        check = payload["boot_wiring"]["exercise_style_wired"]
        assert check["ok"] is True
        assert "EUROPEAN" in check["detail"]

    def test_dirty_state_degrades_status_and_flags_state_persisted(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state = _state(tmp_path)

        def _raise(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("simulated crash mid-write")

        with monkeypatch.context() as patch:
            patch.setattr("deltadewa.persistence.json.dump", _raise)
            with pytest.raises(RuntimeError, match="simulated crash"):
                state.add_position(
                    strike_price=5000.0,
                    maturity_date=_MATURITY,
                    quantity=1,
                    option_type=OptionType.PUT,
                )
        assert state.dirty is True

        app = create_app(state=state, market_data=_provider())
        payload = app.server.test_client().get("/health").get_json()

        assert payload["status"] == "degraded"
        assert payload["boot_wiring"]["state_persisted"]["ok"] is False

    def test_external_write_degrades_status_and_state_file_undisturbed(
        self,
        tmp_path: Path,
    ) -> None:
        app_state = _state(tmp_path)
        app = create_app(state=app_state, market_data=_provider())

        cli_state = FlatFeedState.load(
            tmp_path,
            ips_path=tmp_path / _MISSING_IPS,
            default_exercise_style=ExerciseStyle.EUROPEAN,
            writer_label="import_portfolio_cli",
        )
        cli_state.add_position(
            strike_price=5000.0,
            maturity_date=_MATURITY,
            quantity=1,
            option_type=OptionType.PUT,
        )

        payload = app.server.test_client().get("/health").get_json()

        assert payload["status"] == "degraded"
        check = payload["boot_wiring"]["state_file_undisturbed"]
        assert check["ok"] is False
        # The worker never re-reads the file, so it can only report its
        # OWN last known write (here: none — it booted before any file
        # existed), not who the external write actually came from.
        assert "restart is required" in check["detail"]

    def test_cache_dir_writable_reports_the_resolved_path(
        self,
        tmp_path: Path,
    ) -> None:
        app = create_app(state=_state(tmp_path), market_data=_provider())

        payload = app.server.test_client().get("/health").get_json()

        check = payload["boot_wiring"]["cache_dir_writable"]
        assert check["ok"] is True
        assert check["value"] == str(tmp_path / "cache")

    def test_unwritable_cache_dir_degrades_status(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A file where the cache dir should be: mkdir(parents=True) fails."""
        blocker = tmp_path / "blocker"
        blocker.write_text("not a directory", encoding="utf-8")
        monkeypatch.setenv(
            "DELTADEWA_CACHE_DIR",
            str(blocker / "marketdata-cache"),
        )
        app = create_app(state=_state(tmp_path), market_data=_provider())

        payload = app.server.test_client().get("/health").get_json()

        assert payload["status"] == "degraded"
        assert payload["boot_wiring"]["cache_dir_writable"]["ok"] is False

    def test_missing_cache_manifest_degrades_status(
        self,
        tmp_path: Path,
    ) -> None:
        """No #378 manifest at all: cache_manifest_matches reports false."""
        app = create_app(state=_state(tmp_path), market_data=_provider())

        payload = app.server.test_client().get("/health").get_json()

        assert payload["status"] == "degraded"
        assert payload["boot_wiring"]["cache_manifest_matches"]["ok"] is False

    def test_mismatched_cache_manifest_degrades_status_naming_both_paths(
        self,
        tmp_path: Path,
    ) -> None:
        """A manifest recorded for a different path than this app resolved."""
        recorded_dir = tmp_path / "recorded-elsewhere"
        write_cache_manifest(recorded_dir, {})
        resolved_dir = tmp_path / "cache"
        resolved_dir.mkdir(parents=True, exist_ok=True)
        manifest_name = "refresh-manifest.json"
        (resolved_dir / manifest_name).write_text(
            (recorded_dir / manifest_name).read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        app = create_app(state=_state(tmp_path), market_data=_provider())

        payload = app.server.test_client().get("/health").get_json()

        assert payload["status"] == "degraded"
        check = payload["boot_wiring"]["cache_manifest_matches"]
        assert check["ok"] is False
        assert str(recorded_dir) in check["detail"]
        assert str(resolved_dir) in check["detail"]

    def test_cache_manifest_checks_still_return_http_200_when_degraded(
        self,
        tmp_path: Path,
    ) -> None:
        """Mirrors cache_dir_writable's own HTTP-200-regardless test."""
        app = create_app(state=_state(tmp_path), market_data=_provider())
        client = app.server.test_client()

        response = client.get("/health")

        assert response.status_code == 200
        assert response.get_json()["status"] == "degraded"

    def test_status_ok_still_returns_http_200_even_when_degraded(
        self,
        tmp_path: Path,
    ) -> None:
        """/health stays a liveness probe: HTTP 200 regardless of status."""
        app = create_app(state=_state(tmp_path), market_data=_provider())
        client = app.server.test_client()

        response = client.get("/health")

        assert response.status_code == 200
        assert response.get_json()["status"] == "degraded"


class TestHistory:
    """9d.3 (#445): /health grades the position history."""

    def _client(self, tmp_path: Path) -> object:
        """Build the app as ``wsgi.py`` does: the state's own policy."""
        _write_matching_manifest(tmp_path)
        state = _fully_wired_state(tmp_path)
        app = create_app(
            state=state,
            market_data=_fresh_provider(),
            ips_config=state.ips_config,
        )
        return app.server.test_client()

    def test_a_history_not_started_leaves_status_ok(
        self,
        tmp_path: Path,
    ) -> None:
        client = self._client(tmp_path)

        payload = client.get("/health").get_json()  # type: ignore[attr-defined]

        assert payload["status"] == "ok"
        assert payload["history"]["degraded"] is False
        # #602: with no weekly snapshot, nothing could show a lost record,
        # and /health says so rather than passing it.
        assert [f["condition"] for f in payload["history"]["findings"]] == [
            "LOSS UNCHECKED",
            "NOT STARTED",
        ]
        assert payload["history_error"] is None

    def test_an_unreadable_marks_file_degrades_status_and_names_it(
        self,
        tmp_path: Path,
    ) -> None:
        client = self._client(tmp_path)
        history = tmp_path / "history"
        history.mkdir(exist_ok=True)
        (history / "marks.jsonl").write_text("{not json\n", encoding="utf-8")

        payload = client.get("/health").get_json()  # type: ignore[attr-defined]

        assert payload["status"] == "degraded"
        assert payload["history"]["degraded"] is True
        finding = payload["history"]["findings"][0]
        assert finding["condition"] == "UNREADABLE"
        assert finding["file"] == "marks.jsonl"
        assert finding["degrades"] is True

    def test_a_change_to_a_file_is_seen_on_the_next_request(
        self,
        tmp_path: Path,
    ) -> None:
        client = self._client(tmp_path)
        assert client.get("/health").get_json()["status"] == "ok"  # type: ignore[attr-defined]
        history = tmp_path / "history"
        history.mkdir(exist_ok=True)
        (history / "marks.jsonl").write_text("{not json\n", encoding="utf-8")

        payload = client.get("/health").get_json()  # type: ignore[attr-defined]

        assert payload["status"] == "degraded"

    def test_a_snapshot_that_could_not_be_read_is_said_and_does_not_degrade(
        self,
        tmp_path: Path,
    ) -> None:
        client = self._client(tmp_path)
        weekly = tmp_path / "reports" / "weekly"
        weekly.mkdir(parents=True)
        (weekly / "snapshot-torn.json").write_text("{")

        payload = client.get("/health").get_json()  # type: ignore[attr-defined]

        assert payload["status"] == "ok"
        assert payload["history"]["degraded"] is False
        skipped = [
            f
            for f in payload["history"]["findings"]
            if f["condition"] == "SNAPSHOT SKIPPED"
        ]
        assert [f["file"] for f in skipped] == ["snapshot-torn.json"]
        assert skipped[0]["degrades"] is False

    def test_a_snapshot_damaged_in_place_is_seen_on_the_next_request(
        self,
        tmp_path: Path,
    ) -> None:
        """The directory's own time does not move when a file is rewritten."""
        client = self._client(tmp_path)
        weekly = tmp_path / "reports" / "weekly"
        weekly.mkdir(parents=True)
        path = weekly / "snapshot-w.json"
        path.write_text("{}")
        first = client.get("/health").get_json()  # type: ignore[attr-defined]
        assert [f["condition"] for f in first["history"]["findings"]].count(
            "SNAPSHOT SKIPPED",
        ) == 1

        path.write_text("{} " * 10)

        again = client.get("/health").get_json()  # type: ignore[attr-defined]
        assert again["history"]["findings"][-1]["file"] == "snapshot-w.json"

    @pytest.mark.skipif(
        os.geteuid() == 0,
        reason="root reads a file whatever its mode",
    )
    def test_a_snapshot_made_unreadable_in_place_is_seen(
        self,
        tmp_path: Path,
    ) -> None:
        """A chmod moves neither the file's size nor its modification time."""
        from tests.test_reporting.test_weekly_snapshot import _snapshot

        client = self._client(tmp_path)
        weekly = tmp_path / "reports" / "weekly"
        weekly.mkdir(parents=True)
        path = weekly / "snapshot-w.json"
        path.write_text(json.dumps(_snapshot().to_json_dict()))
        first = client.get("/health").get_json()  # type: ignore[attr-defined]
        assert not any(
            f["condition"] == "SNAPSHOT SKIPPED"
            for f in first["history"]["findings"]
        )

        path.chmod(0o000)
        try:
            again = client.get("/health").get_json()  # type: ignore[attr-defined]
        finally:
            path.chmod(0o600)

        assert any(
            f["condition"] == "SNAPSHOT SKIPPED"
            for f in again["history"]["findings"]
        )

    def test_a_raise_in_the_assessment_is_named_and_degrades(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def _boom(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("boom")

        monkeypatch.setattr(
            "deltadewa.reporting.history_check.assess_program_history",
            _boom,
        )
        client = self._client(tmp_path)

        payload = client.get("/health").get_json()  # type: ignore[attr-defined]

        assert payload["status"] == "degraded"
        assert payload["history"] is None
        assert payload["history_error"] == "RuntimeError"
