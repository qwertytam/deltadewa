"""The spot/vol panel says which expired lots it left out (#590).

Invented book: one live put, and one put that expired ten days ago.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from dash import html

from deltadewa.analysis.cache import ScenarioGridCache
from deltadewa.analysis.stress import build_spot_vol_grid_spec
from deltadewa.app.pages.design.exploration.spot_vol import (
    _render_spot_vol_panel_logic,
)
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.portfolio.core import OptionPortfolio
from tests.book_helpers import FlatVolPortfolio


def _book(*, with_expired: bool) -> OptionPortfolio:
    book = FlatVolPortfolio(
        underlying_quantity=1000.0,
        spot_price=5000.0,
        volatility=0.20,
        risk_free_rate=0.04,
        dividend_yield=0.015,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    book.add_position(
        strike_price=4000.0,
        maturity_date=book.valuation_date + timedelta(days=400),
        quantity=10,
        option_type=OptionType.PUT,
    )
    if with_expired:
        book.add_position(
            strike_price=4500.0,
            maturity_date=book.valuation_date - timedelta(days=10),
            quantity=10,
            option_type=OptionType.PUT,
            reject_expired=False,
        )
    return book


def _texts(node: Any) -> list[str]:
    """Collect every string in a Dash component tree."""
    if isinstance(node, str):
        return [node]
    children = getattr(node, "children", None)
    if children is None:
        return []
    if not isinstance(children, (list, tuple)):
        children = [children]
    return [text for child in children for text in _texts(child)]


def _panel(book: OptionPortfolio, metric: str = "pnl") -> Any:
    return _render_spot_vol_panel_logic(
        portfolio=book,
        cache=ScenarioGridCache(),
        spot_pct=20.0,
        vol_pct=20.0,
        resolution=3.0,
        days_forward=0.0,
        metric=metric,
    )


class TestTheBaselineIsTheLiveBook:
    def test_the_expired_lot_is_not_in_the_baseline(self) -> None:
        live = build_spot_vol_grid_spec(
            _book(with_expired=False),
            spot_shock_pct=0.2,
            vol_shock_pct=0.2,
            grid_resolution=3,
        )
        both = build_spot_vol_grid_spec(
            _book(with_expired=True),
            spot_shock_pct=0.2,
            vol_shock_pct=0.2,
            grid_resolution=3,
        )

        assert both.baseline_value == live.baseline_value


class TestThePanelSaysWhatItLeftOut:
    def test_it_names_the_expired_lot_beside_the_grid(self) -> None:
        text = " ".join(_texts(_panel(_book(with_expired=True))))

        assert "leaves out 1 lot already expired" in text
        assert "as the crash figures do" in text

    def test_it_says_nothing_when_nothing_was_left_out(self) -> None:
        panel = _panel(_book(with_expired=False), metric="vega")

        assert not isinstance(panel, html.Div) or "leaves out" not in " ".join(
            _texts(panel),
        )
