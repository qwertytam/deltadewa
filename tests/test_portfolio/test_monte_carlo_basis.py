"""What the Monte Carlo paths diffuse at when no volatility is given (A5).

There is no book-wide volatility any more. The engine asks the candidate
surface for the at-the-money volatility at the simulation horizon, and says
unmeasured when there is no surface. The ``/design`` panel's labelled VIX
stand-in is passed in by the panel, and is tested with it
(``tests/test_app/test_candidate_vol_panels.py``).
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.portfolio.core import OptionPortfolio
from deltadewa.portfolio.vol_quote import (
    UnmeasuredVolError,
    VolOrigin,
    VolQuote,
)
from tests.clock_helpers import days_from_today

_SPOT = 100.0
_HORIZON_DAYS = 90
_ATM_VOL = 0.31
_PATHS = 500


class _Recorder:
    """A surface that notes what it is asked for."""

    def __init__(self) -> None:
        self.asked: list[tuple[float, date, OptionType]] = []

    def vol_for(
        self,
        *,
        strike: float,
        maturity: date,
        option_type: OptionType,
    ) -> VolQuote:
        self.asked.append((strike, maturity, option_type))
        return VolQuote(_ATM_VOL, VolOrigin.EXACT)


def _book() -> OptionPortfolio:
    book = OptionPortfolio(
        spot_price=_SPOT,
        risk_free_rate=0.04,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    book.add_position(
        strike_price=90.0,
        maturity_date=days_from_today(365),
        quantity=10,
        option_type=OptionType.PUT,
        volatility=0.22,
    )
    return book


def _simulate(book: OptionPortfolio, **kwargs: object) -> dict:
    return book.run_monte_carlo_simulation(
        num_simulations=_PATHS,
        days_to_expiry=_HORIZON_DAYS,
        random_seed=7,
        persist_cache=False,
        **kwargs,  # type: ignore[arg-type]
    )


def test_it_asks_for_the_at_the_money_volatility_at_the_horizon() -> None:
    book = _book()
    surface = _Recorder()
    book.vol_source = surface

    _simulate(book)

    ((strike, maturity, _),) = surface.asked
    assert strike == pytest.approx(_SPOT)
    expected = book.valuation_date + timedelta(days=_HORIZON_DAYS)
    assert maturity == expected.date()


def test_the_paths_diffuse_at_that_volatility() -> None:
    book = _book()
    book.vol_source = _Recorder()

    from_surface = _simulate(book)
    stated = _simulate(book, volatility=_ATM_VOL)
    other = _simulate(book, volatility=_ATM_VOL * 2)

    assert from_surface["expected_pnl"] == pytest.approx(
        stated["expected_pnl"],
    )
    assert from_surface["var_95"] == pytest.approx(stated["var_95"])
    assert from_surface["var_95"] != pytest.approx(other["var_95"])


def test_a_stated_volatility_does_not_consult_the_surface() -> None:
    """The panel's labelled stand-in is used as given."""
    book = _book()
    surface = _Recorder()
    book.vol_source = surface

    _simulate(book, volatility=0.18)

    assert surface.asked == []


def test_with_no_surface_it_is_unmeasured_not_defaulted() -> None:
    book = _book()
    book.vol_source = None

    with pytest.raises(UnmeasuredVolError):
        _simulate(book)
