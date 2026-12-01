"""Grade each held leg's chain quote: Part X #12 as a checklist (8c, 9c.3).

Part X #12 Liquidity Risk needs per-strike bid/ask and open interest. The
nightly option-chain fetch gives both for every held contract, so this
module grades the quote the book is priced from; there is no hand-entered
quote.

- **Thresholds are IPS policy** (``ips_config.IpsLiquidity``). The handbook
  names wide spreads and low open interest as warning signs but gives no
  number, so there are no defaults here: with no ``liquidity:`` section
  every quote is shown ``UNGRADED``.
- **A quote is dated.** It is the close of the session it belongs to, and the
  Market data panel states that session beside it.
- **It never moves the feed alarm.** A wide spread says nothing about how old
  the prices are.

What the feed cannot see stays unmeasured: depth behind the quote, and a
spread that widens in a stress.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from datetime import date

    from deltadewa.analysis.chain_quotes import ChainReading
    from deltadewa.ips_config import IpsLiquidity

__all__ = [
    "OpenInterestGrade",
    "QuotedLiquidity",
    "SpreadGrade",
    "grade_open_interest",
    "grade_spread",
    "held_share_of_oi_pct",
    "quoted_liquidity",
]


class SpreadGrade(StrEnum):
    """How a quoted spread compares with ``spread_warn_pct``."""

    OK = "OK"
    """At or inside the IPS spread threshold."""
    WIDE = "WIDE"
    """Wider than the IPS spread threshold."""
    UNGRADED = "UNGRADED"
    """No policy to grade against, or no two-sided quote to grade."""


class OpenInterestGrade(StrEnum):
    """How quoted open interest compares with ``open_interest_min``."""

    OK = "OK"
    """At or above the IPS minimum."""
    THIN = "THIN"
    """Below the IPS minimum."""
    UNGRADED = "UNGRADED"
    """No minimum set, or the quote carries no open interest."""


# Binary-float noise on a percent, far below any quote's precision.
_FLOAT_TOLERANCE_PCT: Final = 1e-9


@dataclass(frozen=True)
class QuotedLiquidity:
    """What one contract's close quote says about trading it.

    Attributes:
        bid: Per-share bid (``0.0`` for none: the strongest warning).
        ask: Per-share ask (``0.0`` for none).
        open_interest: Contracts, or ``None``.
        volume: Contracts traded that session, or ``None``.
        session: The session the quote closed.

    """

    bid: float
    ask: float
    open_interest: int | None
    volume: int | None
    session: date

    @property
    def mid(self) -> float:
        """Midpoint of bid and ask."""
        return (self.bid + self.ask) / 2.0

    @property
    def spread_pct(self) -> float | None:
        """``(ask - bid) / mid`` in percent, or ``None`` with no market.

        A no-bid quote reads ``200.0``: honestly as wide as a spread can be.
        No ask, or a bid above the ask, is no market to measure.
        """
        if self.ask <= 0.0 or self.ask < self.bid:
            return None
        return (self.ask - self.bid) / self.mid * 100.0


def quoted_liquidity(reading: ChainReading | None) -> QuotedLiquidity | None:
    """Return the liquidity a chain reading shows, or ``None``.

    Args:
        reading: One held leg's reading, or ``None``.

    Returns:
        The quote's bid, ask, open interest and volume, or ``None`` when
        the contract was not listed.

    """
    if reading is None or reading.quote is None:
        return None
    quote = reading.quote
    return QuotedLiquidity(
        bid=quote.bid,
        ask=quote.ask,
        open_interest=quote.open_interest,
        volume=quote.volume,
        session=reading.session_date,
    )


def grade_spread(
    quote: QuotedLiquidity,
    policy: IpsLiquidity | None,
) -> SpreadGrade:
    """Grade a quoted spread against ``liquidity.spread_warn_pct``."""
    spread = quote.spread_pct
    if policy is None or spread is None:
        return SpreadGrade.UNGRADED
    # Tolerance, not policy: a cent-quoted spread exactly at the threshold
    # (1.90/2.10 vs 10%) computes as 10.000000000000009 in binary float
    # and must not grade WIDE on rounding noise.
    if spread > policy.spread_warn_pct + _FLOAT_TOLERANCE_PCT:
        return SpreadGrade.WIDE
    return SpreadGrade.OK


def grade_open_interest(
    quote: QuotedLiquidity,
    policy: IpsLiquidity | None,
) -> OpenInterestGrade:
    """Grade open interest against ``liquidity.open_interest_min``."""
    if (
        policy is None
        or policy.open_interest_min is None
        or quote.open_interest is None
    ):
        return OpenInterestGrade.UNGRADED
    if quote.open_interest < policy.open_interest_min:
        return OpenInterestGrade.THIN
    return OpenInterestGrade.OK


def held_share_of_oi_pct(
    quantity: int,
    quote: QuotedLiquidity,
) -> float | None:
    """Return the held contracts as a percent of open interest, or ``None``.

    Context only, and ungraded: the handbook gives no threshold.
    """
    if not quote.open_interest:
        return None
    return abs(quantity) / quote.open_interest * 100.0
