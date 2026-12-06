"""ProgramState prices the saved book on the feed and saves no market input.

The state keeps one saved record, with no spot, rate or IV in it, and derives
the priced book every reader sees from that record and the feed. These tests
pin the contract between them: where each input comes from, what happens when
there is no feed, that a fetched number never reaches the file, and that an
edit reprices on the readings the process took at start.

The books and chains are synthetic (``tests/feed_fixtures.py``) and run
through the real resolver.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest

from deltadewa.analysis import pricing_resolution
from deltadewa.analysis.pricing_resolution import InputOrigin, OverrideKind
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.history_cli import take_mark
from deltadewa.marketdata.chain_history import (
    HeldContract,
    append_daily_record,
)
from deltadewa.portfolio.book_record import DividendYield
from deltadewa.portfolio.decisions import ReviewSubmission
from deltadewa.portfolio.history import OpenOrder
from deltadewa.portfolio.vol_quote import (
    NoSurfaceError,
    VolOrigin,
    VolQuote,
)
from deltadewa.state import (
    CHAIN_HISTORY_DIRNAME,
    ConfirmationRequiredError,
    ProgramState,
    UnpricedBookError,
)
from tests.chain_builders import DIVIDEND, RATE, SPOT, engine_price, smile
from tests.clock_helpers import days_from_today, program_date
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
    session_of,
    write_book,
)

if TYPE_CHECKING:
    from pathlib import Path

    from deltadewa.ips_config import IpsConfig
    from deltadewa.marketdata import MarketDataProvider

#: A strike no held lot has, so the standard chain does not list it.
_UNLISTED = 3750.0
#: The volatility the new lot's fill is priced at.
_FILL_VOL = 0.27
_MARKET_KEYS = ("spot_price", "risk_free_rate", '"volatility":')


@pytest.fixture
def state(tmp_path: Path) -> ProgramState:
    """The saved book, priced through a synthetic feed."""
    write_book(tmp_path)
    return load_state(tmp_path, feed_ips(tmp_path), make_provider())


def _saved(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / "program_state.json").read_text())


def _empty_provider() -> FedProvider:
    return FedProvider(chains={}, rates={})


def _record_history(tmp_path: Path) -> None:
    """Record today's chain and rate, as the refresh job does."""
    provider = make_provider()
    append_daily_record(
        provider.chains["SPX"],
        [HeldContract(leg_expiry().date(), OptionType.PUT, k) for k in STRIKES],
        tmp_path / CHAIN_HISTORY_DIRNAME,
        rate=provider.get_rate("DGS1"),
        rate_series="DGS1",
    )


def _new_order(strike: float = _UNLISTED) -> OpenOrder:
    """Return an order filled at the engine's price for ``_FILL_VOL``."""
    return OpenOrder(
        strike_price=strike,
        maturity_date=leg_expiry(),
        option_type=OptionType.PUT,
        quantity=5,
        price_per_share=engine_price(
            leg_expiry().date(),
            OptionType.PUT,
            strike,
            vol=_FILL_VOL,
            spot=SPOT,
            rate=RATE,
            dividend=DIVIDEND,
            valuation=program_date().date(),
        ),
        fees=1.0,
    )


def _priced_vols(state: ProgramState) -> dict[float, float]:
    return {
        p.option.strike_price: p.option.volatility
        for p in state.portfolio.positions
    }


class TestThePricedBook:
    """Every reader sees the feed's values."""

    def test_readers_see_the_fetched_spot_rate_and_ivs(
        self,
        state: ProgramState,
    ) -> None:
        book = state.portfolio

        assert book.spot_price == pytest.approx(SPOT)
        assert book.risk_free_rate == pytest.approx(RATE)
        assert book.dividend_yield == pytest.approx(DIVIDEND)
        for strike in STRIKES:
            assert _priced_vols(state)[strike] == pytest.approx(
                smile(strike),
                abs=2e-3,
            )

    def test_every_input_says_where_it_came_from(
        self,
        state: ProgramState,
    ) -> None:
        resolution = state.resolution

        assert resolution.spot is not None
        assert resolution.risk_free_rate is not None
        assert resolution.spot.origin is InputOrigin.FETCHED
        assert resolution.risk_free_rate.origin is InputOrigin.FETCHED
        assert {leg.origin for leg in resolution.legs.values()} == {
            InputOrigin.FETCHED,
        }
        assert resolution.priced_session == session_of(program_date())
        assert resolution.error is None

    def test_an_edit_builds_a_new_priced_book(
        self,
        state: ProgramState,
    ) -> None:
        """A render holding the old book is not changed under it (#299)."""
        held = state.portfolio
        lots = [p.position_id for p in held.positions]

        state.remove_position(0, confirm=True)

        assert state.portfolio is not held
        assert [p.position_id for p in held.positions] == lots
        assert len(state.portfolio.positions) == len(lots) - 1

    def test_two_loads_of_one_book_agree(self, tmp_path: Path) -> None:
        """The app and the digest each load: one cache, one answer."""
        write_book(tmp_path)
        ips = feed_ips(tmp_path)

        first = load_state(tmp_path, ips, make_provider())
        second = load_state(tmp_path, ips, make_provider())

        assert first.portfolio.spot_price == second.portfolio.spot_price
        assert _priced_vols(first) == _priced_vols(second)


