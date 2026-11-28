"""Tests for the option-chain and rate readings (9b).

The chain is a few megabytes, so these pin what is specific to it: it is
cached raw and parsed on read, the previous session's copy is kept, a payload
that does not parse never replaces a good cache entry, the write is atomic,
and a read-only app does not decode it again on every page render.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests

from deltadewa.ips_config import ChainSource
from deltadewa.marketdata import (
    CboeFredProvider,
    MarketDataError,
    MarketDataUnavailableError,
    Source,
    StaticProvider,
)
from deltadewa.marketdata import cboe_fred_provider as provider_module
from deltadewa.marketdata import marketdata_chain as chain_module
from deltadewa.marketdata.marketdata_chain import parse_marketdata_chain
from tests.chain_builders import SESSION, standard_chain
from tests.marketdata_builders import close_stamp, md_response

_TOKEN = "test-token-not-a-secret"  # ruff: ignore[hardcoded-password-string]

_DGS_CSV = (
    "observation_date,DGS1\n2026-11-11,.\n2026-11-12,4.55\n2026-11-13,4.60\n"
)

#: One session either side of the default chain's (Monday 2026-11-16).
_PREVIOUS_SESSION = date(2026, 11, 13)
_NEXT_SESSION = date(2026, 11, 17)


@pytest.fixture(name="wanted")
def _wanted(monkeypatch: pytest.MonkeyPatch) -> list[date]:
    """The session a fetch asks for; a test moves it by assigning ``[0]``."""
    asked = [SESSION]
    for module in (chain_module, provider_module):
        # Both the request and the skip ask which session is newest (#524).
        monkeypatch.setattr(
            module,
            "latest_closed_session",
            lambda _now: asked[0],
        )
    return asked


class _Vendor:
    """A fake session serving whatever the test last told it to.

    Each dated request gets that date's synthetic chain at ``spot``, unless
    ``body`` is set (a broken or non-JSON answer).
    """

    def __init__(self, *, spot: float = 5000.0) -> None:
        self.spot = spot
        self.body: object | None = None
        self.session = MagicMock(spec=requests.Session)
        self.session.get.side_effect = self._get

    def _get(self, _url: str, **kwargs: Any) -> MagicMock:
        response = MagicMock()
        response.status_code = 200
        if isinstance(self.body, Exception):
            response.json.side_effect = self.body
        elif self.body is not None:
            response.json.return_value = self.body
        else:
            response.json.return_value = md_response(
                session=date.fromisoformat(kwargs["params"]["date"]),
                spot=self.spot,
            )
        return response


def _provider(
    tmp_path: Path, vendor: _Vendor, **kwargs: Any
) -> CboeFredProvider:
    return CboeFredProvider(
        cache_dir=tmp_path,
        session=vendor.session,
        chain_source=ChainSource.MARKETDATA,
        marketdata_token=_TOKEN,
        **kwargs,
    )


def _reader(tmp_path: Path, **kwargs: Any) -> CboeFredProvider:
    return CboeFredProvider(
        cache_dir=tmp_path,
        chain_source=ChainSource.MARKETDATA,
        read_only=True,
        **kwargs,
    )


def _csv_response(text: str) -> MagicMock:
    response = MagicMock()
    response.text = text
    response.raise_for_status = MagicMock()
    return response


def _cached(path: Path) -> dict[str, Any]:
    return dict(json.loads(path.read_text())["value"])


def _spot(payload: dict[str, Any]) -> float:
    return float(payload["response"]["underlyingPrice"][0])


@pytest.mark.usefixtures("wanted")
class TestOptionChain:
    """CboeFredProvider.get_option_chain."""

    def test_live_fetch_parses_dates_and_caches_the_raw_payload(
        self,
        tmp_path: Path,
    ) -> None:
        provider = _provider(tmp_path, _Vendor())

        observation = provider.get_option_chain("SPX")

        assert observation.source is Source.LIVE
        assert observation.value.session_date == SESSION
        assert observation.as_of == datetime.fromtimestamp(
            close_stamp(SESSION),
            tz=UTC,
        )
        assert observation.fetched_at is not None
        cached = _cached(tmp_path / "mdchain_SPX.json")
        assert cached["session_date"] == SESSION.isoformat()
        assert _spot(cached) == pytest.approx(5000.0)

    def test_a_fresh_cache_entry_avoids_a_second_download(
        self,
        tmp_path: Path,
    ) -> None:
        vendor = _Vendor()
        provider = _provider(tmp_path, vendor)

        provider.get_option_chain("SPX")
        second = provider.get_option_chain("SPX")

        assert vendor.session.get.call_count == 1
        assert second.source is Source.CACHED

    def test_the_previous_session_is_kept_beside_the_new_one(
        self,
        tmp_path: Path,
        wanted: list[date],
    ) -> None:
        vendor = _Vendor(spot=5000.0)
        provider = _provider(tmp_path, vendor, force_fetch=True)
        provider.get_option_chain("SPX")
        wanted[0], vendor.spot = _NEXT_SESSION, 5100.0

        provider.get_option_chain("SPX")

        current = _cached(tmp_path / "mdchain_SPX.json")
        previous = _cached(tmp_path / "mdchain_SPX.prev.json")
        assert _spot(current) == pytest.approx(5100.0)
        assert _spot(previous) == pytest.approx(5000.0)

    def test_no_temporary_file_is_left_behind(self, tmp_path: Path) -> None:
        _provider(tmp_path, _Vendor()).get_option_chain("SPX")

        assert sorted(p.name for p in tmp_path.iterdir()) == [
            "mdchain_SPX.json",
        ]

    @pytest.mark.parametrize(
        "broken",
        [
            {"s": "ok"},
            {
                "s": "ok",
                "optionSymbol": [],
                "bid": [],
                "ask": [],
                "underlyingPrice": [],
            },
            ValueError("not json"),
        ],
        ids=["no-columns", "no-contracts", "not-json"],
    )
    def test_a_bad_answer_never_replaces_a_good_cache_entry(
        self,
        tmp_path: Path,
        wanted: list[date],
        broken: object,
    ) -> None:
        vendor = _Vendor()
        provider = _provider(tmp_path, vendor, force_fetch=True)
        provider.get_option_chain("SPX")
        before = (tmp_path / "mdchain_SPX.json").read_text()
        wanted[0], vendor.body = _NEXT_SESSION, broken

        observation = provider.get_option_chain("SPX")

        assert observation.source is Source.STALE
        assert observation.value.spot == pytest.approx(5000.0)
        assert (tmp_path / "mdchain_SPX.json").read_text() == before

    def test_a_bad_answer_with_no_cache_raises_market_data_error(
        self,
        tmp_path: Path,
    ) -> None:
        vendor = _Vendor()
        vendor.body = {"s": "ok"}

        with pytest.raises(MarketDataError):
            _provider(tmp_path, vendor).get_option_chain("SPX")

        assert not (tmp_path / "mdchain_SPX.json").exists()

    def test_a_network_failure_falls_back_to_the_stale_chain(
        self,
        tmp_path: Path,
        wanted: list[date],
    ) -> None:
        vendor = _Vendor()
        provider = _provider(tmp_path, vendor, ttl=timedelta(seconds=0))
        provider.get_option_chain("SPX")
        wanted[0] = _NEXT_SESSION
        vendor.session.get.side_effect = requests.ConnectionError("offline")

        observation = provider.get_option_chain("SPX")

        assert observation.source is Source.STALE
        assert observation.value.session_date == SESSION

    def test_no_cache_and_no_network_raises(self, tmp_path: Path) -> None:
        vendor = _Vendor()
        vendor.session.get.side_effect = requests.ConnectionError("offline")

        with pytest.raises(MarketDataError):
            _provider(tmp_path, vendor).get_option_chain("SPX")

    def test_only_spx_is_supported(self, tmp_path: Path) -> None:
        vendor = _Vendor()

        with pytest.raises(MarketDataError, match="SPX only"):
            _provider(tmp_path, vendor).get_option_chain("NDX")

        vendor.session.get.assert_not_called()

    def test_a_write_that_fails_part_way_leaves_the_old_entry_readable(
        self,
        tmp_path: Path,
        wanted: list[date],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        vendor = _Vendor()
        provider = _provider(tmp_path, vendor, force_fetch=True)
        provider.get_option_chain("SPX")
        before = (tmp_path / "mdchain_SPX.json").read_text()
        wanted[0], vendor.spot = _NEXT_SESSION, 5100.0
        real_replace = Path.replace

        def failing_replace(self: Path, target: Path) -> Path:
            if Path(target).name == "mdchain_SPX.json":
                raise OSError("disk full")
            return real_replace(self, target)

        monkeypatch.setattr(Path, "replace", failing_replace)

        with pytest.raises(OSError, match="disk full"):
            provider.get_option_chain("SPX")

        assert (tmp_path / "mdchain_SPX.json").read_text() == before
        assert not list(tmp_path.glob("*.tmp"))


class TestSkippingAChainAlreadyHeld:
    """A forced fetch asks only when something newer can be released (#524)."""

    def _job(
        self,
        tmp_path: Path,
        vendor: _Vendor,
        **kwargs: Any,
    ) -> CboeFredProvider:
        return _provider(tmp_path, vendor, force_fetch=True, **kwargs)

    @pytest.mark.usefixtures("wanted")
    def test_the_newest_session_held_means_no_request_and_a_live_result(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        vendor = _Vendor()
        first = self._job(tmp_path, vendor).get_option_chain("SPX")

        with caplog.at_level(logging.INFO):
            second = self._job(tmp_path, vendor).get_option_chain("SPX")

        assert vendor.session.get.call_count == 1
        # What a successful fetch would give: LIVE, and a fresh stamp, so
        # the TTL cannot grade the newest chain there is as stale.
        assert second.source is Source.LIVE
        assert first.fetched_at is not None
        assert second.fetched_at is not None
        assert second.fetched_at > first.fetched_at
        assert second.value.session_date == SESSION
        on_disk = json.loads((tmp_path / "mdchain_SPX.json").read_text())
        assert on_disk["fetched_at"] == second.fetched_at.isoformat()
        assert not (tmp_path / "mdchain_SPX.prev.json").exists()
        assert "no chain request made" in caplog.text

    def test_a_newer_releasable_session_is_requested(
        self,
        tmp_path: Path,
        wanted: list[date],
    ) -> None:
        vendor = _Vendor()
        self._job(tmp_path, vendor).get_option_chain("SPX")
        wanted[0] = _NEXT_SESSION

        observation = self._job(tmp_path, vendor).get_option_chain("SPX")

        assert vendor.session.get.call_count == 2
        assert observation.value.session_date == _NEXT_SESSION

    def test_a_late_release_is_asked_for_again_by_the_next_run(
        self,
        tmp_path: Path,
        wanted: list[date],
    ) -> None:
        """It compares with the session wanted, not the file's age."""
        vendor = _Vendor()
        self._job(tmp_path, vendor).get_option_chain("SPX")
        wanted[0] = _NEXT_SESSION
        vendor.session.get.side_effect = requests.ConnectionError("not yet")

        late = self._job(tmp_path, vendor).get_option_chain("SPX")
        again = self._job(tmp_path, vendor).get_option_chain("SPX")

        assert (late.source, again.source) == (Source.STALE, Source.STALE)
        assert vendor.session.get.call_count == 3

    @pytest.mark.usefixtures("wanted")
    def test_it_can_be_made_to_ask_anyway(self, tmp_path: Path) -> None:
        vendor = _Vendor(spot=5000.0)
        self._job(tmp_path, vendor).get_option_chain("SPX")
        vendor.spot = 5001.0

        corrected = self._job(
            tmp_path,
            vendor,
            refetch_chain=True,
        ).get_option_chain("SPX")

        assert vendor.session.get.call_count == 2
        assert corrected.value.spot == pytest.approx(5001.0)

    def test_asking_again_for_a_session_does_not_overwrite_prev(
        self,
        tmp_path: Path,
        wanted: list[date],
    ) -> None:
        """``.prev`` stays the previous *session*, not the last fetch."""
        vendor = _Vendor(spot=4900.0)
        wanted[0] = _PREVIOUS_SESSION
        self._job(tmp_path, vendor).get_option_chain("SPX")
        wanted[0] = SESSION
        for spot in (5000.0, 5001.0):
            vendor.spot = spot
            self._job(
                tmp_path,
                vendor,
                refetch_chain=True,
            ).get_option_chain("SPX")

        current = _cached(tmp_path / "mdchain_SPX.json")
        previous = _cached(tmp_path / "mdchain_SPX.prev.json")
        assert _spot(current) == pytest.approx(5001.0)
        assert _spot(previous) == pytest.approx(4900.0)

    @pytest.mark.usefixtures("wanted")
    def test_a_held_entry_that_does_not_parse_is_fetched_again(
        self,
        tmp_path: Path,
    ) -> None:
        vendor = _Vendor()
        self._job(tmp_path, vendor).get_option_chain("SPX")
        path = tmp_path / "mdchain_SPX.json"
        entry = json.loads(path.read_text())
        del entry["value"]["response"]["bid"]
        path.write_text(json.dumps(entry))

        observation = self._job(tmp_path, vendor).get_option_chain("SPX")

        assert vendor.session.get.call_count == 2
        assert observation.value.quotes


@pytest.mark.usefixtures("wanted")
class TestReadOnlyChain:
    """The app's read-only provider reads what the job wrote."""

    def _write(self, tmp_path: Path, *, spot: float = 5000.0) -> None:
        _provider(
            tmp_path,
            _Vendor(spot=spot),
            force_fetch=True,
            refetch_chain=True,
        ).get_option_chain("SPX")

    def test_reads_a_warm_cache_without_a_network(self, tmp_path: Path) -> None:
        self._write(tmp_path)
        session = MagicMock(spec=requests.Session)

        observation = _reader(tmp_path, session=session).get_option_chain("SPX")

        assert observation.source is Source.CACHED
        assert observation.value.session_date == SESSION
        session.get.assert_not_called()

    def test_a_cache_past_its_ttl_reads_stale_never_fails(
        self,
        tmp_path: Path,
    ) -> None:
        self._write(tmp_path)
        reader = _reader(tmp_path, ttl=timedelta(seconds=0))

        assert reader.get_option_chain("SPX").source is Source.STALE

    def test_a_cold_cache_raises_market_data_error(
        self,
        tmp_path: Path,
    ) -> None:
        with pytest.raises(MarketDataError):
            _reader(tmp_path).get_option_chain("SPX")

    def test_the_parse_is_not_repeated_while_the_file_is_unchanged(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._write(tmp_path)
        calls: list[int] = []

        def counting(payload):
            calls.append(1)
            return parse_marketdata_chain(payload)

        monkeypatch.setattr(
            provider_module,
            "parse_marketdata_chain",
            counting,
        )
        reader = _reader(tmp_path)

        first = reader.get_option_chain("SPX")
        second = reader.get_option_chain("SPX")

        assert len(calls) == 1
        assert second.value is first.value
        assert second.source is Source.CACHED

    def test_a_new_file_is_parsed_again(self, tmp_path: Path) -> None:
        self._write(tmp_path)
        reader = _reader(tmp_path)
        assert reader.get_option_chain("SPX").value.spot == pytest.approx(
            5000.0,
        )
        self._write(tmp_path, spot=5100.0)

        assert reader.get_option_chain("SPX").value.spot == pytest.approx(
            5100.0,
        )


class TestRate:
    """CboeFredProvider.get_rate."""

    def test_returns_the_latest_yield_in_percent_skipping_gaps(
        self,
        tmp_path: Path,
    ) -> None:
        session = MagicMock(spec=requests.Session)
        session.get.return_value = _csv_response(_DGS_CSV)
        provider = CboeFredProvider(cache_dir=tmp_path, session=session)

        observation = provider.get_rate("DGS1")

        assert observation.value == pytest.approx(4.60)
        assert observation.as_of == datetime(2026, 11, 13, tzinfo=UTC)
        assert observation.source is Source.LIVE
        assert "id=DGS1" in session.get.call_args.args[0]
        assert (tmp_path / "rate_DGS1.json").exists()

    def test_falls_back_to_the_stale_cache(self, tmp_path: Path) -> None:
        session = MagicMock(spec=requests.Session)
        session.get.return_value = _csv_response(_DGS_CSV)
        provider = CboeFredProvider(
            cache_dir=tmp_path,
            ttl=timedelta(seconds=0),
            session=session,
        )
        provider.get_rate("DGS1")
        session.get.side_effect = requests.ConnectionError("offline")

        observation = provider.get_rate("DGS1")

        assert observation.source is Source.STALE
        assert observation.value == pytest.approx(4.60)


class TestUnreadableSeries:
    """A page that is not the CSV expected is a failed fetch, not a crash.

    Only MarketDataError is contained per series by the refresh job; a bare
    KeyError, IndexError or pandas error used to escape and be reported as
    a total outage.
    """

    @pytest.mark.parametrize(
        "body",
        [
            "observation_date,DGS1\n",  # no rows
            "observation_date,DGS1\n2026-11-13,.\n",  # only a gap
            "observation_date,OTHER\n2026-11-13,4.6\n",  # renamed column
            "<html><body>Service unavailable</body></html>",
            "",
        ],
    )
    def test_is_a_market_data_error(self, tmp_path: Path, body: str) -> None:
        session = MagicMock(spec=requests.Session)
        session.get.return_value = _csv_response(body)
        provider = CboeFredProvider(cache_dir=tmp_path, session=session)

        with pytest.raises(MarketDataError):
            provider.get_rate("DGS1")

        assert not (tmp_path / "rate_DGS1.json").exists()

    def test_falls_back_to_the_cache_instead_of_replacing_it(
        self,
        tmp_path: Path,
    ) -> None:
        session = MagicMock(spec=requests.Session)
        session.get.return_value = _csv_response(_DGS_CSV)
        provider = CboeFredProvider(
            cache_dir=tmp_path,
            session=session,
            force_fetch=True,
        )
        provider.get_rate("DGS1")
        session.get.return_value = _csv_response("<html>oops</html>")

        observation = provider.get_rate("DGS1")

        assert observation.source is Source.STALE
        assert observation.value == pytest.approx(4.60)


class TestStaticProvider:
    """StaticProvider serves registered rates and chains, deterministically."""

    def test_rate_and_chain_are_static_observations(self) -> None:
        chain = parse_marketdata_chain(standard_chain())
        provider = StaticProvider(rates={"DGS1": 4.6}, chains={"SPX": chain})

        rate = provider.get_rate("DGS1")
        observed = provider.get_option_chain("SPX")

        assert rate.value == pytest.approx(4.6)
        assert rate.source is Source.STATIC
        assert observed.value is chain
        assert observed.source is Source.STATIC

    def test_unregistered_series_and_underlying_raise(self) -> None:
        provider = StaticProvider()

        with pytest.raises(MarketDataUnavailableError):
            provider.get_rate("DGS1")
        with pytest.raises(MarketDataUnavailableError):
            provider.get_option_chain("SPX")
