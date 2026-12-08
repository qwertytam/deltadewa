"""A priced book at one flat volatility, for tests of the pricing logic.

The program prices every held lot and every candidate off the fetched chain,
so :class:`~deltadewa.portfolio.core.OptionPortfolio` has no book-wide
volatility. A test of repricing, sizing or grading is not about where a
volatility came from: it wants a book where every number follows from one
stated figure. :class:`FlatVolPortfolio` is that book: a lot added without a
``volatility`` takes the book's, and a candidate is quoted at it too.

The feed path itself (resolver, chain surface, unmeasured candidates) is
tested with real chains in ``tests/feed_fixtures.py``'s users.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

from deltadewa.portfolio.core import OptionPortfolio, OptionPortfolioBase
from deltadewa.portfolio.vol_quote import VolOrigin, VolQuote

if TYPE_CHECKING:
    from deltadewa.constants import OptionType
    from deltadewa.portfolio.position import OptionPosition

#: The close a flat-vol source says it was read from.
SESSION = date(2026, 11, 16)

#: The volatility a book is priced at when a test states none.
DEFAULT_VOL = 0.2


@dataclass(frozen=True)
class FlatVolSource:
    """Every candidate at one volatility."""

    vol: float
    expiries: tuple[date, ...] = ()

    @property
    def session_date(self) -> date:
        """An invented close."""
        return SESSION

    def standard_expiries(self) -> tuple[date, ...]:
        """Return the expiries the test says are listed."""
        return self.expiries

    def vol_for(
        self,
        *,
        strike: float,
        maturity: date,
        option_type: OptionType,
    ) -> VolQuote:
        """Return the one volatility, whatever the contract."""
        del strike, maturity, option_type
        return VolQuote(self.vol, VolOrigin.EXACT)


class _FlatVol:
    """The one volatility every lot and candidate of the book takes."""

    def __init__(
        self,
        *args: Any,
        volatility: float = DEFAULT_VOL,
        **kwargs: Any,
    ) -> None:
        """Build the book and quote every candidate at *volatility*."""
        super().__init__(*args, **kwargs)
        self.flat_volatility = volatility
        self.vol_source = FlatVolSource(volatility)

    def add_position(
        self,
        strike_price: float,
        maturity_date: Any,
        quantity: int,
        *args: Any,
        volatility: float | None = None,
        **kwargs: Any,
    ) -> OptionPosition:
        """Add a lot, priced at the book's volatility unless one is given."""
        return super().add_position(
            strike_price,
            maturity_date,
            quantity,
            *args,
            volatility=(
                self.flat_volatility if volatility is None else volatility
            ),
            **kwargs,
        )


class FlatVolPortfolio(_FlatVol, OptionPortfolio):
    """An ``OptionPortfolio`` whose lots and candidates share a volatility."""


class FlatVolPortfolioBase(_FlatVol, OptionPortfolioBase):
    """The same, on the base class alone (its own tests)."""
