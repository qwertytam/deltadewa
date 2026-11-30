"""Read listed contracts off a chain snapshot, with the IV our engine solves.

One function, :func:`read_contract`, answers "what does the chain say about
this contract, and is it safe to price from?": the matched symbol, the
close quote, the vendor's IV beside the IV solved from the mid at **the
caller's own rate and dividend yield** (``analysis.implied_vol``), and the
reasons the quote may be unusable. The resolver, the candidate surface and
the Market data panel all read through it, so they cannot disagree about
which contract a leg is or whether its quote is good.

The IV is solved at the snapshot's own index level and session date, and
nothing it returns is written anywhere.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.implied_vol import solve_implied_vol
from deltadewa.marketdata.chain import MatchFlag
from deltadewa.marketdata.releases import chain_sessions_behind

if TYPE_CHECKING:
    from datetime import date, datetime

    from deltadewa.constants import OptionType
    from deltadewa.marketdata.chain import ChainQuote, ChainSnapshot

__all__ = [
    "ChainReading",
    "read_contract",
]

#: Flags that do not make a quote unusable. ``AMBIGUOUS_ROOT``: the match is
#: still the right contract, and ``SPX`` was preferred. ``STALE_QUOTE``: an
#: old close is still the last good price (9c.3); it is used, and the age is
#: stated wherever it is.
_BENIGN_FLAGS: Final[frozenset[MatchFlag]] = frozenset(
    {MatchFlag.AMBIGUOUS_ROOT, MatchFlag.STALE_QUOTE},
)


@dataclass(frozen=True)
class ChainReading:
    """What the chain says about one contract.

    Attributes:
        label: A caller-supplied name (a leg ordinal, a rung).
        quote: The matched contract, or ``None`` when it is not listed.
        solved_iv: The IV solved from the mid at the caller's r and q, as a
            fraction, or ``None`` when there is no two-sided quote or the
            mid is outside the no-arbitrage bounds.
        flags: Everything wrong with the reading.
        session_date: The trading session the quote belongs to.
        quoted_at: When the vendor generated the payload (aware UTC).

    """

    label: str
    quote: ChainQuote | None
    solved_iv: float | None
    flags: frozenset[MatchFlag]
    session_date: date
    quoted_at: datetime

    @property
    def usable(self) -> bool:
        """Whether a price could be built from this reading."""
        return (
            self.quote is not None
            and self.solved_iv is not None
            and not (self.flags - _BENIGN_FLAGS)
        )


def read_contract(  # pylint: disable=too-many-arguments
    snapshot: ChainSnapshot,
    *,
    label: str,
    expiry: date,
    option_type: OptionType,
    strike: float,
    risk_free_rate: float,
    dividend_yield: float,
    max_spread_pct: float,
    max_quote_age_sessions: int,
    now: datetime,
) -> ChainReading:
    """Match one contract and solve its IV at the caller's r and q.

    Args:
        snapshot: The parsed chain.
        label: A name for the reading (a leg ordinal, a rung).
        expiry: The contract's expiry date.
        option_type: Call or put.
        strike: The strike in index points.
        risk_free_rate: Continuously compounded rate, as a fraction.
        dividend_yield: Continuous dividend yield, as a fraction.
        max_spread_pct: Spread above which the quote is ``WIDE``.
        max_quote_age_sessions: How many releasable sessions behind the
            snapshot may be before every reading is ``STALE_QUOTE``.
        now: The instant the quote's age is graded at (aware): the one the
            process resolved its prices at.

    Returns:
        The reading. The IV is solved only from a two-sided, uncrossed
        quote: a mid built from a missing bid or ask, or from a bid above
        the ask, is not a price.

    """
    match = snapshot.match(
        expiry=expiry,
        option_type=option_type,
        strike=strike,
        max_spread_pct=max_spread_pct,
    )
    flags = set(match.flags)
    behind = chain_sessions_behind(snapshot.session_date, now=now)
    if behind > max_quote_age_sessions:
        flags.add(MatchFlag.STALE_QUOTE)
    solved: float | None = None
    quote = match.quote
    if (
        quote is not None
        and MatchFlag.ZERO_BID not in flags
        and MatchFlag.NO_ASK not in flags
        and MatchFlag.CROSSED not in flags
    ):
        solved = solve_implied_vol(
            price=quote.mid,
            strike=quote.strike,
            expiry=quote.expiry,
            option_type=quote.option_type,
            spot=snapshot.spot,
            risk_free_rate=risk_free_rate,
            dividend_yield=dividend_yield,
            valuation_date=snapshot.session_date,
        )
        if solved is None:
            flags.add(MatchFlag.NO_SOLVE)
    return ChainReading(
        label=label,
        quote=quote,
        solved_iv=solved,
        flags=frozenset(flags),
        session_date=snapshot.session_date,
        quoted_at=snapshot.quoted_at,
    )
