"""An instant a reader sees is in the program's zone, whichever that is.

Every surface used to default to the exchange's zone. The program's zone is
policy (``program.timezone``), and ``describe_stamp`` has no default, so
these pin that each surface names the zone it was given. Tokyo is used: it
has no daylight saving and is not New York, so a surface that fell back to
the exchange's zone would print EST or EDT.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from deltadewa.app.chrome import priced_notice
from deltadewa.app.health_checks import check_cache_manifest_matches
from deltadewa.app.pages.design.book import _import_picker_options
from deltadewa.clock import describe_stamp
from deltadewa.marketdata import write_cache_manifest
from deltadewa.reporting.weekly_report import _read_backup_heartbeat_warning
from deltadewa.state import ImportCandidate

if TYPE_CHECKING:
    from pathlib import Path

_TOKYO = ZoneInfo("Asia/Tokyo")
_INSTANT = datetime(2026, 12, 8, 3, 30, tzinfo=UTC)
_TOKYO_TIME = "12:30 JST"


def test_describe_stamp_converts_into_the_zone_it_is_given() -> None:
    """An instant reads in the given zone, with the zone named."""
    assert describe_stamp(_INSTANT, _TOKYO) == f"8 Dec 2026, {_TOKYO_TIME}"


def test_the_header_names_the_programs_zone() -> None:
    """The prices-read line is in the program's zone."""
    text = priced_notice(_INSTANT, _TOKYO)

    assert _TOKYO_TIME in text
    assert "EST" not in text
    assert "EDT" not in text


def test_health_names_the_programs_zone(tmp_path: Path) -> None:
    """The manifest's written-at stamp on /health is in the program's zone."""
    cache_dir = tmp_path / "cache"
    write_cache_manifest(cache_dir, {})
    manifest_path = cache_dir / "refresh-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["written_at"] = _INSTANT.isoformat()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    result = check_cache_manifest_matches(cache_dir, _TOKYO)

    assert _TOKYO_TIME in result.detail


def test_the_import_picker_names_the_programs_zone(tmp_path: Path) -> None:
    """A server file's modified time is in the program's zone."""
    candidate = ImportCandidate(
        path=tmp_path / "book.yaml",
        modified_at=_INSTANT,
    )

    options = _import_picker_options([candidate], _TOKYO)

    assert _TOKYO_TIME in options[0]["label"]


def test_the_backup_caveat_names_the_programs_zone(tmp_path: Path) -> None:
    """The digest's backup-heartbeat caveat is in the program's zone."""
    (tmp_path / ".backup-heartbeat-status.json").write_text(
        json.dumps({"failed_at": _INSTANT.isoformat()}),
        encoding="utf-8",
    )

    warning = _read_backup_heartbeat_warning(tmp_path, _TOKYO)

    assert warning is not None
    assert _TOKYO_TIME in warning