class TestNothingPricesTheBook:
    """With no spot or no rate there is no priced book, and it says so."""

    def _assert_unpriced(self, state: ProgramState) -> None:
        assert state.priced is False
        with pytest.raises(UnpricedBookError, match="not priced"):
            _ = state.portfolio
        assert len(state.record.legs) == len(STRIKES)
        assert state.resolution.unmeasured_legs == {
            leg.position_id for leg in state.record.legs
        }

    def test_no_chain_and_no_history(self, tmp_path: Path) -> None:
        write_book(tmp_path)

        state = load_state(
            tmp_path,
            feed_ips(tmp_path),
            make_provider(with_chain=False),
        )

        self._assert_unpriced(state)

    def test_a_chain_but_no_rate(self, tmp_path: Path) -> None:
        write_book(tmp_path)
        provider = make_provider()
        provider.rates = {}

        state = load_state(tmp_path, feed_ips(tmp_path), provider)

        self._assert_unpriced(state)

    def test_no_policy(self, tmp_path: Path) -> None:
        write_book(tmp_path)

        state = load_state(
            tmp_path,
            tmp_path / "no-such-ips.yaml",
            make_provider(),
        )

        self._assert_unpriced(state)
        assert "no ips.yaml" in (state.resolution.error or "")

    def test_a_provider_that_cannot_be_built_does_not_stop_the_load(
        self,
        tmp_path: Path,
    ) -> None:
        write_book(tmp_path)

        def broken(_ips: IpsConfig | None) -> MarketDataProvider:
            raise RuntimeError("cache directory unreadable")

        state = ProgramState.load(
            tmp_path,
            ips_path=feed_ips(tmp_path),
            default_exercise_style=ExerciseStyle.EUROPEAN,
            examples_dir=tmp_path / "none",
            market_data=broken,
        )

        self._assert_unpriced(state)
        assert "cache directory unreadable" in (state.resolution.error or "")

    def test_the_book_can_still_be_edited_and_saved(
        self,
        tmp_path: Path,
    ) -> None:
        write_book(tmp_path)
        state = load_state(tmp_path, feed_ips(tmp_path), _empty_provider())

        state.set_underlying_quantity(2_000.0)

        saved = _saved(tmp_path)["book"]
        assert saved["underlying_quantity"] == pytest.approx(2_000.0)
        assert state.dirty is False
        assert state.priced is False

    def test_a_lot_opened_then_has_no_entry_spot(self, tmp_path: Path) -> None:
        """An unknown spot is recorded as unknown, not as zero."""
        write_book(tmp_path)
        state = load_state(tmp_path, feed_ips(tmp_path), _empty_provider())

        leg = state.open_position(_new_order())

        assert leg.entry_spot is None


class TestTheHistoryPricesARestoredHost:
    """The cache is not backed up; the chain history in exports/ is."""

    def test_with_an_empty_cache_the_recorded_session_prices_the_book(
        self,
        tmp_path: Path,
    ) -> None:
        write_book(tmp_path)
        _record_history(tmp_path)

        state = load_state(tmp_path, feed_ips(tmp_path), _empty_provider())

        assert state.portfolio.spot_price == pytest.approx(SPOT)
        assert state.portfolio.risk_free_rate == pytest.approx(RATE)
        for strike in STRIKES:
            assert _priced_vols(state)[strike] == pytest.approx(
                smile(strike),
                abs=2e-3,
            )
        assert state.resolution.priced_session == session_of(program_date())

    def test_the_candidate_surface_needs_a_cached_chain(
        self,
        tmp_path: Path,
    ) -> None:
        """The history prices held lots; it is no surface for new ones."""
        write_book(tmp_path)
        _record_history(tmp_path)

        state = load_state(tmp_path, feed_ips(tmp_path), _empty_provider())

        assert state.portfolio.vol_source is None


