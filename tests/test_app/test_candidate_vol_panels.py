"""The planning panels say what their candidates were priced on (9b, D3).

Each candidate is read off the fetched chain's smile at its own strike and
expiry, and the panel says how each was read. Without a chain a candidate is
unmeasured (``test_unmeasured_candidates.py``); only the Monte Carlo has a
labelled stand-in.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import NoReturn

import pytest

from deltadewa.analysis.ladder import (
    LadderSource,
    ProposedLadder,
    RungSpec,
    size_ladder,
)
from deltadewa.analysis.sizing import size_hedge
from deltadewa.analysis.strike_ladder import build_candidate_grid
from deltadewa.app.pages.design.exploration import monte_carlo
from deltadewa.app.pages.design.planning import (
    ladder,
    ladder_composer,
    sizing,
)
from deltadewa.constants import OptionType
from deltadewa.marketdata import StaticProvider
from deltadewa.portfolio.vol_quote import (
    ChainGapError,
    UnmeasuredVolError,
    VolOrigin,
    VolQuote,
)
from tests.test_analysis.test_convexity_agreement import _SPOT, _ips, _portfolio
from tests.test_app.test_design import _collect_text


class _Smile:
    def vol_for(
        self,
        *,
        strike: float,
        maturity: date,
        option_type: OptionType,
    ) -> VolQuote:
        del maturity, option_type
        downside = max((_SPOT - strike) / _SPOT, 0.0)
        return VolQuote(0.18 + 0.4 * downside, VolOrigin.BETWEEN_STRIKES)


def _ladder() -> ProposedLadder:
    return ProposedLadder(
        rungs=(RungSpec(20.0, 1.5, 60.0), RungSpec(30.0, 1.5, 40.0)),
        source=LadderSource.OPERATOR,
    )


class TestSizing:
    def test_a_priced_candidate_names_its_iv_and_basis(self) -> None:
        book = _portfolio(10_000.0)
        book.vol_source = _Smile()
        result = size_hedge(
            book,
            _ips(),
            candidate_pct_otm=20.0,
            candidate_maturity_years=1.0,
        )

        text = _collect_text(sizing._vol_basis_children(result))

        assert "Priced at an IV of" in text
        assert "between strikes" in text
        assert "between listed strikes" in text


class TestStrikeGrid:
    def test_the_grid_counts_its_candidates_by_basis(self) -> None:
        book = _portfolio(10_000.0)
        book.vol_source = _Smile()
        result = build_candidate_grid(
            book,
            _ips(),
            target_deltas=[0.05, 0.10],
            maturities_years=[0.5, 1.0],
        )

        text = _collect_text(ladder._vol_basis_children(result))

        assert "Candidates are priced from the fetched chain" in text
        assert "between listed strikes" in text


class TestComposer:
    def test_the_paragraph_reports_the_rungs_origins(self) -> None:
        book = _portfolio(10_000.0)
        book.vol_source = _Smile()
        sized = size_ladder(book, _ips(), _ladder())

        text = ladder_composer._rung_vol_text(sized)

        assert "priced from the fetched chain" in text
        assert "2 between listed strikes" in text

    def test_the_rung_table_shows_each_rungs_iv_and_basis(self) -> None:
        book = _portfolio(10_000.0)
        book.vol_source = _Smile()
        sized = size_ladder(book, _ips(), _ladder())

        text = _collect_text(ladder_composer._rung_table(sized))

        assert "IV (basis)" in text
        assert "between listed strikes" in text
        # #515: the words, never the enum's name.
        assert "between_" not in text

    def test_the_comparability_note_is_about_the_surface_not_a_flat_vol(
        self,
    ) -> None:
        book = _portfolio(10_000.0)
        book.vol_source = _Smile()
        book.add_position(
            strike_price=_SPOT * 0.8,
            maturity_date=book.valuation_date + timedelta(days=400),
            quantity=3,
            option_type=OptionType.PUT,
            volatility=0.30,
        )

        notes = ladder_composer._comparability_notes(book, _ladder())

        assert any(
            "rungs are priced from the fetched chain" in n for n in notes
        )
        assert not any(
            "book's" in n and "entered volatility" in n for n in notes
        )


class TestMonteCarloSaysWhatItDiffuses:
    """A5: the chain's ATM IV, else VIX, and the note names which."""

    def test_the_chains_atm_iv_at_the_horizon(self) -> None:
        book = _portfolio(100.0)
        book.vol_source = _Smile()

        vol, label = monte_carlo._diffusion_vol(
            book,
            90,
            market_data=None,
            chain_session=date(2026, 11, 16),
        )

        assert vol == pytest.approx(0.18)
        assert label == "ATM IV, 90 days out, from the 2026-11-16 close"
        text = _collect_text(monte_carlo._diffusion_note(vol, label))
        assert "18.0%: ATM IV" in text.replace("18.00%", "18.0%")
        assert "own IVs" in text

    def test_without_a_chain_vix_is_a_labelled_proxy(self) -> None:
        book = _portfolio(100.0)
        book.vol_source = None
        market = StaticProvider(spot_prices={"SPX": 5000.0}, vix=22.0)

        vol, label = monte_carlo._diffusion_vol(
            book,
            90,
            market_data=market,
            chain_session=None,
        )

        assert vol == pytest.approx(0.22)
        assert label.startswith("VIX as a 30-day proxy")
        assert "chain is unavailable" in label

    def test_a_chain_that_cannot_price_there_is_not_called_unavailable(
        self,
    ) -> None:
        class _Gap:
            def vol_for(
                self,
                *,
                strike: float,
                maturity: date,
                **_kwargs: object,
            ) -> NoReturn:
                raise ChainGapError(strike, maturity)

        book = _portfolio(100.0)
        book.vol_source = _Gap()
        market = StaticProvider(spot_prices={"SPX": 5000.0}, vix=22.0)

        vol, label = monte_carlo._diffusion_vol(
            book,
            90,
            market_data=market,
            chain_session=date(2026, 11, 16),
        )

        assert vol == pytest.approx(0.22)
        assert label.startswith("VIX as a 30-day proxy")
        assert label.endswith("the chain cannot price at the money 90 days out")
        assert "unavailable" not in label

    def test_with_neither_it_is_unmeasured(self) -> None:
        book = _portfolio(100.0)
        book.vol_source = None

        with pytest.raises(UnmeasuredVolError):
            monte_carlo._diffusion_vol(
                book,
                90,
                market_data=None,
                chain_session=None,
            )
