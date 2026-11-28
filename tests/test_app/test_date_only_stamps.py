"""A date-only observation is a date, never an instant (#506).

A market series gives each reading a date; the provider holds it as midnight
UTC. Converted to New York it used to print as the evening before, with an
invented 19:00 (20:00 in summer). Dates here are invented, one either side of
the daylight-saving change.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pytest

from deltadewa.analysis.market_environment import DataQuality
from deltadewa.analysis.spot_reading import SpotReading
from deltadewa.app.chrome import build_chrome
from deltadewa.app.factory import create_app
from deltadewa.app.pages.monitor import _spot_headline
from deltadewa.app.provenance_panel import build_provenance_panel
from deltadewa.clock import describe_stamp, is_date_only, program_now
from deltadewa.marketdata import Observation, Source
from tests.test_app.freshness_fixtures import GradedProvider
from tests.test_app.test_design import _collect_text
from tests.test_app.test_health import _fully_wired_state

if TYPE_CHECKING:
    from pathlib import Path

_NEW_YORK = ZoneInfo("America/New_York")
_WINTER = datetime(2027, 1, 15, tzinfo=UTC)
_SUMMER = datetime(2027, 7, 15, tzinfo=UTC)


@pytest.mark.parametrize(
    ("stamp", "shown"),
    [
        (_WINTER, "2027-01-15"),
        (_SUMMER, "2027-07-15"),
        # A bare date from a hand-edited file reads as naive midnight.
        (datetime(2027, 1, 15), "2027-01-15"),
    ],
    ids=["winter", "summer", "naive"],
)
def test_a_date_stays_that_date_with_no_time(
    stamp: datetime,
    shown: str,
) -> None:
    assert is_date_only(stamp)
    assert describe_stamp(stamp, _NEW_YORK) == shown


@pytest.mark.parametrize(
    ("stamp", "shown"),
    [
        (datetime(2027, 1, 15, 14, 30, tzinfo=UTC), "2027-01-15 09:30 EST"),
        (datetime(2027, 7, 15, 14, 30, tzinfo=UTC), "2027-07-15 10:30 EDT"),
        # Midnight in New York is a time someone recorded, not a bare date.
        (datetime(2027, 1, 15, tzinfo=_NEW_YORK), "2027-01-15 00:00 EST"),
        (datetime(2027, 1, 15, 9, 30), "2027-01-15 09:30"),
    ],
    ids=["winter", "summer", "new-york-midnight", "naive-instant"],
)
def test_an_instant_keeps_its_time_and_zone(
    stamp: datetime,
    shown: str,
) -> None:
    assert not is_date_only(stamp)
    assert describe_stamp(stamp, _NEW_YORK) == shown


@dataclass
class _DatedProvider(GradedProvider):
    """Every series dated ``dated``; the VIX one day older than the rest."""

    dated: datetime = _WINTER

    def _observed(self, value: object) -> Observation[object]:
        return Observation(
            value=value,
            source=Source.CACHED,
            as_of=self.dated,
            fetched_at=program_now(),
        )

    def get_vix(self) -> Observation[float]:
        older = self.dated.replace(day=self.dated.day - 1)
        return Observation(
            value=18.0,
            source=Source.CACHED,
            as_of=older,
            fetched_at=program_now(),
        )


@pytest.mark.parametrize("dated", [_WINTER, _SUMMER], ids=["winter", "summer"])
def test_the_banner_prints_the_date_health_reports_for_the_oldest_series(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dated: datetime,
) -> None:
    monkeypatch.setenv("DELTADEWA_CACHE_DIR", str(tmp_path / "cache"))
    state = _fully_wired_state(tmp_path)
    provider = _DatedProvider(
        spot_prices={"SPX": 5000.0},
        vix=18.0,
        source=Source.CACHED,
        dated=dated,
    )
    app = create_app(
        state=state,
        market_data=provider,
        ips_config=state.ips_config,
    )
    market = app.server.test_client().get("/health").get_json()["market_data"]
    reported = datetime.fromisoformat(market["as_of"])

    from deltadewa.analysis.market_environment import (
        assess_market_environment,
    )
    from deltadewa.analysis.provenance import build_provenance_ledger

    assert state.ips_config is not None
    ledger = build_provenance_ledger(
        assess_market_environment(
            provider,
            state.ips_config.market_environment,
        ),
        state.portfolio,
        state.ips_config.pricing_inputs,
        as_of=program_now().date(),
    )
    banner = _collect_text(build_chrome(ledger))
    panel = _collect_text(build_provenance_panel(ledger))

    wanted = f"{reported:%Y-%m-%d}"
    assert reported == dated.replace(day=dated.day - 1)
    assert f"Data as of {wanted} (" in banner
    assert wanted in panel
    for text in (banner, panel):
        assert "19:00" not in text
        assert "20:00" not in text


@pytest.mark.parametrize("dated", [_WINTER, _SUMMER], ids=["winter", "summer"])
def test_monitors_observed_spot_line_prints_the_date(
    dated: datetime,
) -> None:
    reading = SpotReading(
        book_spot=5000.0,
        observed_spot=5010.0,
        quality=DataQuality.CACHED,
        as_of=dated,
        fetched_at=program_now(),
    )

    text = _collect_text(_spot_headline(reading, "SPX", 2.0))

    assert f"as of {dated:%Y-%m-%d})" in text
