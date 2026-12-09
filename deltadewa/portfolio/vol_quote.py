"""The volatility a *candidate* option is priced at, and where it came from.

A held option carries its own IV. A candidate (a strike the book does not
hold yet: the strike grid, the sizing workbench, the ladder composer, the
cost of a roll) is read off the fetched chain's own smile, and a reader must
be told how: an IV read at a listed contract is not an IV interpolated
between two. Where the chain cannot say, the candidate is **unmeasured**
(9c.3): there is no typed volatility to fall back on.

This module is only the vocabulary, with no pricing in it, so the portfolio
layer can carry a source without importing the analysis layer above it
(``deltadewa.analysis.vol_source`` is the chain-backed implementation).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from deltadewa.formatters.values import format_date, format_strike

if TYPE_CHECKING:
    from datetime import date

    from deltadewa.constants import OptionType

__all__ = [
    "BeyondChainError",
    "ChainGapError",
    "NoSurfaceError",
    "UnmeasuredVolError",
    "VolOrigin",
    "VolQuote",
    "VolSource",
]


class UnmeasuredVolError(ValueError):
    """There is no market volatility for a candidate, so it is unmeasured.

    A surface that shows candidates says so and prints no figure for it. An
    exception, not a flag on a quote, so that no caller can price such a
    candidate by forgetting to look.
    """


class NoSurfaceError(UnmeasuredVolError):
    """No option chain is cached to read any candidate's volatility from."""

    def __init__(self) -> None:
        """Say that there is no chain."""
        super().__init__(
            "there is no option chain to read a volatility from, so this "
            "candidate is not priced",
        )


class ChainGapError(UnmeasuredVolError):
    """The chain lists nothing usable near enough to price this candidate.

    A strike beyond the listed ones, an expiry before the first, or a
    neighbour with no usable quote. Nothing is extrapolated.
    """

    def __init__(self, strike: float, maturity: date) -> None:
        """Say which candidate the chain cannot price."""
        super().__init__(
            "the chain has no usable quotes to price a "
            f"{format_strike(strike)} strike "
            f"expiring {format_date(maturity)}, so this candidate is not "
            "priced",
        )


class BeyondChainError(UnmeasuredVolError):
    """A candidate expires after the chain's last listed expiry (#521).

    There is nothing on the market to read its volatility from. The
    candidate is **unmeasured** (:class:`UnmeasuredVolError`).

    Attributes:
        maturity: The candidate's expiry.
        last_listed: The chain's last listed expiry.

    """

    def __init__(self, maturity: date, last_listed: date) -> None:
        """Say which expiry is past which."""
        super().__init__(
            f"the expiry {format_date(maturity)} is past the chain's last "
            "listed expiry, "
            f"{last_listed}, so there is no market volatility to price it on",
        )
        self.maturity = maturity
        self.last_listed = last_listed


class VolOrigin(StrEnum):
    """How a candidate's volatility was decided."""

    EXACT = "EXACT"
    """The listed contract's own IV."""
    BETWEEN_STRIKES = "BETWEEN_STRIKES"
    """Interpolated linearly in strike between two listed contracts."""
    BETWEEN_EXPIRIES = "BETWEEN_EXPIRIES"
    """Interpolated in total variance between two listed expiries."""


@dataclass(frozen=True)
class VolQuote:
    """A candidate's volatility and where it came from.

    Attributes:
        vol: The implied volatility as a fraction.
        origin: How it was decided.

    """

    vol: float
    origin: VolOrigin


class VolSource(Protocol):
    """Anything that can say what volatility a candidate option trades at."""

    @property
    def session_date(self) -> date:
        """The close the volatilities were read from."""
        ...

    def standard_expiries(self) -> tuple[date, ...]:
        """Return the standard monthly expiries listed, ascending."""
        ...

    def vol_for(
        self,
        *,
        strike: float,
        maturity: date,
        option_type: OptionType,
    ) -> VolQuote:
        """Return the volatility for a candidate contract.

        Raises:
            UnmeasuredVolError: The source cannot price the candidate.

        """
        ...
