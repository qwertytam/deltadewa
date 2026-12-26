"""Tests for deltadewa.analysis.market_environment."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import UTC, datetime
from typing import TypeVar

import pytest

from deltadewa.analysis.market_environment import (
    DataQuality,
    HedgeCostVerdict,
    TermShape,
    VixBand,
    assess_market_environment,
    classify_vix_regime,
    describe_lookback,
    forward_vol,
    term_structure_shape,
)
from deltadewa.marketdata import Observation, Source, StaticProvider
from deltadewa.marketdata._errors import MarketDataError
from tests.ips_sections import MARKET_ENVIRONMENT

_AS_OF = datetime(2026, 7, 24, tzinfo=UTC)
_FETCHED = datetime(2026, 7, 30, 14, 5, tzinfo=UTC)

_CALM_TERM = {
    "VIX9D": 14.0,
    "VIX": 15.0,
    "VIX3M": 17.0,
    "VIX6M": 18.0,
    "VIX1Y": 19.0,
}
_INVERTED_TERM = {
    "VIX9D": 85.0,
    "VIX": 80.0,
    "VIX3M": 55.0,
    "VIX6M": 45.0,
    "VIX1Y": 40.0,
}
_NEAR_FLAT_TERM = {
    "VIX9D": 15.0,
    "VIX": 15.0,
    "VIX3M": 15.2,
    "VIX6M": 15.1,
    "VIX1Y": 15.3,
}


_T = TypeVar("_T")


def _obs(
    value: _T,
    source: Source = Source.LIVE,
    as_of: datetime | None = None,
) -> Observation[_T]:
    """Wrap *value* as an observation, defaulting to a LIVE reading."""
    if source is Source.STATIC:
        return Observation.static(value)
    return Observation(
        value=value,
        source=source,
        as_of=as_of if as_of is not None else _AS_OF,
        fetched_at=_FETCHED,
    )


class _StubProvider:
    """Canned-value MarketDataProvider stand-in, no network."""

    def __init__(
        self,
        vix: float = 16.0,
        term: dict[str, float] | None = None,
        skew_index: float = 120.0,
        skew_percentile: float = 0.5,
        source: Source = Source.LIVE,
        vix_as_of: datetime | None = None,
    ) -> None:
        self.vix = vix
        self.term = term if term is not None else dict(_CALM_TERM)
        self.skew_index = skew_index
        self.skew_percentile = skew_percentile
        self.source = source
        self.vix_as_of = vix_as_of
        self.received_lookback_days: int | None = None

    def get_spot(self, symbol: str) -> Observation[float]:
        raise NotImplementedError(symbol)

    def get_vix(self) -> Observation[float]:
        return _obs(self.vix, self.source, self.vix_as_of)

    def get_vix_term_structure(self) -> Observation[dict[str, float]]:
        return _obs(dict(self.term), self.source)

    def get_skew_index(self) -> Observation[float]:
        return _obs(self.skew_index, self.source)

    def get_skew_percentile(
        self,
        lookback_days: int,
    ) -> Observation[float]:
        self.received_lookback_days = lookback_days
        return _obs(self.skew_percentile, self.source)


class _FailingProvider:
    """MarketDataProvider stand-in where every call raises."""

    def get_spot(self, symbol: str) -> Observation[float]:
        raise MarketDataError(symbol)

    def get_vix(self) -> Observation[float]:
        raise MarketDataError("vix unavailable")

    def get_vix_term_structure(self) -> Observation[dict[str, float]]:
        raise MarketDataError("term structure unavailable")

    def get_skew_index(self) -> Observation[float]:
        raise MarketDataError("skew unavailable")

    def get_skew_percentile(
        self,
        lookback_days: int,
    ) -> Observation[float]:
        _ = lookback_days
        raise MarketDataError("skew percentile unavailable")


class TestClassifyVixRegime:
    """Tests for classify_vix_regime: a band position and a band read."""

    def test_below_low_is_zero_and_below(self) -> None:
        """VIX under the low edge is position 0, read BELOW the band."""
        position, band = classify_vix_regime(12.0, low=0.15, high=0.35)
        assert position == pytest.approx(0.0)
        assert band is VixBand.BELOW

    def test_above_high_is_hundred_and_above(self) -> None:
        """VIX over the high edge is position 100, read ABOVE the band."""
        position, band = classify_vix_regime(40.0, low=0.15, high=0.35)
        assert position == pytest.approx(100.0)
        assert band is VixBand.ABOVE

    def test_midpoint_is_fifty_and_inside(self) -> None:
        """VIX at the band midpoint is position 50, read INSIDE."""
        position, band = classify_vix_regime(25.0, low=0.15, high=0.35)
        assert position == pytest.approx(50.0)
        assert band is VixBand.INSIDE

    def test_units_conversion_vix_18_against_the_band(self) -> None:
        """get_vix()=18.0 (18%) is compared as 0.18 against (0.15, 0.35).

        Inside the band, near its low end. The IPS's own edges are the only
        cuts: there is no quarter of the band that reads LOW (#429).
        """
        position, band = classify_vix_regime(18.0, low=0.15, high=0.35)
        assert position == pytest.approx(15.0)
        assert band is VixBand.INSIDE

    def test_a_level_on_an_edge_is_inside(self) -> None:
        """The band's own edges are inside it: only past one is outside."""
        assert classify_vix_regime(15.0, low=0.15, high=0.35)[1] is (
            VixBand.INSIDE
        )
        assert classify_vix_regime(35.0, low=0.15, high=0.35)[1] is (
            VixBand.INSIDE
        )

    def test_the_band_read_is_not_cut_by_a_label_percentile(self) -> None:
        """The old 25/75 cut (VIX 20 and 30) no longer reads LOW or HIGH."""
        for vix in (16.0, 19.9, 30.1, 34.0):
            assert classify_vix_regime(vix, low=0.15, high=0.35)[1] is (
                VixBand.INSIDE
            )


class TestTermStructureShape:
    """Tests for term_structure_shape."""

    def test_calm_upward_sloping_curve_is_contango(self) -> None:
        """Front below 3M below 6M, beyond tolerance, is CONTANGO."""
        assert term_structure_shape(_CALM_TERM, 0.5) == TermShape.CONTANGO

    def test_inverted_crisis_curve_is_backwardation(self) -> None:
        """Front far above 3M is BACKWARDATION, regardless of 6M."""
        assert (
            term_structure_shape(_INVERTED_TERM, 0.5) == TermShape.BACKWARDATION
        )

    def test_near_identical_levels_are_flat(self) -> None:
        """Differences within tolerance read as FLAT, not a real slope."""
        assert term_structure_shape(_NEAR_FLAT_TERM, 0.5) == TermShape.FLAT


class TestForwardVol:
    """Tests for forward_vol."""

    def test_matches_hand_computed_formula(self) -> None:
        """forward_vol(VIX=15, VIX3M=18) matches the formula directly."""
        term = {"VIX": 15.0, "VIX3M": 18.0}
        s1, s2 = 15.0 / 100, 18.0 / 100
        t1, t2 = 1 / 12, 3 / 12
        expected_var = (s2**2 * t2 - s1**2 * t1) / (t2 - t1)
        expected = math.sqrt(max(expected_var, 0.0)) * 100

        assert forward_vol(term) == pytest.approx(expected)

    def test_flat_term_structure_returns_same_level(self) -> None:
        """A flat curve's forward vol equals the flat level itself."""
        term = {"VIX": 15.0, "VIX3M": 15.0}
        assert forward_vol(term) == pytest.approx(15.0)

    def test_missing_tenor_returns_none(self) -> None:
        """Without both VIX and VIX3M, there's nothing to compute."""
        assert forward_vol({"VIX": 15.0}) is None


class TestAssessMarketEnvironment:
    """Tests for assess_market_environment."""

    def test_calm_market_is_cheap(self) -> None:
        """VIX under the band + low skew + contango term -> CHEAP."""
        provider = _StubProvider(
            vix=13.0,
            term=_CALM_TERM,
            skew_percentile=0.20,
        )

        env = assess_market_environment(provider, MARKET_ENVIRONMENT)

        assert env.hedge_cost_verdict == HedgeCostVerdict.CHEAP
        assert env.data_quality == DataQuality.LIVE
        assert env.regime_label is VixBand.BELOW
        assert env.term_shape == TermShape.CONTANGO

    def test_a_vix_inside_the_band_is_fair_even_when_skew_and_term_are_calm(
        self,
    ) -> None:
        """Only a VIX outside the band can make protection cheap (#429).

        This read CHEAP when the VIX sat in the lowest quarter of the band
        (a level the IPS does not name). It reads FAIR now.
        """
        provider = _StubProvider(
            vix=18.0,
            term=_CALM_TERM,
            skew_percentile=0.20,
        )

        env = assess_market_environment(provider, MARKET_ENVIRONMENT)

        assert env.regime_label is VixBand.INSIDE
        assert env.hedge_cost_verdict == HedgeCostVerdict.FAIR

    def test_stressed_market_is_expensive(self) -> None:
        """High VIX + high skew + backwardation -> EXPENSIVE."""
        provider = _StubProvider(
            vix=45.0,
            term=_INVERTED_TERM,
            skew_percentile=0.85,
        )

        env = assess_market_environment(provider, MARKET_ENVIRONMENT)

        assert env.hedge_cost_verdict == HedgeCostVerdict.EXPENSIVE
        assert env.data_quality == DataQuality.LIVE

    def test_mixed_signals_are_fair(self) -> None:
        """Low VIX but high skew (contango) doesn't meet either corner."""
        provider = _StubProvider(
            vix=18.0,
            term=_CALM_TERM,
            skew_percentile=0.85,
        )

        env = assess_market_environment(provider, MARKET_ENVIRONMENT)

        assert env.hedge_cost_verdict == HedgeCostVerdict.FAIR

    def test_provider_failure_yields_unavailable(self) -> None:
        """Any MarketDataError degrades to all-None + UNAVAILABLE."""
        env = assess_market_environment(_FailingProvider(), MARKET_ENVIRONMENT)

        assert env.data_quality == DataQuality.UNAVAILABLE
        assert env.vix is None
        assert env.regime_band_position_pct is None
        assert env.regime_label is None
        assert env.skew_index is None
        assert env.skew_percentile is None
        assert env.term_structure is None
        assert env.term_shape is None
        assert env.forward_vol_front_3m is None
        assert env.hedge_cost_verdict is None

    def test_ips_skew_band_changes_the_verdict(self) -> None:
        """Narrowing the IPS skew band flips a FAIR read to CHEAP.

        One place moves the consumer: the skew percentiles live only in the
        IPS ``market_environment`` policy, converted to a 0-1 fraction here.
        """
        provider = _StubProvider(
            vix=13.0,
            term=_CALM_TERM,
            skew_percentile=0.40,
        )

        default_env = assess_market_environment(provider, MARKET_ENVIRONMENT)
        narrowed_env = assess_market_environment(
            provider,
            replace(
                MARKET_ENVIRONMENT, skew_low_pctile=45.0, skew_high_pctile=70.0
            ),
        )

        assert default_env.hedge_cost_verdict == HedgeCostVerdict.FAIR
        assert narrowed_env.hedge_cost_verdict == HedgeCostVerdict.CHEAP

    def test_ips_regime_band_changes_the_verdict(self) -> None:
        """Narrowing the IPS vol-regime band flips a CHEAP read to FAIR."""
        provider = _StubProvider(
            vix=13.0,
            term=_CALM_TERM,
            skew_percentile=0.20,
        )

        default_env = assess_market_environment(provider, MARKET_ENVIRONMENT)
        narrowed_env = assess_market_environment(
            provider,
            replace(
                MARKET_ENVIRONMENT, vol_regime_low=0.10, vol_regime_high=0.12
            ),
        )

        assert default_env.hedge_cost_verdict == HedgeCostVerdict.CHEAP
        assert narrowed_env.hedge_cost_verdict == HedgeCostVerdict.FAIR
        assert narrowed_env.regime_label is VixBand.ABOVE

    def test_ips_term_tolerance_changes_the_shape(self) -> None:
        """The IPS term-contango tolerance moves the term-structure shape."""
        # VIX3M - VIX = 0.3 vol points; VIX6M - VIX3M = 0.2.
        term = {
            "VIX9D": 14.8,
            "VIX": 15.0,
            "VIX3M": 15.3,
            "VIX6M": 15.5,
            "VIX1Y": 15.7,
        }
        provider = _StubProvider(vix=15.0, term=term)

        # Default tolerance 0.5 > 0.3 slope -> FLAT.
        assert (
            assess_market_environment(provider, MARKET_ENVIRONMENT).term_shape
            == TermShape.FLAT
        )
        # Tolerance 0.1 < 0.3 slope -> now reads as CONTANGO.
        tight = replace(MARKET_ENVIRONMENT, term_contango_tolerance=0.1)
        assert (
            assess_market_environment(provider, tight).term_shape
            == TermShape.CONTANGO
        )

    def test_skew_lookback_days_read_from_policy(self) -> None:
        """The IPS window reaches get_skew_percentile unchanged (#317)."""
        provider = _StubProvider()

        env = assess_market_environment(
            provider,
            replace(MARKET_ENVIRONMENT, skew_lookback_days=504),
        )

        assert provider.received_lookback_days == 504
        assert env.skew_lookback_days == 504

    def test_no_policy_measures_nothing_and_asks_the_feed_nothing(
        self,
    ) -> None:
        """With no ips.yaml loaded there is no window, band or verdict."""
        provider = _StubProvider()

        env = assess_market_environment(provider, None)

        assert provider.received_lookback_days is None
        assert env.skew_lookback_days is None
        assert env.vix is None
        assert env.skew_percentile is None
        assert env.regime_label is None
        assert env.term_shape is None
        assert env.hedge_cost_verdict is None
        assert env.data_quality is DataQuality.UNAVAILABLE

    def test_unavailable_snapshot_carries_no_window(self) -> None:
        """A failed provider reports no window rather than a fabricated one."""
        env = assess_market_environment(_FailingProvider(), MARKET_ENVIRONMENT)

        assert env.skew_lookback_days is None


class TestDescribeLookback:
    """describe_lookback names the window every percentile must state."""

    @pytest.mark.parametrize(
        ("sessions", "expected"),
        [
            (252, "trailing 1 year of 252 sessions"),
            (504, "trailing 2 years of 252 sessions"),
            (1260, "trailing 5 years of 252 sessions"),
            (100, "trailing 100 sessions"),
            (1254, "trailing 1,254 sessions"),
        ],
    )
    def test_describe_lookback(self, sessions: int, expected: str) -> None:
        """Whole 252-session years read as years; anything else as sessions."""
        assert describe_lookback(sessions) == expected


class TestDataQualityStatic:
    """DataQuality follows the observations' Source, not provider type."""

    def test_static_member_exists(self) -> None:
        """DataQuality.STATIC is a valid member with value 'STATIC'."""
        assert DataQuality.STATIC == "STATIC"

    def test_static_provider_yields_static_quality(self) -> None:
        """assess_market_environment returns STATIC for StaticProvider."""
        from deltadewa.marketdata import StaticProvider

        env = assess_market_environment(StaticProvider(), MARKET_ENVIRONMENT)
        assert env.data_quality == DataQuality.STATIC

    def test_live_stub_yields_live(self) -> None:
        """All-LIVE observations return DataQuality.LIVE."""
        env = assess_market_environment(_StubProvider(), MARKET_ENVIRONMENT)
        assert env.data_quality == DataQuality.LIVE

    def test_static_observations_yield_static(self) -> None:
        """Synthetic observations return DataQuality.STATIC."""
        env = assess_market_environment(
            _StubProvider(source=Source.STATIC), MARKET_ENVIRONMENT
        )
        assert env.data_quality == DataQuality.STATIC

    def test_erroring_stub_yields_unavailable(self) -> None:
        """A provider that raises MarketDataError returns UNAVAILABLE."""
        env = assess_market_environment(_FailingProvider(), MARKET_ENVIRONMENT)
        assert env.data_quality == DataQuality.UNAVAILABLE

    def test_static_case_populates_fields(self) -> None:
        """DataQuality.STATIC does not suppress environment fields."""
        from deltadewa.marketdata import StaticProvider

        env = assess_market_environment(StaticProvider(), MARKET_ENVIRONMENT)
        assert env.vix is not None
        assert env.regime_label is not None


class _MixedSourceProvider(_StubProvider):
    """Stub whose VIX reading is weaker/older than the rest."""

    def __init__(
        self,
        vix_source: Source = Source.STALE,
        vix_as_of: datetime | None = None,
    ) -> None:
        super().__init__()
        self.vix_source = vix_source
        self.vix_as_of = vix_as_of

    def get_vix(self) -> Observation[float]:
        return _obs(self.vix, self.vix_source, self.vix_as_of)


class TestDataQualityAggregation:
    """The snapshot is only as good — and as fresh — as its weakest input."""

    def test_one_stale_reading_makes_the_snapshot_stale(self) -> None:
        """Three LIVE readings do not launder one STALE one."""
        env = assess_market_environment(
            _MixedSourceProvider(), MARKET_ENVIRONMENT
        )

        assert env.data_quality == DataQuality.STALE

    def test_one_cached_reading_downgrades_live(self) -> None:
        """A cache hit among live readings reports CACHED."""
        env = assess_market_environment(
            _MixedSourceProvider(vix_source=Source.CACHED),
            MARKET_ENVIRONMENT,
        )

        assert env.data_quality == DataQuality.CACHED

    def test_one_static_reading_makes_the_snapshot_static(self) -> None:
        """A single invented number contaminates the whole reading."""
        env = assess_market_environment(
            _MixedSourceProvider(vix_source=Source.STATIC),
            MARKET_ENVIRONMENT,
        )

        assert env.data_quality == DataQuality.STATIC

    def test_as_of_is_the_oldest_reading(self) -> None:
        """The banner must show the stalest input, not the freshest."""
        older = datetime(2026, 7, 1, tzinfo=UTC)

        env = assess_market_environment(
            _MixedSourceProvider(vix_source=Source.LIVE, vix_as_of=older),
            MARKET_ENVIRONMENT,
        )

        assert env.as_of == older

    def test_static_snapshot_has_no_as_of(self) -> None:
        """Synthetic values have no observation date to report."""
        env = assess_market_environment(
            _StubProvider(source=Source.STATIC), MARKET_ENVIRONMENT
        )

        assert env.as_of is None

    def test_unavailable_snapshot_has_no_as_of(self) -> None:
        """A failed provider reports no timestamp either."""
        env = assess_market_environment(_FailingProvider(), MARKET_ENVIRONMENT)

        assert env.data_quality == DataQuality.UNAVAILABLE
        assert env.as_of is None

    def test_combined_as_of_and_quality_are_unchanged_by_series(self) -> None:
        """#368 pin: adding per-series provenance changes nothing combined.

        The combination rule stays exactly as conservative as before —
        #368 adds resolution (``series``/``fetched_at``/``oldest_series``)
        rather than loosening the worst-of/oldest-of reduction every
        existing consumer (the banner, the digest gate) already depends
        on.
        """
        older = datetime(2026, 7, 1, tzinfo=UTC)
        env = assess_market_environment(
            _MixedSourceProvider(vix_source=Source.CACHED, vix_as_of=older),
            MARKET_ENVIRONMENT,
        )

        assert env.data_quality == DataQuality.CACHED
        assert env.as_of == older


class TestSeriesProvenance:
    """#368: per-series provenance, kept rather than discarded on combine."""

    def test_series_carries_all_four_readings(self) -> None:
        env = assess_market_environment(_StubProvider(), MARKET_ENVIRONMENT)

        names = {s.name for s in env.series}
        assert names == {
            "vix",
            "vix_term_structure",
            "skew_index",
            "skew_percentile",
        }

    def test_lagged_series_is_named_oldest(self) -> None:
        """The exact #368 field-test scenario: one lagged, cached series."""
        older = datetime(2026, 7, 1, tzinfo=UTC)
        env = assess_market_environment(
            _MixedSourceProvider(vix_source=Source.CACHED, vix_as_of=older),
            MARKET_ENVIRONMENT,
        )

        assert env.oldest_series == "vix"
        vix_entry = next(s for s in env.series if s.name == "vix")
        assert vix_entry.quality == DataQuality.CACHED
        assert vix_entry.as_of == older
        # The pipeline itself ran recently even though VIX's own as_of is
        # old — fetched_at is what tells the two apart.
        assert env.fetched_at == _FETCHED

    def test_all_live_has_fetched_at_matching_as_of_series(self) -> None:
        env = assess_market_environment(_StubProvider(), MARKET_ENVIRONMENT)

        assert env.fetched_at == _FETCHED
        assert env.oldest_series is not None

    def test_static_snapshot_has_no_series_provenance(self) -> None:
        """A single made-up number has no honest 'oldest' to name."""
        env = assess_market_environment(
            _MixedSourceProvider(vix_source=Source.STATIC),
            MARKET_ENVIRONMENT,
        )

        assert env.oldest_series is None
        assert env.fetched_at is None

    def test_unavailable_snapshot_has_no_series_at_all(self) -> None:
        env = assess_market_environment(_FailingProvider(), MARKET_ENVIRONMENT)

        assert env.series == ()
        assert env.fetched_at is None
        assert env.oldest_series is None


class TestTheVixBandReadIsTheIpsBand:
    """#429: the read is cut by the band's own edges and nothing else."""

    @pytest.mark.parametrize(
        ("low_pct", "high_pct"),
        [(25.0, 75.0), (60.0, 75.0), (25.0, 40.0), (5.0, 10.0)],
    )
    def test_the_label_percentiles_no_longer_move_the_read(
        self,
        low_pct: float,
        high_pct: float,
    ) -> None:
        # The two keys stay required until 12e; nothing reads them.
        policy = replace(
            MARKET_ENVIRONMENT,
            vol_regime_low=0.15,
            vol_regime_high=0.35,
            vix_label_low_pct=low_pct,
            vix_label_high_pct=high_pct,
        )

        reading = assess_market_environment(
            StaticProvider(spot_prices={"SPX": 5000.0}, vix=25.0),
            policy,
        )

        assert reading.regime_label is VixBand.INSIDE

    @pytest.mark.parametrize(
        ("low", "high", "band"),
        [
            (0.15, 0.35, VixBand.INSIDE),
            (0.26, 0.35, VixBand.BELOW),
            (0.15, 0.24, VixBand.ABOVE),
        ],
    )
    def test_moving_an_edge_moves_the_read(
        self,
        low: float,
        high: float,
        band: VixBand,
    ) -> None:
        policy = replace(
            MARKET_ENVIRONMENT,
            vol_regime_low=low,
            vol_regime_high=high,
        )

        reading = assess_market_environment(
            StaticProvider(spot_prices={"SPX": 5000.0}, vix=25.0),
            policy,
        )

        assert reading.regime_label is band
