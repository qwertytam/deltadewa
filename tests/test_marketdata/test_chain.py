"""Tests for deltadewa.marketdata.chain: contracts and matching."""

from __future__ import annotations

from datetime import date
from zoneinfo import ZoneInfo

import pytest

from deltadewa.constants import OptionType
from deltadewa.marketdata import MarketDataError
from deltadewa.marketdata.chain import (
    MatchFlag,
    parse_occ_symbol,
    session_close,
)
from deltadewa.marketdata.marketdata_chain import parse_marketdata_chain
from tests.chain_builders import (
    BOTH_ROOTS,
    DECEMBER,
    JUNE_THURSDAY,
    SESSION,
    WEEKLY_ONLY,
    occ,
    payload,
    raw_contract,
    standard_chain,
)

_NEW_YORK = ZoneInfo("America/New_York")
_MAX_SPREAD = 25.0


class TestOccSymbol:
    """Terms are read from the contract symbol, never computed."""

    def test_spxo_is_dropped(self) -> None:
        """The unidentified third root is never kept."""
        snapshot = parse_marketdata_chain(standard_chain())

        assert {quote.root for quote in snapshot.quotes} == {"SPX", "SPXW"}

    def test_expiry_is_read_from_the_symbol(self) -> None:
        """A monthly on a holiday-Friday week keeps its Thursday date."""
        snapshot = parse_marketdata_chain(standard_chain())

        assert JUNE_THURSDAY in snapshot.expiries()
        assert JUNE_THURSDAY.weekday() == 3

    def test_strike_is_scaled_from_eight_digits(self) -> None:
        """``05200000`` is a 5,200 strike."""
        terms = parse_occ_symbol(
            occ("SPX", DECEMBER, OptionType.PUT, 5200.0),
        )

        assert terms is not None
        assert terms.strike == pytest.approx(5200.0)
        assert terms.option_type is OptionType.PUT

    @pytest.mark.parametrize("symbol", ["NOT-OCC", "SPX261399P00500000"])
    def test_an_unreadable_symbol_is_a_market_data_error(
        self,
        symbol: str,
    ) -> None:
        with pytest.raises(MarketDataError):
            parse_occ_symbol(symbol)

    def test_a_zero_vendor_iv_means_unsolved_and_a_bid_is_separate(
        self,
    ) -> None:
        symbol = occ("SPX", DECEMBER, OptionType.PUT, 5200.0)
        snapshot = parse_marketdata_chain(
            payload([raw_contract(symbol, bid=99.0, ask=101.0, iv=0.0)]),
        )

        quote = snapshot.quotes[0]
        assert quote.vendor_iv is None
        assert quote.bid == pytest.approx(99.0)

    def test_null_open_interest_and_volume_stay_none(self) -> None:
        """Absent counts are None, not zero."""
        symbol = occ("SPX", DECEMBER, OptionType.PUT, 5200.0)
        snapshot = parse_marketdata_chain(
            payload(
                [
                    raw_contract(
                        symbol,
                        bid=1.0,
                        ask=2.0,
                        iv=0.3,
                        open_interest=None,
                        volume=None,
                    ),
                ],
            ),
        )

        assert snapshot.quotes[0].open_interest is None
        assert snapshot.quotes[0].volume is None


def test_session_close_is_1615_new_york() -> None:
    """SPX options close at 16:15 New York."""
    close = session_close(SESSION)

    assert close.astimezone(_NEW_YORK).time().isoformat() == "16:15:00"


class TestMatch:
    """ChainSnapshot.match finds one contract and flags an unusable quote."""

    def _snapshot(self):
        return parse_marketdata_chain(standard_chain())

    def test_spx_only_date_matches_spx(self) -> None:
        """A monthly lists on SPX only."""
        match = self._snapshot().match(
            expiry=JUNE_THURSDAY,
            option_type=OptionType.PUT,
            strike=4400.0,
            max_spread_pct=_MAX_SPREAD,
        )

        assert match.quote is not None
        assert match.quote.root == "SPX"
        assert match.flags == frozenset()

    def test_weekly_only_date_falls_to_spxw(self) -> None:
        """SPXW is used where SPX does not list the date."""
        match = self._snapshot().match(
            expiry=WEEKLY_ONLY,
            option_type=OptionType.PUT,
            strike=4400.0,
            max_spread_pct=_MAX_SPREAD,
        )

        assert match.quote is not None
        assert match.quote.root == "SPXW"

    def test_both_roots_prefers_spx_and_says_so(self) -> None:
        """Where both list the date SPX wins and the match is ambiguous."""
        match = self._snapshot().match(
            expiry=BOTH_ROOTS,
            option_type=OptionType.PUT,
            strike=4400.0,
            max_spread_pct=_MAX_SPREAD,
        )

        assert match.quote is not None
        assert match.quote.root == "SPX"
        assert match.other_root is not None
        assert match.other_root.root == "SPXW"
        assert match.flags == frozenset({MatchFlag.AMBIGUOUS_ROOT})

    def test_unlisted_contract_is_absent(self) -> None:
        """No strike, no match."""
        match = self._snapshot().match(
            expiry=DECEMBER,
            option_type=OptionType.PUT,
            strike=4650.0,
            max_spread_pct=_MAX_SPREAD,
        )

        assert match.quote is None
        assert match.flags == frozenset({MatchFlag.ABSENT})

    def test_a_call_is_not_a_put(self) -> None:
        """Type is part of the key."""
        match = self._snapshot().match(
            expiry=DECEMBER,
            option_type=OptionType.CALL,
            strike=4400.0,
            max_spread_pct=_MAX_SPREAD,
        )

        assert MatchFlag.ABSENT in match.flags

    def test_spxo_is_never_matched(self) -> None:
        """The SPXO Wednesday has no match even where it is the only line."""
        match = self._snapshot().match(
            expiry=date(2026, 11, 18),
            option_type=OptionType.PUT,
            strike=5000.0,
            max_spread_pct=_MAX_SPREAD,
        )

        assert match.flags == frozenset({MatchFlag.ABSENT})

    @pytest.mark.parametrize(
        ("bid", "ask", "expected"),
        [
            (0.0, 2.0, {MatchFlag.ZERO_BID}),
            (1.0, 0.0, {MatchFlag.NO_ASK}),
            (0.0, 0.0, {MatchFlag.ZERO_BID, MatchFlag.NO_ASK}),
            (10.0, 20.0, {MatchFlag.WIDE}),
            (11.0, 10.0, {MatchFlag.CROSSED}),
            (10.0, 11.0, set()),
        ],
    )
    def test_quote_flags(
        self,
        bid: float,
        ask: float,
        expected: set[MatchFlag],
    ) -> None:
        """Bid, ask and spread are tested separately from the vendor IV."""
        symbol = occ("SPX", DECEMBER, OptionType.PUT, 4000.0)
        snapshot = parse_marketdata_chain(
            payload([raw_contract(symbol, bid=bid, ask=ask, iv=0.0)]),
        )

        match = snapshot.match(
            expiry=DECEMBER,
            option_type=OptionType.PUT,
            strike=4000.0,
            max_spread_pct=_MAX_SPREAD,
        )

        assert match.flags == frozenset(expected)

    def test_listed_strikes_span_both_roots(self) -> None:
        """The strike list for a date is the union over the roots."""
        strikes = self._snapshot().listed_strikes(
            expiry=BOTH_ROOTS,
            option_type=OptionType.PUT,
        )

        assert strikes[0] == pytest.approx(2500.0)
        assert strikes[-1] == pytest.approx(5100.0)
        assert len(strikes) == len(set(strikes))
