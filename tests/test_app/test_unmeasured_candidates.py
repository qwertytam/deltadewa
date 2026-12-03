"""Candidates past the chain's last expiry are unmeasured everywhere (#521).

An invented chain and an invented book. The chain is built around today:
its listed expiries are 200 and 600 days out, so which side of the last one
a tenor falls on is the same on any day. (The valuation date is not pinned,
because a candidate is priced as of the program's own day.)
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from deltadewa.analysis.roll_planner import _delta_target
from deltadewa.analysis.roll_status import roll_cost_gap, roll_target_vol
from deltadewa.analysis.strike_ladder import (
    build_candidate_grid,
    strike_for_delta,
)
from deltadewa.analysis.vol_source import ChainVolSource
from deltadewa.app import format as fmt
from deltadewa.app.pages.design.planning import ladder as grid_panel
from deltadewa.app.pages.design.planning import ladder_composer, sizing
from deltadewa.constants import OptionType
from deltadewa.ips_config import IpsPricingFeed
from deltadewa.marketdata.marketdata_chain import parse_marketdata_chain
from deltadewa.portfolio.core import OptionPortfolio
from deltadewa.portfolio.vol_quote import BeyondChainError, ChainGapError
from tests.chain_builders import (
    DIVIDEND,
    RATE,
    SPOT,
    payload,
    priced_contract,
)
from tests.clock_helpers import days_from_today, program_date
from tests.feed_fixtures import session_of
from tests.test_analysis.test_convexity_agreement import _ips, _portfolio
from tests.test_app.test_design import _collect_text

#: Years out: between the chain's two expiries, and past its last one.
_INSIDE = 0.6
_PAST = 6.0
_LISTED_DAYS = (200, 600)


def _last_listed() -> date:
    return days_from_today(_LISTED_DAYS[-1]).date()


def _chain_source(book: OptionPortfolio) -> ChainVolSource:
    session = session_of(program_date())
    contracts = [
        priced_contract(
            "SPX",
            days_from_today(days).date(),
            OptionType.PUT,
            float(strike),
            valuation=session,
        )
        for days in _LISTED_DAYS
        for strike in range(2500, 5101, 100)
    ]
    return ChainVolSource(
        parse_marketdata_chain(payload(contracts, session=session)),
        risk_free_rate=RATE,
        dividend_yield=DIVIDEND,
        feed=IpsPricingFeed(
            rate_series="DGS1",
            feed_down_after_sessions=3,
            max_spread_pct=25.0,
            override_warn_vol_points=2.0,
        ),
        now=program_date() + timedelta(hours=21),
    )


def _book(*, fed: bool = True) -> OptionPortfolio:
    book = _portfolio()
    book.update_market_conditions(spot_price=SPOT)
    book.vol_source = _chain_source(book) if fed else None
    return book


def _sizing_text(book: OptionPortfolio, years: float) -> str:
    return _collect_text(
        sizing._render_sizing_panel_logic(
            portfolio=book,
            ips_config=_ips(),
            pct_otm=20.0,
            maturity_years=years,
        ),
    )


def _composer_text(book: OptionPortfolio, rungs: str) -> str:
    return _collect_text(
        ladder_composer._render_composer_logic(
            portfolio=book,
            ips_config=_ips(),
            rungs_raw=rungs,
        ),
    )


def _grid_text(book: OptionPortfolio, maturities: str) -> str:
    return _collect_text(
        grid_panel._render_ladder_panel_logic(
            portfolio=book,
            ips_config=_ips(),
            target_deltas_raw="0.10",
            maturities_years_raw=maturities,
        ),
    )


def _reason(book: OptionPortfolio, years: float) -> str:
    grid = build_candidate_grid(
        book,
        _ips(),
        target_deltas=[0.10],
        maturities_years=[years],
    )
    (cell,) = grid.unmeasured
    return cell.reason


class TestTheThreeCandidateSurfacesAgree:
    @pytest.mark.parametrize(
        ("years", "unmeasured"),
        [(_INSIDE, False), (_PAST, True)],
        ids=["inside-the-chain", "past-the-chain"],
    )
    def test_on_which_candidates_are_unmeasured(
        self,
        years: float,
        unmeasured: bool,
    ) -> None:
        book = _book()
        texts = (
            _grid_text(book, f"{years}"),
            _sizing_text(book, years),
            _composer_text(book, f"20@{years}:100"),
        )

        assert ["Not measured:" in text for text in texts] == [unmeasured] * 3

    def test_in_the_same_words(self) -> None:
        book = _book()
        sentence = fmt.unmeasured_candidate(_reason(book, _PAST))

        assert f"last listed expiry, {_last_listed()}," in sentence
        assert "Unmeasured, not breaching." in sentence
        assert sentence in _grid_text(book, f"{_PAST}")
        assert sentence in _sizing_text(book, _PAST)
        assert sentence in _composer_text(book, f"20@{_PAST}:100")


class TestNothingIsPricedOffTheChain:
    def test_the_grid_keeps_the_measured_cells_and_names_the_others(
        self,
    ) -> None:
        grid = build_candidate_grid(
            _book(),
            _ips(),
            target_deltas=[0.10],
            maturities_years=[_INSIDE, _PAST],
        )

        assert [cell.maturity_years for cell in grid.cells] == [_INSIDE]
        assert [cell.maturity_years for cell in grid.unmeasured] == [_PAST]
        assert grid.unsolvable == []

    def test_the_sizing_panel_gives_no_count_carry_or_verdict(self) -> None:
        text = _sizing_text(_book(), _PAST)

        assert "must recover" in text
        for absent in ("contracts needed", "Achieved convexity", "budget"):
            assert absent not in text

    def test_one_unmeasured_rung_leaves_the_ladder_without_totals(
        self,
    ) -> None:
        text = _composer_text(_book(), f"20@{_INSIDE}:50, 30@{_PAST}:50")

        assert "This ladder is not measured: 1 of its 2 rung(s)" in text
        assert "Not sized: the ladder is unmeasured." in text
        for absent in ("Scorecard", "Crash gain by depth", "annual carry"):
            assert absent not in text

    def test_a_ladder_inside_the_chain_is_sized_and_graded(self) -> None:
        text = _composer_text(_book(), f"20@{_INSIDE}:100")

        assert "Scorecard" in text


class TestWhatStaysAsItWas:
    def test_with_no_chain_every_candidate_is_unmeasured(self) -> None:
        """9c.3: there is no typed volatility to price one on."""
        book = _book(fed=False)

        for text in (
            _grid_text(book, f"{_INSIDE}"),
            _sizing_text(book, _INSIDE),
            _composer_text(book, f"20@{_INSIDE}:100"),
        ):
            assert "Not measured:" in text
            assert "no option chain" in text

    def test_a_roll_past_the_chain_is_unmeasured_too(self) -> None:
        """Neither its cost nor a delta-based target has a stand-in."""
        book = _book()
        days = round(_PAST * 365)
        book.add_position(
            strike_price=4000.0,
            maturity_date=days_from_today(days),
            quantity=1,
            option_type=OptionType.PUT,
            volatility=0.31,
        )
        held = book.positions[0]

        with pytest.raises(BeyondChainError) as raised:
            roll_target_vol(book, held, 3900.0)
        assert "past the chain's last" in roll_cost_gap(raised.value)
        assert (
            _delta_target(book, target_delta=0.10, days_to_maturity=days)
            is None
        )
        with pytest.raises(BeyondChainError):
            strike_for_delta(book, target_delta=0.10, maturity_years=_PAST)


class TestARollCostWithNoMarketVolatility:
    """Both roll panels say why, in the cell the cost would be in."""

    @pytest.mark.parametrize(
        ("cost", "gap", "shown"),
        [
            (1234.0, None, "+$1,234"),
            (None, "there is no option chain", "not measured: there is no"),
            (None, None, "n/a"),
        ],
    )
    def test_the_cell(
        self,
        cost: float | None,
        gap: str | None,
        shown: str,
    ) -> None:
        text = fmt.roll_cost(cost, gap, show=fmt.signed_currency)

        assert text.startswith(shown)


class TestTheDeltaSolveStaysInsideTheChain:
    """The solver's bracket reaches 40% of spot; a chain often does not.

    The chain here lists strikes from 2,500 (50% of spot) up.
    """

    def test_a_target_inside_the_chain_is_solved(self) -> None:
        book = _book()

        strike = strike_for_delta(
            book,
            target_delta=0.10,
            maturity_years=_INSIDE,
        )

        assert strike is not None
        assert 2500.0 < strike < SPOT

    def test_a_target_beyond_the_chain_is_unmeasured_not_unsolvable(
        self,
    ) -> None:
        with pytest.raises(ChainGapError):
            strike_for_delta(
                _book(),
                target_delta=1e-6,
                maturity_years=_INSIDE,
            )
