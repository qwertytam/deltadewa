"""A fed book for tests: a chain dated to the program's own day.

``tests/chain_builders.py`` pins its session to an absolute 2026 date, which
suits the pure chain tests. A test that loads a ``ProgramState`` has a
valuation date from the program clock, so its chain has to be dated to
*that* day or every quote reads as stale, and its contracts have to expire
on the dates the held legs do. Both are derived here from
``tests/clock_helpers.py``, never from the wall clock directly.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from deltadewa.clock import DEFAULT_PROGRAM_TIMEZONE, program_now
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.marketdata import (
    MarketDataUnavailableError,
    Observation,
    Source,
)
from deltadewa.marketdata.chain import ChainSnapshot, is_trading_day
from deltadewa.marketdata.marketdata_chain import parse_marketdata_chain
from deltadewa.persistence import PortfolioSerializer
from deltadewa.portfolio.book_record import (
    BookRecord,
    DividendYield,
    LegRecord,
)
from deltadewa.state import STATE_FILENAME, ProgramState
from tests.chain_builders import (
    DIVIDEND,
    RATE,
    SPOT,
    payload,
    priced_contract,
)
from tests.clock_helpers import days_from_today, program_date
from tests.test_app.freshness_fixtures import GradedProvider

if TYPE_CHECKING:
    from deltadewa.ips_config import IpsConfig
    from deltadewa.marketdata import MarketDataProvider

#: The FRED percent that converts to exactly ``RATE`` continuously.
FRED_PCT = 200.0 * (math.exp(RATE / 2.0) - 1.0)

EXAMPLE_IPS = Path(__file__).parent.parent / "config" / "ips.example.yaml"


def feed_ips(tmp_path: Path, *, feed_down_after_sessions: int = 3) -> Path:
    """Write the example IPS with the feed limit set; return its path."""
    text = EXAMPLE_IPS.read_text()
    old = "  feed_down_after_sessions: 3"
    assert old in text
    text = text.replace(
        old,
        f"  feed_down_after_sessions: {feed_down_after_sessions}",
        1,
    )
    path = tmp_path / "ips.yaml"
    path.write_text(text)
    return path


def session_of(day: datetime) -> date:
    """Return the session a chain taken on the evening of *day* describes.

    *day* itself when the market trades on it, else the last day it did.
    """
    session = day.date()
    while not is_trading_day(session):
        session -= timedelta(days=1)
    return session


def earlier_session_day() -> datetime:
    """Return the nearest program day whose session precedes today's chain's.

    A fixed ``days_from_today(-n)`` is a different session only on some
    weekdays: on a Sunday, two days back and one day back are both Friday's
    session. Walking back until the session really is earlier holds on every
    day of the week.
    """
    today_session = session_of(program_date())
    for back in range(1, 8):
        day = days_from_today(-back)
        if session_of(day) < today_session:
            return day
    msg = "no earlier session within a week"
    raise AssertionError(msg)


def instant_past_the_feed_limit(
    *,
    limit: int = 3,
    now: datetime | None = None,
) -> datetime:
    """Return a later instant at which today's fed chain is past *limit*.

    Counts trading days, not calendar days: a fixed "10 days on" is not
    past a three-session limit when a market holiday falls inside it, which
    failed two tests on some dates and not others (#574).

    ``limit + 3`` trading days on: a session is released at 09:30 on the
    trading day after it, so early on the day returned the newest release is
    two sessions back, and that is still ``limit + 1`` past today's chain.

    Args:
        limit: ``pricing_feed.feed_down_after_sessions``; the default is
            :func:`feed_ips`'s.
        now: The instant to count from, for pinned tests. Defaults to the
            current time.

    Returns:
        The same wall-clock time, that many trading days later.

    """
    later = (now or program_now()).astimezone(DEFAULT_PROGRAM_TIMEZONE)
    sessions = 0
    while sessions < limit + 3:
        later += timedelta(days=1)
        if is_trading_day(later.date()):
            sessions += 1
    return later


def fed_chain(
    expiry: date,
    strikes: tuple[float, ...],
    *,
    spot: float = SPOT,
    program_day: datetime | None = None,
) -> ChainSnapshot:
    """Return a chain dated to the program's day, listing puts on *expiry*.

    Every contract is priced by the engine from the shared smile at
    ``RATE`` and ``DIVIDEND`` as of the chain's own session (a weekend day
    is Friday's), so the IV the resolver solves back at those is the smile.
    """
    day = program_day if program_day is not None else program_date()
    session = session_of(day)
    return parse_marketdata_chain(
        payload(
            [
                priced_contract(
                    "SPX",
                    expiry,
                    OptionType.PUT,
                    strike,
                    spot=spot,
                    rate=RATE,
                    dividend=DIVIDEND,
                    valuation=session,
                )
                for strike in strikes
            ],
            spot=spot,
            session=session,
        ),
    )


@dataclass
class FedProvider(GradedProvider):
    """A provider whose every series reads like the nightly cache.

    ``StaticProvider`` returns ``STATIC`` observations with no timestamps.
    ``GradedProvider`` grades the four market-environment readings at a
    chosen ``source``; this adds the chain, the rate and the index close at
    the same ``source`` with a real as-of and fetch time, so the resolver,
    the ledger and ``/health`` grade them as they would the refresh job's
    cache.

    Attributes:
        index_close: The nightly index close, or ``None`` for none cached.
        fetched_at: When the three feed series were fetched.
        feed_source: The ``Source`` of the three feed series, when it is not
            the same as the market-environment readings' (a chain that went
            stale while VIX did not), else ``None`` for the same one.

    """

    index_close: float | None = None
    feed_source: Source | None = None
    fetched_at: datetime = field(
        default_factory=lambda: program_now(),
    )

    @property
    def _feed_source(self) -> Source:
        return self.feed_source if self.feed_source is not None else self.source

    def get_option_chain(self, underlying: str) -> Observation[ChainSnapshot]:
        """Return the registered chain as a graded observation."""
        snapshot = self.chains.get(underlying)
        if snapshot is None:
            raise MarketDataUnavailableError(f"no chain for {underlying}")
        return Observation(
            value=snapshot,
            source=self._feed_source,
            as_of=snapshot.quoted_at,
            fetched_at=self.fetched_at,
        )

    def get_rate(self, series: str) -> Observation[float]:
        """Return the registered yield as a graded observation."""
        if series not in self.rates:
            raise MarketDataUnavailableError(f"no rate for {series}")
        return Observation(
            value=self.rates[series],
            source=self._feed_source,
            as_of=self.fetched_at,
            fetched_at=self.fetched_at,
        )

    def get_spot(self, symbol: str) -> Observation[float]:
        """Return the index close, if one is registered."""
        if self.index_close is None:
            raise MarketDataUnavailableError(f"no spot for {symbol}")
        return Observation(
            value=self.index_close,
            source=self._feed_source,
            as_of=self.fetched_at,
            fetched_at=self.fetched_at,
        )


#: The held lots the feed tests start from: one put per strike.
STRIKES = (3500.0, 4000.0)


def leg_expiry() -> datetime:
    """Return the held lots' expiry: a year out on the program clock."""
    return days_from_today(365)


