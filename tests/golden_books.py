"""The example books priced at their stated reference market figures.

An example book under ``examples/portfolios/`` carries no market input: the
program prices a book on the feed. The golden figures in
``docs/repricing-methodology.md`` §4 and the canonical SPX example are
stated at fixed reference inputs, which live here, beside the tests that
assert the figures. These are invented, illustrative books and figures.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from deltadewa.constants import ExerciseStyle
from deltadewa.persistence import PortfolioSerializer
from tests.book_helpers import FlatVolPortfolio

if TYPE_CHECKING:
    from datetime import datetime

EXAMPLES_DIR = Path(__file__).parent.parent / "examples" / "portfolios"


@dataclass(frozen=True)
class ReferenceMarket:
    """The market inputs a golden book's figures are stated at.

    Attributes:
        spot: The index level.
        risk_free_rate: The continuous rate.
        volatility: The at-the-money volatility, which candidates take.
        leg_volatilities: Each lot's IV, in the file's order.

    """

    spot: float
    risk_free_rate: float
    volatility: float
    leg_volatilities: tuple[float, ...]


REFERENCE_MARKETS: dict[str, ReferenceMarket] = {
    "spx_protective_put": ReferenceMarket(5800.0, 0.04, 0.17, (0.19, 0.22)),
    "spx_tail_20m": ReferenceMarket(6600.0, 0.045, 0.20, (0.20, 0.20, 0.20)),
}


def load_example(
    name: str,
    *,
    valuation_date: datetime | None = None,
) -> FlatVolPortfolio:
    """Load ``examples/portfolios/<name>.yaml`` priced at its reference inputs.

    Args:
        name: The file's stem, one of :data:`REFERENCE_MARKETS`.
        valuation_date: Anchors relative maturities and prices the book.
            ``None`` is the program's trading date.

    Returns:
        The priced book.

    """
    market = REFERENCE_MARKETS[name]
    record = PortfolioSerializer(Path()).import_from_yaml(
        EXAMPLES_DIR / f"{name}.yaml",
        default_exercise_style=ExerciseStyle.EUROPEAN,
        valuation_date=valuation_date,
    )["record"]
    book = FlatVolPortfolio(
        underlying_quantity=record.underlying_quantity,
        spot_price=market.spot,
        risk_free_rate=market.risk_free_rate,
        dividend_yield=record.dividend_yield.value,
        valuation_date=valuation_date,
        symbol=record.symbol,
        contract_size=record.contract_size,
        default_exercise_style=ExerciseStyle.EUROPEAN,
        volatility=market.volatility,
    )
    for leg, volatility in zip(
        record.legs,
        market.leg_volatilities,
        strict=True,
    ):
        book.add_position(
            leg.strike_price,
            leg.maturity_date,
            leg.quantity,
            leg.option_type,
            leg.contract_size,
            volatility=volatility,
            exercise_style=leg.exercise_style,
            entry_spot=leg.entry_spot,
            entry_date=leg.entry_date,
            entry_premium=leg.entry_premium,
            structure_id=leg.structure_id,
            reject_expired=False,
        )
    return book
