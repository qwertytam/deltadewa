"""Tests for deltadewa.marketdata.refresh."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import urlparse

import pytest
import requests

from deltadewa.marketdata import (
    CACHE_MANIFEST_FILENAME,
    CboeFredProvider,
    Source,
)
from deltadewa.marketdata import cboe_fred_provider as _cfp_module
from deltadewa.marketdata import marketdata_chain as _chain_module
from deltadewa.marketdata import refresh as refresh_module
from deltadewa.marketdata.refresh import (
    ReadBack,
    main,
    refresh_all,
    verify_read_back,
)
from tests.chain_builders import SESSION
from tests.marketdata_builders import md_response

_TOKEN = "test-token-not-a-secret"  # ruff: ignore[hardcoded-password-string]


class _IncrementingClock:
    """Stand-in for ``datetime`` with a controllable, strictly-advancing clock.

    Patched into ``cboe_fred_provider``'s ``datetime`` name so
    ``_DiskCache``'s ``fetched_at`` stamps advance deterministically
    instead of depending on wall-clock timing between two fast, mocked
    fetches — needed to *provably* order two writes to the same on-disk
    cache key (see ``TestVerifyReadBack``'s vix/vix_history test).
    """

    def __init__(self, start: datetime, step: timedelta) -> None:
        self._next = start
        self._step = step

    def now(self, tz: Any = None) -> datetime:
        """Return the next tick, then advance."""
        value = self._next
        self._next += self._step
        return value

    @staticmethod
    def fromisoformat(value: str) -> datetime:
        """Delegate to the real ``datetime.fromisoformat``."""
        return datetime.fromisoformat(value)


# Reuses the CSV fixtures' shape from test_cboe_fred_provider.py — kept
# local (rather than imported) since dispatch-by-URL below needs a
# multi-row SKEW series for the percentile call, distinct from that
# module's single-row default.
_SPX_CSV = "DATE,SPX\n06/15/2026,5000.0\n"
_VIX_CSV = "DATE,OPEN,HIGH,LOW,CLOSE\n06/15/2026,16.0,16.5,15.5,16.5\n"
# Long enough to cover any IPS skew window the refresh job may pass
# (#317: the job fetches the percentile at the IPS window, and the
# provider refuses to rank a series shorter than it). One row per calendar
# day; the dates only need to be distinct and sortable.
_SKEW_SESSIONS = 1300
_SKEW_CSV = (
    "DATE,SKEW\n"
    + "\n".join(
        f"{date(2021, 1, 1) + timedelta(days=i):%m/%d/%Y},{120.0 + (i % 40)}"
        for i in range(_SKEW_SESSIONS)
    )
    + "\n"
)
_DGS1_CSV = "observation_date,DGS1\n2026-11-12,4.55\n2026-11-13,4.60\n"
_VIXCLS_CSV = (
    "observation_date,VIXCLS\n"
    + "\n".join(f"2026-{(i % 12) + 1:02d}-01,{12.0 + i}" for i in range(10))
    + "\n"
)


def _mock_response(text: str) -> MagicMock:
    response = MagicMock()
    response.text = text
    response.raise_for_status = MagicMock()
    return response


#: The chain vendor's host, as a request-URL substring.
_CHAIN_HOST = "api.marketdata.app"


def _chain_response(kwargs: dict[str, Any]) -> MagicMock:
    """Answer a dated chain request with that session's synthetic chain."""
    asked = date.fromisoformat(kwargs["params"]["date"])
    chain = MagicMock()
    chain.status_code = 200
    chain.json.return_value = md_response(session=asked)
    return chain


def _chain_writer(tmp_path: Path, session: MagicMock) -> CboeFredProvider:
    """A forced-fetch writer with the chain source configured."""
    return CboeFredProvider(
        cache_dir=tmp_path,
        force_fetch=True,
        session=session,
        marketdata_token=_TOKEN,
    )


def _dispatching_session(
    *,
    fail_url_substrings: frozenset[str] = frozenset(),
) -> MagicMock:
    """Fake ``requests.Session`` serving a distinct canned CSV per series.

    A single ``return_value`` (as the provider's own test module uses)
    can't cover a whole refresh run: SPX/SKEW/VIX-family/VIXCLS each need
    their own column layout. *fail_url_substrings* names request-URL
    substrings that should raise ``ConnectionError`` instead — e.g.
    ``{"VIXCLS"}`` fails only the FRED-sourced VIX series, leaving the
    CBOE-sourced ones (term structure, SKEW, spot) to succeed, for
    partial-failure tests.
    """

    def _get(url: str, **kwargs: Any) -> MagicMock:
        for needle in fail_url_substrings:
            if needle in url:
                raise requests.ConnectionError(f"offline: {needle}")
        if _CHAIN_HOST in url:
            return _chain_response(kwargs)
        if "fred.stlouisfed.org" in urlparse(url).netloc:
            return _mock_response(
                _DGS1_CSV if "id=DGS1" in url else _VIXCLS_CSV,
            )
        if "SPX_History.csv" in url:
            return _mock_response(_SPX_CSV)
        if "SKEW_History.csv" in url:
            return _mock_response(_SKEW_CSV)
        return _mock_response(_VIX_CSV)  # VIX9D/VIX/VIX3M/VIX6M/VIX1Y legs

    session = MagicMock(spec=requests.Session)
    session.get.side_effect = _get
    return session


_EXAMPLE_IPS = Path(__file__).parents[2] / "config" / "ips.example.yaml"


def _factory(session: MagicMock):
    """Stand in for ``CboeFredProvider(...)`` with the fake session wired."""

    def build(**kwargs: Any) -> CboeFredProvider:
        return CboeFredProvider(session=session, **kwargs)

    return build


def _ips_with_chain(tmp_path: Path) -> Path:
    """The shipped example policy, which feeds the program."""
    path = tmp_path / "ips-chain.yaml"
    path.write_text(_EXAMPLE_IPS.read_text())
    return path


@pytest.fixture(autouse=True)
def _hermetic(
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep every run off this machine's policy, book and calendar.

    ``main()``'s defaults are ``config/ips.yaml`` and ``exports/``, which a
    developer's checkout has and CI does not.
    """
    monkeypatch.setattr(
        refresh_module,
        "_DEFAULT_IPS_PATH",
        # Not in tmp_path: some tests assert nothing was written there.
        _ips_with_chain(tmp_path_factory.mktemp("policy")),
    )
    monkeypatch.setattr(
        refresh_module,
        "_DEFAULT_EXPORTS_DIR",
        tmp_path / "exports",
    )
    monkeypatch.setenv("MARKETDATA_TOKEN", "test-token")
    # The synthetic chain's expiries are fixed dates: ask for its own session.
    for module in (_chain_module, _cfp_module):
        monkeypatch.setattr(
            module,
            "latest_closed_session",
            lambda _now: SESSION,
        )


def _run_main(
    tmp_path: Path,
    *extra: str,
    fail: frozenset[str] = frozenset(),
) -> tuple[int, MagicMock]:
    """Run ``main()`` on the fake network; return its code and the ping mock."""
    session = _dispatching_session(fail_url_substrings=fail)
    with (
        patch.object(
            refresh_module,
            "CboeFredProvider",
            side_effect=_factory(session),
        ),
        patch.object(refresh_module, "ping") as ping,
    ):
        code = main(["--cache-dir", str(tmp_path / "cache"), *extra])
    return code, ping


def _hold(tmp_path: Path, *contracts: tuple[float, str]) -> None:
    """Write an invented book holding puts at (strike, expiry)."""
    exports = tmp_path / "exports"
    exports.mkdir(exist_ok=True)
    (exports / "program_state.json").write_text(
        json.dumps(
            {
                "positions": [
                    {
                        "option_type": "PUT",
                        "strike_price": strike,
                        "maturity_date": f"{expiry}T00:00:00",
                    }
                    for strike, expiry in contracts
                ],
            },
        ),
    )


class TestRefreshAll:
    """refresh_all() — independent per-series fetch, partial-failure-safe."""

    def test_all_succeed_writes_cache_the_app_reads_as_cached(
        self,
        tmp_path: Path,
    ) -> None:
        """A clean successful run leaves every series CACHED for a reader."""
        # force_fetch=True, matching what main() always constructs — the
        # vix/vix_history pair shares a cache key, so without it the
        # second would see the first's just-written entry as a same-run
        # CACHED hit rather than fetching live. (skew_index/skew_percentile
        # used to share one too, before #185 item 1 split them.)
        writer = CboeFredProvider(
            cache_dir=tmp_path,
            force_fetch=True,
            session=_dispatching_session(),
        )

        live, total = refresh_all(
            writer,
            "SPX",
            skew_lookback_days=1260,
        )

        assert (len(live), total) == (6, 6)
        # A second, independent read-only-style provider sharing the same
        # cache dir must see everything as CACHED, not LIVE (this process
        # didn't fetch) and not STALE (the write just happened).
        reader = CboeFredProvider(
            cache_dir=tmp_path,
            session=MagicMock(spec=requests.Session),
        )
        assert reader.get_spot("SPX").source is Source.CACHED
        assert reader.get_vix().source is Source.CACHED
        assert reader.get_skew_index().source is Source.CACHED

    def test_skew_history_shorter_than_ips_window_is_a_logged_failure(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A SKEW series shorter than the IPS window fails in this job (#317).

        The write-side counterpart of the provider's truncation guard: the
        operator reading the refresh log learns the percentile cannot be
        ranked over the policy window, instead of only seeing an
        UNAVAILABLE environment on the read-only app.
        """
        writer = CboeFredProvider(
            cache_dir=tmp_path,
            force_fetch=True,
            session=_dispatching_session(),
        )

        with caplog.at_level(logging.WARNING):
            live, total = refresh_all(
                writer,
                "SPX",
                skew_lookback_days=_SKEW_SESSIONS + 1,
            )

        assert total == 6
        assert "skew_percentile" not in live
        assert "skew_percentile: FAILED" in caplog.text

    def test_total_failure_returns_zero_succeeded(self, tmp_path: Path) -> None:
        """Every series failing is reported, not raised."""
        session = MagicMock(spec=requests.Session)
        session.get.side_effect = requests.ConnectionError("offline")
        provider = CboeFredProvider(cache_dir=tmp_path, session=session)

        live, total = refresh_all(
            provider,
            "SPX",
            skew_lookback_days=1260,
        )

        assert (len(live), total) == (0, 6)
        assert list(tmp_path.iterdir()) == []

    def test_partial_failure_keeps_successes_and_reports_failures(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """VIXCLS down, CBOE up: vix + vix_history fail, four others don't."""
        # force_fetch=True, matching main(): vix/vix_history share a cache
        # key, so without it the second would read the first's same-run
        # entry as CACHED rather than fetching live.
        provider = CboeFredProvider(
            cache_dir=tmp_path,
            force_fetch=True,
            session=_dispatching_session(
                fail_url_substrings=frozenset({"VIXCLS"})
            ),
        )

        with caplog.at_level(logging.WARNING):
            live, total = refresh_all(
                provider,
                "SPX",
                skew_lookback_days=1260,
            )

        assert (len(live), total) == (4, 6)
        assert "vix: FAILED" in caplog.text
        assert "vix_history: FAILED" in caplog.text
        # The successful series are still on disk.
        assert (tmp_path / "spot_SPX.json").exists()
        assert (tmp_path / "spot_SKEW.json").exists()
        assert (tmp_path / "skew_percentile_history.json").exists()

    def test_warm_cache_within_ttl_still_fetches_live(
        self,
        tmp_path: Path,
    ) -> None:
        """force_fetch=True: a within-TTL cache must not stop the refresh.

        Pins the silent-no-op bug directly: a plain re-run against a cache
        that's still fresh (default 15-minute TTL, well within window)
        must still hit the network and advance ``fetched_at`` — not
        quietly return CACHED for everything.
        """
        warm_provider = CboeFredProvider(
            cache_dir=tmp_path,
            force_fetch=True,
            session=_dispatching_session(),
        )
        refresh_all(
            warm_provider,
            "SPX",
            skew_lookback_days=1260,
        )
        before = json.loads(
            (tmp_path / "spot_SPX.json").read_text(),
        )["fetched_at"]

        forced_session = _dispatching_session()
        forced_provider = CboeFredProvider(
            cache_dir=tmp_path,
            force_fetch=True,
            session=forced_session,
        )

        live, total = refresh_all(
            forced_provider,
            "SPX",
            skew_lookback_days=1260,
        )

        assert (len(live), total) == (6, 6)
        # Not a fixed count: vix_term_structure fans out over five legs, so
        # a full run issues more than six HTTP requests. What matters here
        # is only that the warm cache didn't suppress the attempt.
        assert forced_session.get.call_count > 0
        after = json.loads(
            (tmp_path / "spot_SPX.json").read_text(),
        )["fetched_at"]
        assert after > before

    def test_cached_result_does_not_count_as_refreshed(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A plain (force_fetch=False) within-TTL cache hit isn't a refresh.

        Proves the counting contract independent of ``force_fetch``: even
        a genuinely ``CACHED`` result — no live fetch attempted at all —
        must not be reported as a refresh.
        """
        warm_provider = CboeFredProvider(
            cache_dir=tmp_path,
            session=_dispatching_session(),
        )
        refresh_all(
            warm_provider,
            "SPX",
            skew_lookback_days=1260,
        )

        cached_session = _dispatching_session()
        cached_provider = CboeFredProvider(
            cache_dir=tmp_path,
            session=cached_session,
        )

        with caplog.at_level(logging.WARNING):
            live, total = refresh_all(
                cached_provider,
                "SPX",
                skew_lookback_days=1260,
            )

        assert (len(live), total) == (0, 6)
        assert cached_session.get.call_count == 0
        assert "NOT refreshed" in caplog.text
        assert "CACHED" in caplog.text

    def test_failed_series_does_not_poison_a_prior_cache_entry(
        self,
        tmp_path: Path,
    ) -> None:
        """A live-fetch failure with a prior entry serves STALE, not blank.

        ``ttl=0`` forces every call past the fresh-cache check into an
        actual (fake) network attempt, rather than a cache hit that would
        never exercise the failure path at all. ``_DiskCache.set()`` is
        only called on success, so the losing attempt must leave the prior
        entry byte-for-byte untouched instead of blanking or poisoning it.
        """
        warm = CboeFredProvider(
            cache_dir=tmp_path,
            ttl=timedelta(seconds=0),
            session=_dispatching_session(),
        )
        refresh_all(
            warm,
            "SPX",
            skew_lookback_days=1260,
        )
        before = (tmp_path / "vix_fred.json").read_text()

        cold = CboeFredProvider(
            cache_dir=tmp_path,
            ttl=timedelta(seconds=0),
            session=_dispatching_session(
                fail_url_substrings=frozenset({"VIXCLS"})
            ),
        )
        refresh_all(
            cold,
            "SPX",
            skew_lookback_days=1260,
        )

        after = (tmp_path / "vix_fred.json").read_text()
        assert after == before
        assert json.loads(after)["value"]  # sanity: not an empty payload
        # The series itself still answers — degraded to STALE, not blank.
        reader = CboeFredProvider(
            cache_dir=tmp_path,
            ttl=timedelta(seconds=0),
            session=_dispatching_session(
                fail_url_substrings=frozenset({"VIXCLS"})
            ),
        )
        stale = reader.get_vix()
        assert stale.source is Source.STALE
        assert stale.value == pytest.approx(21.0, rel=1e-6)


class TestVerifyReadBack:
    """verify_read_back() — a separate read-only reader re-checks the write."""

    def test_empty_live_returns_empty_without_constructing_a_reader(
        self,
        tmp_path: Path,
    ) -> None:
        """No point building a reader when nothing was written live."""
        with patch.object(refresh_module, "CboeFredProvider") as mock_ctor:
            verified = verify_read_back(
                tmp_path,
                "SPX",
                {},
                skew_lookback_days=1260,
            )

        assert verified == ReadBack(())
        mock_ctor.assert_not_called()

    def test_full_success_verifies_all_six(self, tmp_path: Path) -> None:
        writer = CboeFredProvider(
            cache_dir=tmp_path,
            force_fetch=True,
            session=_dispatching_session(),
        )
        live, _total = refresh_all(
            writer,
            "SPX",
            skew_lookback_days=1260,
        )

        verified = verify_read_back(
            tmp_path,
            "SPX",
            live,
            skew_lookback_days=1260,
        )

        assert set(verified.verified) == set(live)
        assert len(verified.verified) == 6

    def test_a_claim_the_disk_cannot_back_up_is_not_verified(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A `live` claim older than what's actually on disk is STALE.

        Simulates the write-readability failure #377 exists to catch: the
        writer's own tally says LIVE, but what's actually readable back
        through the app's own path is older (or, as here, simply doesn't
        back up a *newer* claim than what was truly written) — the
        ``>=`` check must fail it rather than trust the writer.
        """
        writer = CboeFredProvider(
            cache_dir=tmp_path,
            force_fetch=True,
            session=_dispatching_session(),
        )
        live, _total = refresh_all(
            writer,
            "SPX",
            skew_lookback_days=1260,
        )
        overclaimed = {
            name: fetched_at + timedelta(hours=1)
            for name, fetched_at in live.items()
        }

        with caplog.at_level(logging.WARNING):
            verified = verify_read_back(
                tmp_path,
                "SPX",
                overclaimed,
                skew_lookback_days=1260,
            )

        assert verified.verified == ()
        assert "read-back STALE" in caplog.text

    def test_vix_vix_history_shared_key_both_verify_without_false_stale(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The vix/vix_history shared cache-key case (#377's `>=` design).

        vix and vix_history share one on-disk cache key
        (``vix_fred.json``); vix_history's write legitimately overwrites
        vix's ``fetched_at`` with a strictly later one, in the same run.
        A deterministic, strictly-increasing fake clock makes that
        ordering provable rather than relying on wall-clock timing
        between two fast, mocked fetches — then asserts "vix" still
        verifies despite its recorded ``fetched_at`` now being provably
        earlier than what's on disk. An exact-equality check would
        falsely flag this as a write-readability failure on every single
        healthy run; ``>=`` must not.
        """
        clock = _IncrementingClock(
            start=datetime(2026, 8, 27, tzinfo=UTC),
            step=timedelta(seconds=1),
        )
        monkeypatch.setattr(_cfp_module, "datetime", clock)

        writer = CboeFredProvider(
            cache_dir=tmp_path,
            force_fetch=True,
            session=_dispatching_session(),
        )
        live, _total = refresh_all(
            writer,
            "SPX",
            skew_lookback_days=1260,
        )

        on_disk = json.loads((tmp_path / "vix_fred.json").read_text())
        on_disk_fetched_at = datetime.fromisoformat(on_disk["fetched_at"])
        # Provably overwritten: vix_history fetches after vix and shares
        # its cache key, so the disk now reflects vix_history's later
        # write, not vix's own.
        assert live["vix"] < on_disk_fetched_at

        verified = verify_read_back(
            tmp_path,
            "SPX",
            live,
            skew_lookback_days=1260,
        )

        assert "vix" in verified.verified
        assert "vix_history" in verified.verified


class TestMain:
    """main() — CLI wiring: exit codes and provider construction."""

    def test_exit_code_zero_on_full_success(self, tmp_path: Path) -> None:
        """All-series success is exit 0."""
        code, _ = _run_main(tmp_path)

        assert code == 0

    def test_exit_code_three_when_fetch_succeeds_but_read_back_fails(
        self,
        tmp_path: Path,
    ) -> None:
        """Fetched live, but nothing reads back: exit 3, not 0/1/2 (#377)."""
        with patch.object(
            refresh_module,
            "verify_read_back",
            return_value=ReadBack(()),
        ):
            code, _ = _run_main(tmp_path)

        assert code == 3

    def test_exit_code_two_on_total_failure(self, tmp_path: Path) -> None:
        """Every series failing is exit 2."""
        code, _ = _run_main(tmp_path, fail=frozenset({"http"}))

        assert code == 2

    def test_exit_code_one_on_partial_failure(self, tmp_path: Path) -> None:
        """A reading outside the pricing feed missing is exit 1."""
        code, _ = _run_main(tmp_path, fail=frozenset({"VIXCLS"}))

        assert code == 1

    def test_constructs_provider_not_read_only(self, tmp_path: Path) -> None:
        """The refresh job's provider must be the one allowed to fetch."""
        with patch.object(refresh_module, "CboeFredProvider") as mock_provider:
            main(
                [
                    "--cache-dir",
                    str(tmp_path),
                    "--ips-path",
                    str(tmp_path / "does-not-exist-ips.yaml"),
                ],
            )

        mock_provider.assert_called_once()
        _, kwargs = mock_provider.call_args
        assert kwargs["read_only"] is False
        assert kwargs["force_fetch"] is True
        assert kwargs["cache_dir"] == tmp_path

    def test_total_failure_with_warm_cache_leaves_it_intact_and_exits_two(
        self,
        tmp_path: Path,
    ) -> None:
        """A warm cache + total live-fetch failure: STALE everywhere, exit 2.

        ``force_fetch=True`` (wired by ``main()``) means a live-fetch
        failure against an existing cache degrades to STALE rather than
        raising — still not a refresh, still exit 2 — and the cache
        itself must be untouched, since ``_cache.set()`` only ever runs on
        a successful fetch. Complements
        ``test_exit_code_two_on_total_failure``, which exercises the
        raise-based path against a cold, empty cache.
        """
        warm_provider = CboeFredProvider(
            cache_dir=tmp_path,
            session=_dispatching_session(),
        )
        refresh_all(
            warm_provider,
            "SPX",
            skew_lookback_days=1260,
        )
        before = {
            path.name: path.read_text() for path in tmp_path.glob("*.json")
        }

        failing_session = MagicMock(spec=requests.Session)
        failing_session.get.side_effect = requests.ConnectionError("offline")
        provider = CboeFredProvider(
            cache_dir=tmp_path,
            session=failing_session,
            force_fetch=True,
        )
        with patch.object(
            refresh_module,
            "CboeFredProvider",
            return_value=provider,
        ):
            exit_code = main(["--cache-dir", str(tmp_path)])

        assert exit_code == 2
        after = {
            path.name: path.read_text() for path in tmp_path.glob("*.json")
        }
        # #378: main() always writes the refresh manifest, win or lose —
        # a new file, not a mutation of the data cache this test is
        # actually pinning the untouched-ness of.
        after.pop(CACHE_MANIFEST_FILENAME, None)
        assert after == before

    def test_missing_ips_path_falls_back_to_default_ttl(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A missing --ips-path warns and still runs, never raises."""
        provider = CboeFredProvider(
            cache_dir=tmp_path,
            force_fetch=True,
            session=_dispatching_session(),
        )
        with (
            patch.object(
                refresh_module,
                "CboeFredProvider",
                return_value=provider,
            ),
            caplog.at_level(logging.WARNING),
        ):
            exit_code = main(
                [
                    "--cache-dir",
                    str(tmp_path),
                    "--ips-path",
                    str(tmp_path / "does-not-exist-ips.yaml"),
                ],
            )

        assert exit_code == 4
        assert "did not load" in caplog.text
        assert "NO pricing feed" in caplog.text


class TestMainHeartbeat:
    """REFRESH_HEARTBEAT_URL pings on exit 0/1, never on a failed run."""

    @pytest.fixture(autouse=True)
    def _url(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("REFRESH_HEARTBEAT_URL", "https://hc-ping.com/x")

    def test_pings_on_full_success(self, tmp_path: Path) -> None:
        code, ping = _run_main(tmp_path)

        assert code == 0
        ping.assert_called_once_with("https://hc-ping.com/x", label="refresh")

    def test_pings_on_partial_success(self, tmp_path: Path) -> None:
        code, ping = _run_main(tmp_path, fail=frozenset({"VIXCLS"}))

        assert code == 1
        ping.assert_called_once_with("https://hc-ping.com/x", label="refresh")

    def test_does_not_ping_on_total_failure(self, tmp_path: Path) -> None:
        code, ping = _run_main(tmp_path, fail=frozenset({"http"}))

        assert code == 2
        ping.assert_not_called()

    def test_does_not_ping_on_write_unreadable_failure(
        self,
        tmp_path: Path,
    ) -> None:
        """Exit 3 (fetched live, nothing read back) must not ping either."""
        with patch.object(
            refresh_module,
            "verify_read_back",
            return_value=ReadBack(()),
        ):
            code, ping = _run_main(tmp_path)

        assert code == 3
        ping.assert_not_called()


class TestNoPricingFeedFailsTheRun:
    """#541: a run that got no pricing feed is not a successful refresh."""

    @pytest.mark.parametrize(
        "policy",
        [None, "program: [unclosed", "program: {}\n"],
        ids=["absent", "not YAML", "refused"],
    )
    def test_a_policy_that_does_not_load(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
        policy: str | None,
    ) -> None:
        path = tmp_path / "broken-ips.yaml"
        if policy is not None:
            path.write_text(policy)

        with caplog.at_level(logging.ERROR):
            code, ping = _run_main(tmp_path, "--ips-path", str(path))

        assert code == 4
        ping.assert_not_called()
        assert "broken-ips.yaml did not load" in caplog.text
        manifest = json.loads(
            (tmp_path / "cache" / CACHE_MANIFEST_FILENAME).read_text(),
        )
        assert "vix" in manifest["series"]

    def test_a_blank_number_in_the_policy(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """The loader raises TypeError here, not its own error."""
        text, count = re.subn(
            r"(?m)^(\s+annual_carry_pct:)[^\n]*$",
            r"\1",
            _EXAMPLE_IPS.read_text(),
        )
        assert count == 1
        path = tmp_path / "blank-ips.yaml"
        path.write_text(text)

        with caplog.at_level(logging.ERROR):
            code, ping = _run_main(tmp_path, "--ips-path", str(path))

        assert code == 4
        ping.assert_not_called()
        assert "blank-ips.yaml did not load" in caplog.text
        assert "TypeError" in caplog.text

    @pytest.mark.parametrize(
        "needle",
        [_CHAIN_HOST, "id=DGS1"],
        ids=["no chain", "no rate"],
    )
    def test_a_feed_series_that_did_not_arrive(
        self,
        tmp_path: Path,
        needle: str,
    ) -> None:
        code, ping = _run_main(tmp_path, fail=frozenset({needle}))

        assert code == 4
        ping.assert_not_called()
        assert (tmp_path / "cache" / CACHE_MANIFEST_FILENAME).exists()

    def test_nothing_at_all_is_still_the_total_failure(
        self,
        tmp_path: Path,
    ) -> None:
        code, _ = _run_main(
            tmp_path,
            "--ips-path",
            str(tmp_path / "missing.yaml"),
            fail=frozenset({"http"}),
        )

        assert code == 2


#: Contracts the synthetic chain does, and does not, list.
_LISTED = (4_000.0, "2027-12-17")
_UNLISTED = (1_234.0, "2027-12-17")
_LAPSED = (1_234.0, "2020-01-17")


class TestAChainThatListsNoHeldContract:
    """#542: a chain that cannot price the book is not a refresh."""

    def test_none_listed_fails_and_counts_them(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        _hold(tmp_path, _UNLISTED, (1_235.0, "2027-12-17"))

        with caplog.at_level(logging.WARNING):
            code, ping = _run_main(tmp_path)

        assert code == 5
        ping.assert_not_called()
        assert "2 of 2 held contracts are not listed" in caplog.text
        assert "lists none of the held contracts" in caplog.text
        # Everything else was still done.
        assert (tmp_path / "exports" / "chain-history").exists()
        assert (tmp_path / "cache" / CACHE_MANIFEST_FILENAME).exists()

    def test_all_listed_is_unchanged(self, tmp_path: Path) -> None:
        _hold(tmp_path, _LISTED)

        code, ping = _run_main(tmp_path)

        assert code == 0
        ping.assert_called_once()

    def test_some_listed_is_a_warning_with_the_count(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        _hold(tmp_path, _LISTED, _UNLISTED)

        with caplog.at_level(logging.WARNING):
            code, ping = _run_main(tmp_path)

        assert code == 0
        ping.assert_called_once()
        assert "1 of 2 held contracts are not listed" in caplog.text

    def test_an_expired_lot_is_not_looked_for(self, tmp_path: Path) -> None:
        _hold(tmp_path, _LAPSED)

        code, _ = _run_main(tmp_path)

        assert code == 0

    def test_an_expired_lot_does_not_hide_that_none_is_listed(
        self,
        tmp_path: Path,
    ) -> None:
        _hold(tmp_path, _LAPSED, _UNLISTED)

        code, _ = _run_main(tmp_path)

        assert code == 5

    @pytest.mark.parametrize(
        "book",
        [None, "not json", "{}", '{"positions": []}'],
        ids=["absent", "not JSON", "no positions key", "empty"],
    )
    def test_a_book_that_cannot_be_checked_is_not_fatal(
        self,
        tmp_path: Path,
        book: str | None,
    ) -> None:
        if book is not None:
            (tmp_path / "exports").mkdir()
            (tmp_path / "exports" / "program_state.json").write_text(book)

        code, ping = _run_main(tmp_path)

        assert code == 0
        ping.assert_called_once()


class TestMainUnexpectedFailure:
    """R-a.3: an unanticipated raise in the fetch/verify sequence.

    A blast-radius audit found the provider construction /
    ``refresh_all`` / ``verify_read_back`` sequence unguarded at
    ``main()`` level — left that way, an unforeseen raise there exits
    with Python's bare default (1), indistinguishable from
    ``_EXIT_PARTIAL`` (a state that WOULD have pinged the heartbeat).
    These pin the guard: falls back to exit 2 (the same silent-heartbeat
    contract as a total fetch failure), not merely "no traceback
    escapes."
    """

    def test_unexpected_raise_exits_two_and_does_not_ping(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setenv("REFRESH_HEARTBEAT_URL", "https://hc-ping.com/x")
        with (
            patch.object(
                refresh_module,
                "CboeFredProvider",
                side_effect=RuntimeError("synthetic construction failure"),
            ),
            patch.object(refresh_module, "ping") as mock_ping,
            caplog.at_level(logging.ERROR),
        ):
            exit_code = main(["--cache-dir", str(tmp_path)])

        assert exit_code == 2
        mock_ping.assert_not_called()
        assert "run FAILED unexpectedly" in caplog.text

    def test_unexpected_raise_in_verify_read_back_exits_two(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Same guard, different call site inside the wrapped sequence."""
        monkeypatch.setenv("REFRESH_HEARTBEAT_URL", "https://hc-ping.com/x")
        provider = CboeFredProvider(
            cache_dir=tmp_path,
            force_fetch=True,
            session=_dispatching_session(),
        )
        with (
            patch.object(
                refresh_module,
                "CboeFredProvider",
                return_value=provider,
            ),
            patch.object(
                refresh_module,
                "verify_read_back",
                side_effect=RuntimeError("synthetic read-back crash"),
            ),
            patch.object(refresh_module, "ping") as mock_ping,
        ):
            exit_code = main(["--cache-dir", str(tmp_path)])

        assert exit_code == 2
        mock_ping.assert_not_called()


class TestPricingFeedSeries:
    """The chain and the rate join the run when a rate series is given."""

    def test_no_rate_series_means_the_six_readings_only(
        self,
        tmp_path: Path,
    ) -> None:
        writer = _chain_writer(
            tmp_path,
            _dispatching_session(),
        )

        live, total = refresh_all(
            writer,
            "SPX",
            skew_lookback_days=1260,
        )

        assert total == 6
        assert {"chain", "rate"}.isdisjoint(live)
        assert not (tmp_path / "mdchain_SPX.json").exists()

    def test_a_rate_series_adds_the_chain_and_the_rate(
        self,
        tmp_path: Path,
    ) -> None:
        writer = _chain_writer(
            tmp_path,
            _dispatching_session(),
        )

        live, total = refresh_all(
            writer,
            "SPX",
            rate_series="DGS1",
            skew_lookback_days=1260,
        )

        assert (len(live), total) == (8, 8)
        assert {"chain", "rate"} <= set(live)
        assert (tmp_path / "mdchain_SPX.json").exists()
        assert (tmp_path / "rate_DGS1.json").exists()

    def test_a_chain_failure_leaves_every_other_series_alone(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        writer = _chain_writer(
            tmp_path,
            _dispatching_session(
                fail_url_substrings=frozenset({_CHAIN_HOST}),
            ),
        )

        with caplog.at_level(logging.WARNING):
            live, total = refresh_all(
                writer,
                "SPX",
                rate_series="DGS1",
                skew_lookback_days=1260,
            )

        assert total == 8
        assert "chain" not in live
        assert len(live) == 7
        assert "chain: FAILED" in caplog.text

    def test_a_rate_failure_leaves_the_chain_alone(
        self, tmp_path: Path
    ) -> None:
        writer = _chain_writer(
            tmp_path,
            _dispatching_session(
                fail_url_substrings=frozenset({"id=DGS1"}),
            ),
        )

        live, total = refresh_all(
            writer,
            "SPX",
            rate_series="DGS1",
            skew_lookback_days=1260,
        )

        assert total == 8
        assert "chain" in live
        assert "rate" not in live

    def test_an_unparseable_chain_is_a_failed_series_not_a_crash(
        self,
        tmp_path: Path,
    ) -> None:
        session = _dispatching_session()
        real_get = session.get.side_effect

        def broken_chain(url: str, **kwargs: Any) -> MagicMock:
            if _CHAIN_HOST in url:
                response = MagicMock()
                response.status_code = 200
                response.json.return_value = {"s": "ok"}
                return response
            return real_get(url, **kwargs)

        session.get.side_effect = broken_chain
        writer = _chain_writer(
            tmp_path,
            session,
        )

        live, total = refresh_all(
            writer,
            "SPX",
            rate_series="DGS1",
            skew_lookback_days=1260,
        )

        assert total == 8
        assert "chain" not in live
        assert not (tmp_path / "mdchain_SPX.json").exists()

    def test_read_back_verifies_the_chain_and_the_rate(
        self,
        tmp_path: Path,
    ) -> None:
        writer = _chain_writer(
            tmp_path,
            _dispatching_session(),
        )
        live, _ = refresh_all(
            writer,
            "SPX",
            rate_series="DGS1",
            skew_lookback_days=1260,
        )

        verified = verify_read_back(
            tmp_path,
            "SPX",
            live,
            rate_series="DGS1",
            skew_lookback_days=1260,
        )

        assert {"chain", "rate"} <= set(verified.verified)
        assert len(verified.verified) == len(live)


class TestUnexpectedFaultInOneSeries:
    """One series raising something other than MarketDataError is contained.

    Left alone it escaped refresh_all to main()'s guard, which returns 2
    before the manifest, the read-back and the heartbeat, so a 7-of-8 run
    read as a total outage.
    """

    def test_refresh_all_keeps_the_other_series(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        writer = CboeFredProvider(
            cache_dir=tmp_path,
            force_fetch=True,
            session=_dispatching_session(),
        )

        def boom(_series: str) -> None:
            raise OverflowError("cannot convert float infinity to integer")

        with (
            patch.object(writer, "get_option_chain", side_effect=boom),
            caplog.at_level(logging.WARNING),
        ):
            live, total = refresh_all(
                writer,
                "SPX",
                rate_series="DGS1",
                skew_lookback_days=1260,
            )

        assert total == 8
        assert "chain" not in live
        assert {"rate", "spot", "vix"} <= set(live)
        assert "chain: FAILED unexpectedly" in caplog.text

    def test_main_still_writes_the_manifest_and_pings(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("MARKETDATA_TOKEN", "test-token")
        session = _dispatching_session()
        real = _factory(session)

        def build(**kwargs: Any) -> CboeFredProvider:
            provider = real(**kwargs)
            provider.get_spot = MagicMock(  # type: ignore[method-assign]
                side_effect=IndexError("list index out of range"),
            )
            return provider

        with (
            patch.object(refresh_module, "CboeFredProvider", side_effect=build),
            patch.object(refresh_module, "ping") as ping,
        ):
            exit_code = main(
                [
                    "--cache-dir",
                    str(tmp_path / "cache"),
                    "--ips-path",
                    str(_ips_with_chain(tmp_path)),
                    "--exports-dir",
                    str(tmp_path / "exports"),
                ],
            )

        assert exit_code == 1
        ping.assert_called_once()
        manifest = json.loads(
            (tmp_path / "cache" / CACHE_MANIFEST_FILENAME).read_text(),
        )
        assert "spot" not in manifest["series"]
        assert "chain" in manifest["series"]


class TestMainPricingFeed:
    """main() with and without a policy file."""

    def _run(
        self,
        tmp_path: Path,
        ips: Path,
        *extra: str,
    ) -> int:
        session = _dispatching_session()
        with patch.object(
            refresh_module,
            "CboeFredProvider",
            side_effect=_factory(session),
        ):
            return main(
                [
                    "--cache-dir",
                    str(tmp_path / "cache"),
                    "--ips-path",
                    str(ips),
                    "--exports-dir",
                    str(tmp_path / "exports"),
                    *extra,
                ],
            )

    def test_with_the_section_all_eight_series_refresh_and_record_history(
        self,
        tmp_path: Path,
    ) -> None:
        (tmp_path / "exports").mkdir()
        (tmp_path / "exports" / "program_state.json").write_text(
            json.dumps(
                {
                    "positions": [
                        {
                            "option_type": "PUT",
                            "strike_price": 4000.0,
                            "maturity_date": "2027-12-17T00:00:00",
                        },
                    ],
                },
            ),
        )

        exit_code = self._run(tmp_path, _ips_with_chain(tmp_path))

        assert exit_code == 0
        (history,) = (tmp_path / "exports" / "chain-history").glob(
            "SPX-*.jsonl"
        )
        kinds = {
            json.loads(line)["kind"]
            for line in history.read_text().splitlines()
        }
        assert kinds == {"held", "market", "rate"}
        manifest = json.loads(
            (tmp_path / "cache" / CACHE_MANIFEST_FILENAME).read_text(),
        )
        assert {"chain", "rate"} <= set(manifest["series"])

    def test_a_second_run_asks_for_no_chain_and_ends_the_same(
        self,
        tmp_path: Path,
    ) -> None:
        """#524: exit code, heartbeat and manifest as after a fetch."""
        session = _dispatching_session()
        argv = [
            "--cache-dir",
            str(tmp_path / "cache"),
            "--ips-path",
            str(_ips_with_chain(tmp_path)),
            "--exports-dir",
            str(tmp_path / "exports"),
        ]

        def chain_requests() -> int:
            return sum(
                _CHAIN_HOST in str(call.args[0])
                for call in session.get.call_args_list
            )

        with (
            patch.object(
                refresh_module,
                "CboeFredProvider",
                side_effect=_factory(session),
            ),
            patch.object(refresh_module, "ping") as ping,
        ):
            codes = [main(argv), main(argv)]
            after_two = chain_requests()
            codes.append(main([*argv, "--refetch-chain"]))

        assert codes == [0, 0, 0]
        assert ping.call_count == 3
        assert after_two == 1
        assert chain_requests() == 2
        manifest = json.loads(
            (tmp_path / "cache" / CACHE_MANIFEST_FILENAME).read_text(),
        )
        assert "chain" in manifest["series"]

    def test_a_second_run_does_not_duplicate_the_days_rows(
        self,
        tmp_path: Path,
    ) -> None:
        self._run(tmp_path, _ips_with_chain(tmp_path))
        (history,) = (tmp_path / "exports" / "chain-history").glob(
            "SPX-*.jsonl"
        )
        first = history.read_text()

        assert self._run(tmp_path, _ips_with_chain(tmp_path)) == 0
        assert history.read_text() == first

    def test_without_a_policy_nothing_new_is_fetched_or_written(
        self,
        tmp_path: Path,
    ) -> None:
        exit_code = self._run(tmp_path, tmp_path / "no-ips.yaml")

        assert exit_code == 4
        assert not (tmp_path / "cache" / "mdchain_SPX.json").exists()
        assert not (tmp_path / "cache" / "rate_DGS1.json").exists()
        assert not (tmp_path / "exports" / "chain-history").exists()

    def test_an_unreadable_book_costs_only_the_held_rows(
        self,
        tmp_path: Path,
    ) -> None:
        """No program_state.json: the market points are still recorded."""
        exit_code = self._run(tmp_path, _ips_with_chain(tmp_path))

        (history,) = (tmp_path / "exports" / "chain-history").glob(
            "SPX-*.jsonl"
        )
        kinds = {
            json.loads(line)["kind"]
            for line in history.read_text().splitlines()
        }
        assert exit_code == 0
        assert kinds == {"market", "rate"}

    def test_a_history_failure_never_changes_the_exit_code(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """An exports path that cannot be a directory: logged, exit 0."""
        blocker = tmp_path / "exports"
        blocker.write_text("a file, not a directory")

        with caplog.at_level(logging.WARNING):
            exit_code = self._run(tmp_path, _ips_with_chain(tmp_path))

        assert exit_code == 0
        assert "chain history" in caplog.text

    def test_a_chain_failure_fails_the_run_and_records_nothing(
        self,
        tmp_path: Path,
    ) -> None:
        session = _dispatching_session(
            fail_url_substrings=frozenset({_CHAIN_HOST}),
        )
        with (
            patch.object(
                refresh_module,
                "CboeFredProvider",
                side_effect=_factory(session),
            ),
            patch.object(refresh_module, "ping") as ping,
        ):
            exit_code = main(
                [
                    "--cache-dir",
                    str(tmp_path / "cache"),
                    "--ips-path",
                    str(_ips_with_chain(tmp_path)),
                    "--exports-dir",
                    str(tmp_path / "exports"),
                ],
            )

        assert exit_code == 4
        ping.assert_not_called()
        assert not (tmp_path / "exports" / "chain-history").exists()


class TestSymbolFromPolicy:
    """#509: the job warms the key the app reads."""

    def test_the_symbol_defaults_to_the_policys_instrument(
        self,
        tmp_path: Path,
    ) -> None:
        ips = tmp_path / "ips.yaml"
        ips.write_text(
            _EXAMPLE_IPS.read_text().replace(
                "instrument: SPX ",
                "instrument: XSP ",
                1,
            ),
        )
        with patch.object(
            refresh_module,
            "refresh_all",
            return_value=({}, 6),
        ) as refresh:
            main(
                [
                    "--cache-dir",
                    str(tmp_path),
                    "--ips-path",
                    str(ips),
                ],
            )

        assert refresh.call_args.args[1] == "XSP"

    def test_an_explicit_symbol_wins(self, tmp_path: Path) -> None:
        with patch.object(
            refresh_module,
            "refresh_all",
            return_value=({}, 6),
        ) as refresh:
            main(
                [
                    "--cache-dir",
                    str(tmp_path),
                    "--ips-path",
                    str(_EXAMPLE_IPS),
                    "--symbol",
                    "NDX",
                ],
            )

        assert refresh.call_args.args[1] == "NDX"

    def test_without_a_policy_file_the_default_is_spx(
        self,
        tmp_path: Path,
    ) -> None:
        with patch.object(
            refresh_module,
            "refresh_all",
            return_value=({}, 6),
        ) as refresh:
            main(
                [
                    "--cache-dir",
                    str(tmp_path),
                    "--ips-path",
                    str(tmp_path / "missing.yaml"),
                ],
            )

        assert refresh.call_args.args[1] == "SPX"
