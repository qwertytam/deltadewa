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
from deltadewa.analysis.roll_status import roll_target_vol
from deltadewa.analysis.strike_ladder import (
    build_candidate_grid,
    strike_for_delta,
)
from deltadewa.analysis.vol_source import ChainVolSource
from deltadewa.app import format as fmt
from deltadewa.app.pages.design.planning import ladder as grid_panel
from deltadewa.app.pages.design.planning import ladder_composer, sizing
from deltadewa.constants import OptionType
from deltadewa.ips_config import ChainSource, IpsPricingFeed
from deltadewa.marketdata.marketdata_chain import parse_marketdata_chain
from deltadewa.portfolio.core import OptionPortfolio
from deltadewa.portfolio.vol_quote import BeyondChainError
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
            adopt=("volatility",),
            rate_series="DGS1",
            chain_source=ChainSource.MARKETDATA,
            max_quote_age_sessions=3,
            max_spread_pct=25.0,
            override_warn_vol_points=2.0,
        ),
        now=program_date() + timedelta(hours=21),
        book_vol=book.volatility,
    )


def _book(*, fed: bool = True) -> OptionPortfolio:
    book = _portfolio()
    book.update_market_conditions(spot_price=SPOT)
    if fed:
        book.vol_source = _chain_source(book)
    return book


def _sizing_text(book: OptionPortfolio, years: float, **kwargs: float) -> str:
    return _collect_text(
        sizing._render_sizing_panel_logic(
            portfolio=book,
            ips_config=_ips(),
            pct_otm=20.0,
            maturity_years=years,
            vol_override=kwargs.get("vol_override"),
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

        assert ["UNMEASURED" in text for text in texts] == [unmeasured] * 3

    def test_in_the_same_words(self) -> None:
        book = _book()
        sentence = fmt.unmeasured_candidate(_reason(book, _PAST))

        assert f"last listed expiry, {_last_listed()}," in sentence
        assert "Unmeasured, not breaching." in sentence
        assert sentence in _grid_text(book, f"{_PAST}")
        assert sentence in _sizing_text(book, _PAST)
        assert sentence in _composer_text(book, f"20@{_PAST}:100")


class TestNothingIsPricedOnTheTypedVolatility:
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

        assert "This ladder is UNMEASURED: 1 of its 2 rung(s)" in text
        assert "Not sized: the ladder is unmeasured." in text
        for absent in ("Scorecard", "Crash gain by depth", "annual carry"):
            assert absent not in text

    def test_a_ladder_inside_the_chain_is_sized_and_graded(self) -> None:
        text = _composer_text(_book(), f"20@{_INSIDE}:100")

        assert "Scorecard" in text


class TestWhatStaysAsItWas:
    def test_a_volatility_you_type_is_a_what_if_and_is_priced(self) -> None:
        text = _sizing_text(_book(), _PAST, vol_override=0.25)

        assert "contracts needed" in text
        assert "UNMEASURED" not in text

    def test_with_no_fetched_chain_candidates_use_the_books_volatility(
        self,
    ) -> None:
        book = _book(fed=False)

        assert "UNMEASURED" not in _grid_text(book, f"{_PAST}")
        assert "contracts needed" in _sizing_text(book, _PAST)

    def test_a_roll_past_the_chain_prices_on_the_held_legs_volatility(
        self,
    ) -> None:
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

        assert roll_target_vol(book, held, 3900.0) == pytest.approx(0.31)
        # The delta-based target is solved the same way, not on the book's.
        target = _delta_target(
            book,
            held,
            target_delta=0.10,
            days_to_maturity=days,
        )
        assert target == pytest.approx(
            strike_for_delta(
                book,
                target_delta=0.10,
                maturity_years=days / 365,
                vol=0.31,
            ),
        )
        with pytest.raises(BeyondChainError):
            strike_for_delta(book, target_delta=0.10, maturity_years=_PAST)
