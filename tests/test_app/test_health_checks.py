"""Unit tests for deltadewa.app.health_checks (#309).

Exercises each boot-wiring check in isolation, against a ``ProgramState``
built directly — no Flask, no ``create_app`` — since these are the object-
materialized assertions ``/health`` composes, not the route itself (see
``tests/test_app/test_health.py`` for the route-level coverage).
"""

from __future__ import annotations

import json
from datetime import UTC, date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from deltadewa.app.health_checks import (
    BOOT_WIRING_CHECKS,
    _age_suffix,
    check_cache_dir_writable,
    check_cache_manifest_matches,
    check_exercise_style_wired,
    check_ips_loaded,
    check_state_file_undisturbed,
    check_state_persisted,
    run_checks,
    summarize,
)
from deltadewa.clock import program_now
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.marketdata import write_cache_manifest
from deltadewa.state import ProgramState
from tests import cold_read
from tests.clock_helpers import days_from_today
from tests.state_helpers import FlatFeedState

_NEW_YORK = ZoneInfo("America/New_York")

_MISSING_IPS = Path("does-not-exist-ips.yaml")
_EXAMPLE_IPS = (
    Path(__file__).parent.parent.parent / "config" / ("ips.example.yaml")
)
# Seeded off the program clock, not pinned: a fixed literal drifts into
# the past under the clock-shift probe and expires the book (#365).
_MATURITY = days_from_today(365)


def _state_no_ips(
    tmp_path: Path,
    *,
    default_exercise_style: ExerciseStyle | None = ExerciseStyle.EUROPEAN,
) -> ProgramState:
    return FlatFeedState.load(
        tmp_path,
        ips_path=tmp_path / _MISSING_IPS,
        default_exercise_style=default_exercise_style,
    )


def _state_with_ips(tmp_path: Path) -> ProgramState:
    ips_path = tmp_path / "ips.yaml"
    ips_path.write_text(_EXAMPLE_IPS.read_text(encoding="utf-8"))
    return FlatFeedState.load(tmp_path, ips_path=ips_path)


class TestCheckIpsLoaded:
    def test_ok_when_ips_loaded(self, tmp_path: Path) -> None:
        result = check_ips_loaded(_state_with_ips(tmp_path))

        assert result.ok is True
        assert result.name == "ips_loaded"

    def test_not_ok_when_ips_missing(self, tmp_path: Path) -> None:
        result = check_ips_loaded(_state_no_ips(tmp_path))

        assert result.ok is False
        assert "No IPS policy is loaded" in result.detail


class TestCheckExerciseStyleWired:
    def test_ok_when_wired_explicitly(self, tmp_path: Path) -> None:
        result = check_exercise_style_wired(_state_no_ips(tmp_path))

        assert result.ok is True
        assert "EUROPEAN" in result.detail

    def test_not_ok_when_unwired(self, tmp_path: Path) -> None:
        state = _state_no_ips(tmp_path, default_exercise_style=None)

        result = check_exercise_style_wired(state)

        assert result.ok is False
        assert "add_position()" in result.detail

    def test_ok_when_wired_from_ips(self, tmp_path: Path) -> None:
        """#295: wired via pricing.exercise_style, not an explicit override."""
        state = _state_with_ips(tmp_path)

        result = check_exercise_style_wired(state)

        assert result.ok is True


