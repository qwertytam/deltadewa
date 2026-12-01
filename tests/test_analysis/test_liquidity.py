"""Tests for analysis.liquidity: the fetched quote, graded (8c N10, 9c.3)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from deltadewa.analysis.chain_quotes import ChainReading
from deltadewa.analysis.liquidity import (
    OpenInterestGrade,
    QuotedLiquidity,
    SpreadGrade,
    grade_open_interest,
    grade_spread,
    held_share_of_oi_pct,
    quoted_liquidity,
)
from deltadewa.constants import OptionType
from deltadewa.ips_config import IpsLiquidity
from deltadewa.marketdata.chain import ChainQuote, MatchFlag

_SESSION = date(2026, 11, 9)
_POLICY = IpsLiquidity(spread_warn_pct=10.0, open_interest_min=500)


def _quote(
    *,
    bid: float = 9.8,
    ask: float = 10.2,
    open_interest: int | None = 900,
    volume: int | None = 40,
) -> QuotedLiquidity:
    return QuotedLiquidity(
        bid=bid,
        ask=ask,
        open_interest=open_interest,
        volume=volume,
        session=_SESSION,
    )


def _reading(
    quote: ChainQuote | None,
    flags: frozenset[MatchFlag] = frozenset(),
) -> ChainReading:
    return ChainReading(
        label="lot",
        quote=quote,
        solved_iv=None,
        flags=flags,
        session_date=_SESSION,
        quoted_at=datetime(2026, 11, 9, 21, tzinfo=UTC),
    )


class TestQuotedLiquidity:
    def test_a_listed_contract_carries_its_quote_and_session(self) -> None:
        chain = ChainQuote(
            symbol="SPXW261218P04000000",
            root="SPXW",
            expiry=date(2026, 12, 18),
            option_type=OptionType.PUT,
            strike=4000.0,
            bid=9.8,
            ask=10.2,
            vendor_iv=None,
            open_interest=900,
            volume=40,
        )

        read = quoted_liquidity(_reading(chain))

        assert read == _quote()

    @pytest.mark.parametrize(
        "reading",
        [None, _reading(None, frozenset({MatchFlag.ABSENT}))],
        ids=["no reading", "not listed"],
    )
    def test_nothing_listed_has_no_liquidity(
        self,
        reading: ChainReading | None,
    ) -> None:
        assert quoted_liquidity(reading) is None

    def test_a_no_bid_quote_reads_as_wide_as_a_spread_can_be(self) -> None:
        """Kept as the strongest warning, never hidden as no market."""
        assert _quote(bid=0.0, ask=4.0).spread_pct == pytest.approx(200.0)

    @pytest.mark.parametrize(
        ("bid", "ask"),
        [(1.0, 0.0), (5.0, 4.0)],
        ids=["no ask", "crossed"],
    )
    def test_no_market_has_no_spread(self, bid: float, ask: float) -> None:
        assert _quote(bid=bid, ask=ask).spread_pct is None


class TestSpreadGrade:
    def test_at_the_threshold_is_ok(self) -> None:
        """1.90/2.10 is exactly 10%: rounding noise must not grade WIDE."""
        assert grade_spread(_quote(bid=1.90, ask=2.10), _POLICY) is (
            SpreadGrade.OK
        )

    def test_past_the_threshold_is_wide(self) -> None:
        assert grade_spread(_quote(bid=9.0, ask=11.0), _POLICY) is (
            SpreadGrade.WIDE
        )

    def test_no_policy_grades_nothing(self) -> None:
        assert grade_spread(_quote(), None) is SpreadGrade.UNGRADED

    def test_no_market_is_ungraded(self) -> None:
        assert grade_spread(_quote(bid=5.0, ask=4.0), _POLICY) is (
            SpreadGrade.UNGRADED
        )


class TestOpenInterestGrade:
    @pytest.mark.parametrize(
        ("open_interest", "grade"),
        [
            (500, OpenInterestGrade.OK),
            (499, OpenInterestGrade.THIN),
            (None, OpenInterestGrade.UNGRADED),
        ],
    )
    def test_graded_against_the_minimum(
        self,
        open_interest: int | None,
        grade: OpenInterestGrade,
    ) -> None:
        quote = _quote(open_interest=open_interest)

        assert grade_open_interest(quote, _POLICY) is grade

    def test_no_minimum_leaves_it_ungraded(self) -> None:
        policy = IpsLiquidity(spread_warn_pct=10.0)

        assert grade_open_interest(_quote(), policy) is (
            OpenInterestGrade.UNGRADED
        )

    def test_held_share_is_context_for_a_long_or_a_short(self) -> None:
        assert held_share_of_oi_pct(-45, _quote()) == pytest.approx(5.0)
        assert held_share_of_oi_pct(45, _quote(open_interest=0)) is None