class TestAResolverFault:
    """A bug in resolving is contained: history first, then unpriced."""

    def test_a_fault_on_the_cache_falls_back_to_the_history(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        write_book(tmp_path)
        _record_history(tmp_path)
        real = pricing_resolution.resolve_pricing_inputs

        def faults_on_the_cache(**kwargs: Any) -> Any:
            if kwargs["feed"].chain is not None:
                raise RuntimeError("resolver fault")
            return real(**kwargs)

        monkeypatch.setattr(
            pricing_resolution,
            "resolve_pricing_inputs",
            faults_on_the_cache,
        )

        state = load_state(tmp_path, feed_ips(tmp_path), make_provider())

        assert state.portfolio.spot_price == pytest.approx(SPOT)
        error = state.resolution.error or ""
        assert "resolver fault" in error
        assert "recorded history alone" in error

    def test_a_fault_on_both_leaves_the_book_unpriced_and_editable(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        write_book(tmp_path)

        def boom(**_kwargs: object) -> object:
            raise RuntimeError("resolver fault")

        monkeypatch.setattr(
            pricing_resolution,
            "resolve_pricing_inputs",
            boom,
        )
        state = load_state(tmp_path, feed_ips(tmp_path), make_provider())

        state.set_underlying_quantity(1_500.0)

        assert state.priced is False
        assert "resolver fault" in (state.resolution.error or "")
        assert state.record.underlying_quantity == pytest.approx(1_500.0)


class TestANewLotsFirstIv:
    """A contract the chain has never quoted is priced from its own fill."""

    def test_it_is_priced_from_the_fill(self, state: ProgramState) -> None:
        leg = state.open_position(_new_order())

        resolved = state.resolution.legs[leg.position_id]
        assert resolved.origin is InputOrigin.FILL
        assert resolved.value == pytest.approx(_FILL_VOL, abs=2e-3)
        assert _priced_vols(state)[_UNLISTED] == resolved.value

    def test_the_entry_spot_is_the_spot_that_prices_the_book(
        self,
        state: ProgramState,
    ) -> None:
        leg = state.open_position(_new_order())

        assert leg.entry_spot == pytest.approx(SPOT)

    def test_the_chains_quote_replaces_it_once_there_is_one(
        self,
        state: ProgramState,
        tmp_path: Path,
    ) -> None:
        leg = state.open_position(_new_order())
        later = make_provider()
        later.chains = {
            "SPX": fed_chain(leg_expiry().date(), (*STRIKES, _UNLISTED)),
        }

        reloaded = load_state(tmp_path, feed_ips(tmp_path), later)

        resolved = reloaded.resolution.legs[leg.position_id]
        assert resolved.origin is InputOrigin.FETCHED
        assert resolved.value == pytest.approx(smile(_UNLISTED), abs=2e-3)

    def test_with_no_quote_and_no_fill_the_lot_is_not_priced(
        self,
        tmp_path: Path,
    ) -> None:
        write_book(tmp_path, book_record((STRIKES[0], _UNLISTED)))

        state = load_state(tmp_path, feed_ips(tmp_path), make_provider())

        resolved = state.resolution.legs[f"lot-{_UNLISTED:g}"]
        assert resolved.origin is InputOrigin.UNMEASURED
        assert resolved.value is None
        assert "no opening fill" in resolved.detail
        assert [leg.strike_price for leg in state.portfolio.unpriced_legs] == [
            _UNLISTED,
        ]
        assert list(_priced_vols(state)) == [STRIKES[0]]
        # /design counts unpriced lots off the resolution, and /monitor and
        # the digest off the priced book: the two must be one set.
        assert state.resolution.unmeasured_legs == {
            leg.position_id for leg in state.portfolio.unpriced_legs
        }


class TestTheFileCarriesNoMarketInput:
    """A fetched number is never written to the book file."""

    def test_an_edit_saves_no_market_input(
        self,
        state: ProgramState,
        tmp_path: Path,
    ) -> None:
        state.set_underlying_quantity(2_000.0)

        text = (tmp_path / "program_state.json").read_text()

        for key in _MARKET_KEYS:
            assert key not in text
        assert "vol_source" not in text

    def test_an_exported_snapshot_is_the_saved_record(
        self,
        state: ProgramState,
    ) -> None:
        path = state.export_snapshot("copy.json")

        text = path.read_text()
        for key in _MARKET_KEYS:
            assert key not in text
        assert [
            row["position_id"] for row in json.loads(text)["positions"]
        ] == [leg.position_id for leg in state.record.legs]


class TestOverrides:
    """A pin sits above the feed until it is cleared."""

    def test_a_spot_override_prices_the_book_and_keeps_the_feeds_figure(
        self,
        state: ProgramState,
    ) -> None:
        state.set_input_override(
            OverrideKind.SPOT, 4900.0, confirm=True, reason="the close is wrong"
        )

        assert state.portfolio.spot_price == pytest.approx(4900.0)
        spot = state.resolution.spot
        assert spot is not None
        assert spot.origin is InputOrigin.OVERRIDE
        assert spot.fetched == pytest.approx(SPOT)

    def test_it_is_saved_apart_from_any_market_input(
        self,
        state: ProgramState,
        tmp_path: Path,
    ) -> None:
        state.set_input_override(
            OverrideKind.SPOT, 4900.0, confirm=True, reason="the close is wrong"
        )

        pin = _saved(tmp_path)["book"]["spot_override"]

        assert pin["value"] == pytest.approx(4900.0)
        assert pin["set_at"]
        assert pin["reason"] == "the close is wrong"
        assert "spot_price" not in (tmp_path / "program_state.json").read_text()

    def test_it_survives_a_restart(
        self,
        state: ProgramState,
        tmp_path: Path,
    ) -> None:
        state.set_input_override(
            OverrideKind.SPOT, 4900.0, confirm=True, reason="the close is wrong"
        )

        reloaded = load_state(tmp_path, feed_ips(tmp_path), make_provider())

        assert reloaded.portfolio.spot_price == pytest.approx(4900.0)

    def test_a_blank_reason_pins_nothing(
        self,
        state: ProgramState,
    ) -> None:
        with pytest.raises(ValueError, match="needs a reason"):
            state.set_input_override(
                OverrideKind.SPOT,
                4900.0,
                reason="  ",
                confirm=True,
            )

        assert state.record.spot_override is None

    def test_clearing_it_returns_to_the_feed(
        self,
        state: ProgramState,
    ) -> None:
        state.set_input_override(
            OverrideKind.SPOT, 4900.0, confirm=True, reason="the close is wrong"
        )

        state.clear_input_override(OverrideKind.SPOT, confirm=True)

        assert state.portfolio.spot_price == pytest.approx(SPOT)
        assert state.record.spot_override is None
        spot = state.resolution.spot
        assert spot is not None
        assert spot.origin is InputOrigin.FETCHED

    def test_an_iv_override_prices_one_lot(
        self,
        state: ProgramState,
    ) -> None:
        pinned, other = (leg.position_id for leg in state.record.legs)

        state.set_input_override(
            OverrideKind.VOLATILITY,
            0.40,
            position_id=pinned,
            confirm=True,
            reason="the close is wrong",
        )

        resolved = state.resolution.legs[pinned]
        assert resolved.origin is InputOrigin.OVERRIDE
        assert resolved.value == pytest.approx(0.40)
        assert resolved.fetched == pytest.approx(smile(STRIKES[0]), abs=2e-3)
        assert state.resolution.legs[other].origin is InputOrigin.FETCHED

    def test_it_prices_a_lot_nothing_else_can(self, tmp_path: Path) -> None:
        """The emergency use: an unmeasured lot gets your IV."""
        write_book(tmp_path, book_record((STRIKES[0], _UNLISTED)))
        state = load_state(tmp_path, feed_ips(tmp_path), make_provider())

        state.set_input_override(
            OverrideKind.VOLATILITY,
            0.30,
            position_id=f"lot-{_UNLISTED:g}",
            confirm=True,
            reason="the close is wrong",
        )

        assert state.portfolio.unpriced_legs == ()
        assert _priced_vols(state)[_UNLISTED] == pytest.approx(0.30)

    def test_it_needs_confirmation(self, state: ProgramState) -> None:
        with pytest.raises(ConfirmationRequiredError):
            state.set_input_override(
                OverrideKind.SPOT, 4900.0, reason="the close is wrong"
            )
        with pytest.raises(ConfirmationRequiredError):
            state.clear_input_override(OverrideKind.SPOT)

    @pytest.mark.parametrize("bad", [0.0, -1.0, float("nan"), float("inf")])
    def test_a_nonsense_value_is_refused(
        self,
        state: ProgramState,
        bad: float,
    ) -> None:
        with pytest.raises(ValueError, match="positive number"):
            state.set_input_override(
                OverrideKind.SPOT,
                bad,
                confirm=True,
                reason="the close is wrong",
            )

        assert state.record.spot_override is None

    def test_an_iv_typed_as_a_percentage_is_refused(
        self,
        state: ProgramState,
    ) -> None:
        with pytest.raises(ValueError, match="fraction"):
            state.set_input_override(
                OverrideKind.VOLATILITY,
                25.0,
                position_id=state.record.legs[0].position_id,
                confirm=True,
                reason="the close is wrong",
            )

    @pytest.mark.parametrize(
        ("position_id", "message"),
        [("gone", "no longer in the book"), (None, "names the option")],
    )
    def test_an_iv_override_names_a_held_lot(
        self,
        state: ProgramState,
        position_id: str | None,
        message: str,
    ) -> None:
        with pytest.raises(ValueError, match=message):
            state.set_input_override(
                OverrideKind.VOLATILITY,
                0.3,
                position_id=position_id,
                confirm=True,
                reason="the close is wrong",
            )


class TestTheDividendYield:
    """The one pricing input a person types."""

    def test_changing_it_needs_confirmation(self, state: ProgramState) -> None:
        with pytest.raises(ConfirmationRequiredError):
            state.set_dividend_yield(0.02)
        with pytest.raises(ConfirmationRequiredError):
            state.record_review(ReviewSubmission(dividend_yield=DIVIDEND))

        assert state.record.dividend_yield.value == pytest.approx(DIVIDEND)

    def test_a_new_value_reprices_the_book(self, state: ProgramState) -> None:
        before = _priced_vols(state)

        state.set_dividend_yield(0.03, confirm=True)

        assert state.portfolio.dividend_yield == pytest.approx(0.03)
        assert _priced_vols(state) != before

    def test_confirming_stamps_now_and_keeps_the_value(
        self,
        tmp_path: Path,
    ) -> None:
        stale = days_from_today(-200)
        write_book(
            tmp_path,
            replace(
                book_record(),
                dividend_yield=DividendYield(DIVIDEND, confirmed_at=stale),
            ),
        )
        state = load_state(tmp_path, feed_ips(tmp_path), make_provider())

        state.record_review(
            ReviewSubmission(dividend_yield=DIVIDEND),
            confirm=True,
        )

        confirmed = state.record.dividend_yield
        assert confirmed.value == pytest.approx(DIVIDEND)
        assert confirmed.confirmed_at is not None
        assert confirmed.confirmed_at > stale


class TestReplacingTheBook:
    """An import reprices the book that replaced it."""

    def test_import_rebuilds_the_priced_book(
        self,
        state: ProgramState,
    ) -> None:
        snapshot = state.export_snapshot("copy.json")
        state.remove_position(0, confirm=True)
        assert len(state.portfolio.positions) == len(STRIKES) - 1

        state.import_portfolio(snapshot, confirm=True)

        assert len(state.portfolio.positions) == len(STRIKES)
        assert state.portfolio.spot_price == pytest.approx(SPOT)
        assert set(state.resolution.legs) == {
            p.position_id for p in state.portfolio.positions
        }

    def test_an_edit_reprices_on_the_readings_taken_at_start(
        self,
        tmp_path: Path,
    ) -> None:
        """The feed is read once: one process never prices on two chains."""
        write_book(tmp_path)
        provider = make_provider()
        state = load_state(tmp_path, feed_ips(tmp_path), provider)
        provider.chains = {
            "SPX": fed_chain(leg_expiry().date(), STRIKES, spot=5200.0),
        }
        provider.rates = {"DGS1": FRED_PCT + 1.0}

        state.set_underlying_quantity(2_000.0)

        assert state.portfolio.spot_price == pytest.approx(SPOT)
        assert state.portfolio.risk_free_rate == pytest.approx(RATE)


class TestWeeklyMarks:
    """A mark records where each lot's IV came from."""

    def test_a_fed_book_is_marked_on_the_feed(
        self,
        state: ProgramState,
    ) -> None:
        outcome = take_mark(state, written_by="test", opening=True)

        assert outcome.mark is not None
        assert outcome.mark.spot == pytest.approx(SPOT)
        assert outcome.mark.priced_session == state.resolution.priced_session
        assert outcome.mark.sessions_behind is not None
        for leg in outcome.mark.legs:
            assert leg.volatility_origin == "FETCHED"
            assert leg.quote_session == state.resolution.priced_session

    def test_an_override_is_recorded_as_one(
        self,
        state: ProgramState,
    ) -> None:
        position_id = state.record.legs[0].position_id
        state.set_input_override(
            OverrideKind.VOLATILITY,
            0.40,
            position_id=position_id,
            confirm=True,
            reason="the close is wrong",
        )

        outcome = take_mark(state, written_by="test", opening=True)

        assert outcome.mark is not None
        origins = {
            leg.position_id: leg.volatility_origin for leg in outcome.mark.legs
        }
        assert origins[position_id] == "OVERRIDE"

    def test_an_unpriced_lot_is_marked_at_nothing(
        self,
        tmp_path: Path,
    ) -> None:
        write_book(tmp_path, book_record((STRIKES[0], _UNLISTED)))
        state = load_state(tmp_path, feed_ips(tmp_path), make_provider())

        outcome = take_mark(state, written_by="test", opening=True)

        assert outcome.mark is not None
        (unpriced,) = outcome.mark.unpriced_legs
        assert unpriced.position_id == f"lot-{_UNLISTED:g}"
        assert unpriced.value is None
        assert unpriced.price_per_share is None
        assert "1 lot(s) not priced" in outcome.message

    def test_an_unpriced_book_gets_no_mark(self, tmp_path: Path) -> None:
        write_book(tmp_path)
        state = load_state(tmp_path, feed_ips(tmp_path), _empty_provider())

        outcome = take_mark(state, written_by="test", opening=True)

        assert outcome.mark is None
        assert outcome.written is False
        assert "not priced" in outcome.message


class TestTheCandidateSurface:
    """Candidates are priced on the cached chain's smile."""

    def test_a_candidate_at_a_held_strike_has_the_held_lots_iv(
        self,
        state: ProgramState,
    ) -> None:
        held = state.portfolio.positions[1]

        quote = state.portfolio.candidate_vol(
            strike=held.option.strike_price,
            maturity=held.option.maturity_date,
            option_type=OptionType.PUT,
        )

        assert quote.origin is VolOrigin.EXACT
        assert quote.vol == pytest.approx(held.option.volatility)

    def test_a_datetime_maturity_reaches_the_surface_as_its_day(
        self,
        state: ProgramState,
    ) -> None:
        """A datetime of any class, or a plain date, is asked for as a date.

        The conversion must not depend on which ``datetime`` class object a
        caller built the value from (the clock-shift probe swaps it).
        """
        book = state.portfolio
        seen: list[object] = []

        class _Recorder:
            def vol_for(
                self,
                *,
                strike: float,
                maturity: object,
                option_type: OptionType,
            ) -> VolQuote:
                del strike, option_type
                seen.append(maturity)
                return VolQuote(0.2, VolOrigin.EXACT)

        book.vol_source = _Recorder()
        stamp = leg_expiry()
        book.candidate_vol(strike=4000.0, maturity=stamp)
        book.candidate_vol(strike=4000.0, maturity=stamp.date())

        assert seen == [stamp.date(), stamp.date()]
        assert all(type(day) is type(stamp.date()) for day in seen)

    def test_with_no_chain_a_candidate_is_unmeasured(
        self,
        tmp_path: Path,
    ) -> None:
        write_book(tmp_path)
        _record_history(tmp_path)
        state = load_state(tmp_path, feed_ips(tmp_path), _empty_provider())

        with pytest.raises(NoSurfaceError):
            state.portfolio.candidate_vol(strike=4000.0, maturity=leg_expiry())

    def test_changing_the_yield_re_solves_the_surface(
        self,
        state: ProgramState,
    ) -> None:
        def at_held_strike() -> float:
            return state.portfolio.candidate_vol(
                strike=4000.0,
                maturity=leg_expiry(),
            ).vol

        before = at_held_strike()

        state.set_dividend_yield(0.03, confirm=True)

        assert at_held_strike() != pytest.approx(before, abs=1e-4)