class TestCheckStatePersisted:
    def test_ok_when_clean(self, tmp_path: Path) -> None:
        result = check_state_persisted(_state_no_ips(tmp_path))

        assert result.ok is True

    def test_not_ok_when_dirty(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state = _state_no_ips(tmp_path)

        def _raise(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("simulated crash mid-write")

        with monkeypatch.context() as patch:
            patch.setattr("deltadewa.persistence.json.dump", _raise)
            with pytest.raises(RuntimeError):
                state.add_position(
                    strike_price=100.0,
                    maturity_date=_MATURITY,
                    quantity=1,
                    option_type=OptionType.PUT,
                )

        result = check_state_persisted(state)

        assert result.ok is False
        assert "autosave failed" in result.detail


class TestCheckStateFileUndisturbed:
    def test_ok_when_no_external_write(self, tmp_path: Path) -> None:
        result = check_state_file_undisturbed(_state_no_ips(tmp_path))

        assert result.ok is True

    def test_not_ok_after_an_external_write(self, tmp_path: Path) -> None:
        worker = _state_no_ips(tmp_path)
        cli = FlatFeedState.load(
            tmp_path,
            ips_path=tmp_path / _MISSING_IPS,
            default_exercise_style=ExerciseStyle.EUROPEAN,
            writer_label="import_portfolio_cli",
        )
        cli.add_position(
            strike_price=100.0,
            maturity_date=_MATURITY,
            quantity=1,
            option_type=OptionType.PUT,
        )

        result = check_state_file_undisturbed(worker)

        assert result.ok is False
        assert "restart is required" in result.detail


class TestCheckCacheDirWritable:
    def test_ok_for_a_writable_directory(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"

        result = check_cache_dir_writable(cache_dir)

        assert result.ok is True
        assert result.value == str(cache_dir)
        # The probe must not be left behind.
        assert not (cache_dir / ".health-probe").exists()

    def test_not_ok_when_a_path_component_is_a_file(
        self,
        tmp_path: Path,
    ) -> None:
        blocker = tmp_path / "blocker"
        blocker.write_text("not a directory", encoding="utf-8")
        cache_dir = blocker / "marketdata-cache"

        result = check_cache_dir_writable(cache_dir)

        assert result.ok is False
        assert result.value == str(cache_dir)

    def test_creates_the_directory_if_missing(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "does" / "not" / "exist" / "yet"

        result = check_cache_dir_writable(cache_dir)

        assert result.ok is True
        assert cache_dir.is_dir()


class TestCheckCacheManifestMatches:
    """#377/#378: the refresh job's manifest vs. this app's own resolution."""

    def test_not_ok_when_no_manifest_exists(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"

        result = check_cache_manifest_matches(cache_dir, _NEW_YORK)

        assert result.ok is False
        assert "no refresh manifest" in result.detail
        assert result.value == {
            "recorded_cache_dir": None,
            "written_at": None,
            "resolved_cache_dir": str(cache_dir),
        }

    def test_ok_when_manifest_matches_resolved_cache_dir(
        self,
        tmp_path: Path,
    ) -> None:
        cache_dir = tmp_path / "cache"
        write_cache_manifest(cache_dir, {})

        result = check_cache_manifest_matches(cache_dir, _NEW_YORK)

        assert result.ok is True
        assert result.value is not None
        assert result.value["recorded_cache_dir"] == str(cache_dir)
        assert result.value["resolved_cache_dir"] == str(cache_dir)

    def test_a_manifest_written_after_the_app_started_says_to_restart(
        self,
        tmp_path: Path,
    ) -> None:
        """The pages say to restart; /health says the same, in words (#675)."""
        cache_dir = tmp_path / "cache"
        write_cache_manifest(cache_dir, {})
        started = program_now(UTC) - timedelta(hours=3)

        after = check_cache_manifest_matches(
            cache_dir,
            _NEW_YORK,
            resolved_at=started,
        )
        before = check_cache_manifest_matches(
            cache_dir,
            _NEW_YORK,
            resolved_at=program_now(UTC) + timedelta(hours=1),
        )

        assert after.ok is True  # a refresh is not a fault
        assert "written after the app started: restart to price on it" in (
            after.detail
        )
        assert "restart" not in before.detail

    def test_not_ok_when_manifest_recorded_a_different_path(
        self,
        tmp_path: Path,
    ) -> None:
        recorded_dir = tmp_path / "recorded-elsewhere"
        write_cache_manifest(recorded_dir, {})
        resolved_dir = tmp_path / "cache"
        # Simulate a divergent resolution: copy the manifest to the
        # *resolved* directory this app process actually checks, still
        # recording the other (different) cache_dir inside it.
        resolved_dir.mkdir(parents=True, exist_ok=True)
        manifest_name = (recorded_dir / "refresh-manifest.json").name
        (resolved_dir / manifest_name).write_text(
            (recorded_dir / manifest_name).read_text(encoding="utf-8"),
            encoding="utf-8",
        )

        result = check_cache_manifest_matches(resolved_dir, _NEW_YORK)

        assert result.ok is False
        assert str(recorded_dir) in result.detail
        assert str(resolved_dir) in result.detail
        assert result.value is not None
        assert result.value["recorded_cache_dir"] == str(recorded_dir)
        assert result.value["resolved_cache_dir"] == str(resolved_dir)

    def test_not_ok_and_does_not_raise_for_a_corrupt_manifest(
        self,
        tmp_path: Path,
    ) -> None:
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir(parents=True)
        (cache_dir / "refresh-manifest.json").write_text(
            "{not valid json",
            encoding="utf-8",
        )

        result = check_cache_manifest_matches(cache_dir, _NEW_YORK)

        assert result.ok is False
        assert "no refresh manifest" in result.detail

    def test_a_written_at_with_no_offset_is_read_as_utc(
        self,
        tmp_path: Path,
    ) -> None:
        """#597: the subtraction raised TypeError and took ``/health`` down."""
        cache_dir = tmp_path / "cache"
        write_cache_manifest(cache_dir, {})
        path = cache_dir / "refresh-manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["written_at"] = manifest["written_at"].removesuffix("+00:00")
        path.write_text(json.dumps(manifest), encoding="utf-8")

        result = check_cache_manifest_matches(cache_dir, _NEW_YORK)

        assert result.ok is True
        assert "about 0.0 hours ago" in result.detail


class TestRunChecksAndSummarize:
    def test_run_checks_returns_one_result_per_registered_name(
        self,
        tmp_path: Path,
    ) -> None:
        results = run_checks(
            _state_with_ips(tmp_path),
            cache_dir=tmp_path / "cache",
        )

        assert tuple(r.name for r in results) == BOOT_WIRING_CHECKS

    def test_summarize_is_ok_when_everything_passes(
        self,
        tmp_path: Path,
    ) -> None:
        cache_dir = tmp_path / "cache"
        write_cache_manifest(cache_dir, {})  # cache_manifest_matches: ok
        results = run_checks(
            _state_with_ips(tmp_path),
            cache_dir=cache_dir,
        )

        status, boot_wiring = summarize(results)

        assert status == "ok"
        assert set(boot_wiring) == set(BOOT_WIRING_CHECKS)
        assert all(entry["ok"] for entry in boot_wiring.values())

    def test_summarize_is_degraded_when_one_check_fails(
        self,
        tmp_path: Path,
    ) -> None:
        results = run_checks(
            _state_no_ips(tmp_path),  # ips_loaded will be False
            cache_dir=tmp_path / "cache",
        )

        status, _boot_wiring = summarize(results)

        assert status == "degraded"

    def test_summarize_includes_value_only_when_present(
        self,
        tmp_path: Path,
    ) -> None:
        results = run_checks(
            _state_no_ips(tmp_path),
            cache_dir=tmp_path / "cache",
        )
        _status, boot_wiring = summarize(results)

        # ips_loaded never carries a structured value.
        assert "value" not in boot_wiring["ips_loaded"]
        # cache_dir_writable always does.
        assert "value" in boot_wiring["cache_dir_writable"]


def test_the_manifest_age_is_read_from_the_program_clock() -> None:
    """B10: /health and the pages share one clock, so a pin moves both."""
    # The pin is noon in the program's zone: 17:00 UTC on this winter day.
    written = "2027-03-10T11:00:00+00:00"

    with cold_read.program_day(date(2027, 3, 10)):
        suffix = _age_suffix(written)

    assert suffix == ", about 6.0 hours ago"
