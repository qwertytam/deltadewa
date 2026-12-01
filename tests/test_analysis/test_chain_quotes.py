"""Tests for deltadewa.analysis.chain_quotes."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from deltadewa.analysis.chain_quotes import read_contract
from deltadewa.constants import OptionType
from deltadewa.ips_config import IpsConfig, load_ips_config
from deltadewa.marketdata.chain import (
    MatchFlag,
)
from deltadewa.marketdata.marketdata_chain import parse_marketdata_chain
from tests.chain_builders import (
    BOTH_ROOTS,
    DECEMBER,
    DIVIDEND,
    RATE,
    SESSION,
    occ,
    payload,
    raw_contract,
    smile,
    standard_chain,
)

_EXAMPLE_IPS = Path(__file__).parents[2] / "config" / "ips.example.yaml"
_NEW_YORK = ZoneInfo("America/New_York")
#: Midday on the day after the chain's session, once it has been released.
_GRADED_AT = datetime(2026, 11, 17, 12, tzinfo=_NEW_YORK)


@pytest.fixture(name="snapshot")
def _snapshot():
    return parse_marketdata_chain(standard_chain())


@pytest.fixture(name="ips")
def _ips() -> IpsConfig:
    return load_ips_config(_EXAMPLE_IPS)


def _read(snapshot, **overrides):
    arguments = {
        "label": "L1",
        "expiry": DECEMBER,
        "option_type": OptionType.PUT,
        "strike": 4000.0,
        "risk_free_rate": RATE,
        "dividend_yield": DIVIDEND,
        "max_spread_pct": 25.0,
        "stale_after_sessions": 3,
        "now": _GRADED_AT,
    }
    arguments.update(overrides)
    return read_contract(snapshot, **arguments)


class TestReadContract:
    """One contract: matched, solved at our r and q, flagged."""

    def test_clean_quote_solves_the_smile_at_the_books_r_and_q(
        self,
        snapshot,
    ) -> None:
        """The chain was priced at (RATE, DIVIDEND): solving recovers it."""
        reading = _read(snapshot)

        assert reading.usable
        assert reading.quote is not None
        assert reading.solved_iv == pytest.approx(smile(4000.0), abs=2e-3)
        assert reading.session_date == SESSION

    def test_a_different_rate_gives_a_different_iv(self, snapshot) -> None:
        """The IV is the one at the caller's r, not the vendor's."""
        at_book = _read(snapshot)
        higher = _read(snapshot, risk_free_rate=RATE + 0.01)

        assert higher.solved_iv is not None
        assert at_book.solved_iv is not None
        assert higher.solved_iv > at_book.solved_iv

    def test_unlisted_contract_is_absent_and_unusable(self, snapshot) -> None:
        """No contract, no IV."""
        reading = _read(snapshot, strike=4050.0)

        assert reading.quote is None
        assert reading.flags == frozenset({MatchFlag.ABSENT})
        assert not reading.usable

    def test_ambiguous_root_is_still_usable(self, snapshot) -> None:
        """SPX was used; the note does not block pricing."""
        reading = _read(snapshot, expiry=BOTH_ROOTS)

        assert MatchFlag.AMBIGUOUS_ROOT in reading.flags
        assert reading.usable

    def test_zero_bid_is_not_solved(self) -> None:
        """A mid built from no bid is not a price."""
        symbol = occ("SPX", DECEMBER, OptionType.PUT, 3000.0)
        chain = parse_marketdata_chain(
            payload([raw_contract(symbol, bid=0.0, ask=0.4, iv=0.45)]),
        )

        reading = _read(chain, strike=3000.0)

        assert reading.flags == frozenset({MatchFlag.ZERO_BID})
        assert reading.solved_iv is None
        assert not reading.usable

    def test_crossed_quote_is_flagged_and_not_solved(self) -> None:
        """A bid above the ask is no market: no IV, never reads clean."""
        symbol = occ("SPX", DECEMBER, OptionType.PUT, 3000.0)
        chain = parse_marketdata_chain(
            payload([raw_contract(symbol, bid=3.0, ask=1.0, iv=0.45)]),
        )

        reading = _read(chain, strike=3000.0)

        assert reading.flags == frozenset({MatchFlag.CROSSED})
        assert reading.solved_iv is None
        assert not reading.usable

    def test_wide_quote_is_flagged_and_unusable(self) -> None:
        """Wider than the policy spread: shown, not trusted."""
        symbol = occ("SPX", DECEMBER, OptionType.PUT, 3000.0)
        chain = parse_marketdata_chain(
            payload([raw_contract(symbol, bid=1.0, ask=3.0, iv=0.45)]),
        )

        reading = _read(chain, strike=3000.0)

        assert MatchFlag.WIDE in reading.flags
        assert not reading.usable

    def test_mid_outside_no_arbitrage_bounds_is_no_solve(self) -> None:
        """A put quoted above its strike cannot be any volatility."""
        symbol = occ("SPX", DECEMBER, OptionType.PUT, 3000.0)
        chain = parse_marketdata_chain(
            payload([raw_contract(symbol, bid=4000.0, ask=4010.0, iv=0.0)]),
        )

        reading = _read(chain, strike=3000.0)

        assert MatchFlag.NO_SOLVE in reading.flags
        assert reading.solved_iv is None

    @pytest.mark.parametrize(
        ("graded_at", "stale"),
        [
            # Session 11-16. Thursday's session is released Friday 09:30
            # (3 behind, the limit); Friday's the next Monday (4 behind).
            (datetime(2026, 11, 23, 9, 29, tzinfo=_NEW_YORK), False),
            (datetime(2026, 11, 23, 9, 30, tzinfo=_NEW_YORK), True),
        ],
    )
    def test_stale_quote_past_the_session_limit(
        self,
        snapshot,
        graded_at: datetime,
        stale: bool,
    ) -> None:
        reading = _read(snapshot, now=graded_at)

        assert (MatchFlag.STALE_QUOTE in reading.flags) is stale
        # Feed-only never rejects a value for its age: it is flagged, and
        # the feed alarm says the prices are old.
        assert reading.usable