def make_provider(
    *,
    with_chain: bool = True,
    feed_source: Source | None = None,
) -> FedProvider:
    """Return a provider whose cache holds a chain listing the held lots."""
    chains = (
        {"SPX": fed_chain(leg_expiry().date(), STRIKES)} if with_chain else {}
    )
    return FedProvider(
        chains=chains,
        rates={"DGS1": FRED_PCT},
        feed_source=feed_source,
    )


def held_lot(strike: float, quantity: int = 10) -> LegRecord:
    """Return a saved European put lot expiring on :func:`leg_expiry`."""
    return LegRecord(
        position_id=f"lot-{strike:g}",
        option_type=OptionType.PUT,
        strike_price=strike,
        maturity_date=leg_expiry(),
        quantity=quantity,
        contract_size=100,
        exercise_style=ExerciseStyle.EUROPEAN,
    )


def book_record(strikes: tuple[float, ...] = STRIKES) -> BookRecord:
    """Return the feed tests' saved book."""
    return BookRecord(
        legs=tuple(held_lot(strike) for strike in strikes),
        underlying_quantity=1000.0,
        dividend_yield=DividendYield(DIVIDEND, confirmed_at=program_now()),
    )


def write_book(tmp_path: Path, record: BookRecord | None = None) -> None:
    """Save *record* (default :func:`book_record`) as the state file."""
    PortfolioSerializer(tmp_path).export_to_json(
        book_record() if record is None else record,
        filename=STATE_FILENAME,
    )


def load_state(
    tmp_path: Path,
    ips: Path,
    provider: MarketDataProvider | None,
) -> ProgramState:
    """Load the saved book in ``tmp_path`` through *provider* (or none)."""

    def factory(_ips: IpsConfig | None) -> MarketDataProvider:
        assert provider is not None
        return provider

    return ProgramState.load(
        tmp_path,
        ips_path=ips,
        default_exercise_style=ExerciseStyle.EUROPEAN,
        examples_dir=tmp_path / "none",
        market_data=factory if provider is not None else None,
    )
