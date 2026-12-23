"""Build the priced book from the saved record and a resolution (9c.3).

The saved :class:`~deltadewa.portfolio.book_record.BookRecord` holds no
market input. The priced :class:`~deltadewa.portfolio.core.OptionPortfolio`
every page, the digest and the history read is built here, from the record
and what :mod:`deltadewa.analysis.pricing_resolution` chose, and is never
saved.

A lot no price could be found for is **left out** of the priced book and
listed on :attr:`~deltadewa.portfolio.core.OptionPortfolio.unpriced_legs`:
it is never priced on a stand-in number. With no spot or no rate there is no
priced book at all.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from deltadewa.analysis.pricing_resolution import InputOrigin
from deltadewa.formatters.values import plural_phrase
from deltadewa.portfolio.core import OptionPortfolio

if TYPE_CHECKING:
    from datetime import datetime

    from deltadewa.analysis.pricing_resolution import ResolvedInputs
    from deltadewa.constants import ExerciseStyle
    from deltadewa.portfolio.book_record import BookRecord

__all__ = ["lots_not_priced", "price_book"]


def lots_not_priced(count: int) -> str:
    """Say how many lots nothing prices: the one wording every surface uses."""
    return plural_phrase(
        count,
        "{count} lot is not priced",
        "{count} lots are not priced",
    )


def price_book(
    record: BookRecord,
    resolved: ResolvedInputs,
    *,
    valuation_date: datetime,
    default_exercise_style: ExerciseStyle | None = None,
) -> OptionPortfolio | None:
    """Price *record* on *resolved*.

    Args:
        record: The saved book. Not changed.
        resolved: What the resolver chose.
        valuation_date: The program date the book is priced on.
        default_exercise_style: The priced book's default for a lot added
            to it later (a what-if), normally the IPS style.

    Returns:
        The priced book, or ``None`` when nothing prices it.

    """
    spot = resolved.spot
    rate = resolved.risk_free_rate
    if spot is None or rate is None or spot.value is None or rate.value is None:
        return None
    portfolio = OptionPortfolio(
        underlying_quantity=record.underlying_quantity,
        spot_price=spot.value,
        risk_free_rate=rate.value,
        dividend_yield=resolved.dividend_yield,
        valuation_date=valuation_date,
        symbol=record.symbol,
        default_exercise_style=default_exercise_style,
        contract_size=record.contract_size,
    )
    unpriced = []
    for leg in record.legs:
        value = resolved.legs.get(leg.position_id)
        if (
            value is None
            or value.value is None
            or value.origin is InputOrigin.UNMEASURED
        ):
            unpriced.append(leg)
            continue
        position = portfolio.add_position(
            strike_price=leg.strike_price,
            maturity_date=leg.maturity_date,
            quantity=leg.quantity,
            option_type=leg.option_type,
            contract_size=leg.contract_size,
            volatility=value.value,
            exercise_style=leg.exercise_style,
            structure_id=leg.structure_id,
            position_id=leg.position_id,
            # A held lot may legitimately have expired since it was opened.
            reject_expired=False,
        )
        # Set after adding, so a lot recorded without entry data keeps
        # none rather than taking today's spot and date.
        position.entry_spot = leg.entry_spot
        position.entry_date = leg.entry_date
        position.entry_premium = leg.entry_premium
    portfolio.unpriced_legs = tuple(unpriced)
    portfolio.leg_origins = {
        position_id: value.origin
        for position_id, value in resolved.legs.items()
    }
    return portfolio
