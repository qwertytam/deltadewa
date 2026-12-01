"""Everything a lot carries survives a what-if reprice of the priced book.

A rate or yield change rebuilds each position. All rebuilds go through
:func:`~deltadewa.portfolio.core.rebuilt_position`, so no caller can drop
what another keeps.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from deltadewa.constants import ExerciseStyle, OptionType
from tests.book_helpers import FlatVolPortfolio

_VAL = datetime(2026, 7, 26, tzinfo=UTC)
_EXPIRY = datetime(2027, 6, 18, tzinfo=UTC)


def _book() -> FlatVolPortfolio:
    book = FlatVolPortfolio(
        spot_price=5000.0,
        risk_free_rate=0.04,
        valuation_date=_VAL,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    book.add_position(
        4500.0,
        _EXPIRY,
        7,
        OptionType.PUT,
        volatility=0.27,
        entry_premium=3.5,
        structure_id="s1",
    )
    return book


@pytest.mark.parametrize(
    "change",
    [
        {"risk_free_rate": 0.05},
        # The rebuild runs even when the rate is repeated.
        {"risk_free_rate": 0.04},
        {"dividend_yield": 0.02},
    ],
)
def test_a_reprice_keeps_identity_cost_basis_vol_and_structure(
    change: dict[str, float],
) -> None:
    book = _book()
    before = book.positions[0]

    book.update_market_conditions(**change)

    after = book.positions[0]
    assert after is not before
    assert after.position_id == before.position_id
    assert after.entry_premium == before.entry_premium
    assert after.entry_spot == before.entry_spot
    assert after.entry_date == before.entry_date
    assert after.structure_id == "s1"
    assert after.option.volatility == pytest.approx(0.27)
    assert after.quantity == 7


def test_the_original_position_is_never_mutated() -> None:
    book = _book()
    before = book.positions[0]
    price = before.option.price()

    book.update_market_conditions(risk_free_rate=0.08)

    assert before.option.price() == pytest.approx(price)
    assert book.positions[0].option.price() != pytest.approx(price)
