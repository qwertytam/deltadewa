"""Realized carry names an option whose IV changed source (9b, D11; #566).

When a lot hands over from its fill price to the feed, or an override is set
or cleared, it is re-priced with no trade, and the identity ``V0 + P - R -
V1`` books that re-pricing as carry. Each mark records where every option's
IV came from; a period whose two marks disagree on the source names the
option as a re-pricing. It is not a reconciliation break: every fill and fee
can still tie. The figure is still printed. Marks from before 3.0.0 read
``TYPED``.
"""

from __future__ import annotations

from datetime import date

import pytest

from deltadewa.analysis.realized_carry import (
    Repricing,
    cost_since_inception,
    realized_carry,
)
from deltadewa.portfolio.history import LegMark, PositionHistory
from tests.history_builders import leg, mark

D0 = date(2026, 11, 7)
D1 = date(2026, 11, 14)
D2 = date(2026, 11, 21)


def _repricings(start_origin: str, end_origin: str) -> tuple[Repricing, ...]:
    start = mark(D0, (leg("a", 10, 10.0, origin=start_origin),))
    end = mark(D1, (leg("a", 10, 8.0, origin=end_origin),))
    return realized_carry(
        PositionHistory(),
        start=start,
        end=end,
    ).repricings


class TestOriginFlag:
    """Compared by basis class: the feed, the fill, your value, typed."""

    def test_fill_to_feed_is_a_named_repricing(self) -> None:
        (found,) = _repricings("FILL", "FETCHED")

        assert found.was == "its fill price"
        assert found.now == "the feed"
        assert (found.earlier_mark, found.mark) == (D0, D1)
        assert "IV changed source" in found.describe()

    def test_typed_to_feed_is_flagged(self) -> None:
        """The first week on 3.0.0: every earlier mark was typed."""
        assert len(_repricings("TYPED", "FETCHED")) == 1

    def test_fetched_to_last_good_is_not_flagged(self) -> None:
        """The same chain on another night is market movement, not a basis."""
        assert _repricings("FETCHED", "LAST_GOOD") == ()

    @pytest.mark.parametrize(
        ("before", "after"),
        [("FETCHED", "OVERRIDE"), ("OVERRIDE", "LAST_GOOD")],
    )
    def test_setting_or_clearing_an_override_is_flagged(
        self,
        before: str,
        after: str,
    ) -> None:
        assert len(_repricings(before, after)) == 1

    def test_unchanged_origin_is_clean(self) -> None:
        assert _repricings("FETCHED", "FETCHED") == ()
        assert _repricings("TYPED", "TYPED") == ()

    def test_a_repricing_is_not_a_reconciliation_break(self) -> None:
        start = mark(D0, (leg("a", 10, 10.0, origin="TYPED"),))
        end = mark(D1, (leg("a", 10, 8.0, origin="FETCHED"),))

        result = realized_carry(PositionHistory(), start=start, end=end)

        assert result.gross == pytest.approx(2_000.0)
        assert result.reconcilable
        assert len(result.repricings) == 1

    def test_a_lot_opened_in_the_period_is_a_trade_not_a_flag(self) -> None:
        start = mark(D0, (leg("a", 10, 10.0, origin="TYPED"),))
        end = mark(
            D1,
            (
                leg("a", 10, 8.0, origin="TYPED"),
                leg("b", 5, 6.0, origin="FETCHED"),
            ),
        )

        result = realized_carry(PositionHistory(), start=start, end=end)

        assert result.repricings == ()

    def test_each_changed_option_is_named_once(self) -> None:
        start = mark(
            D0,
            (
                leg("a", 10, 10.0, origin="TYPED"),
                leg("b", 10, 9.0, origin="TYPED"),
            ),
        )
        end = mark(
            D1,
            (
                leg("a", 10, 8.0, origin="FETCHED"),
                leg("b", 10, 7.0, origin="TYPED"),
            ),
        )

        result = realized_carry(PositionHistory(), start=start, end=end)

        assert [r.position_id for r in result.repricings] == ["a"]

    def test_since_inception_names_the_switch_week_and_keeps_it(self) -> None:
        marks = (
            mark(D0, (leg("a", 10, 10.0, origin="TYPED"),), is_opening=True),
            mark(D1, (leg("a", 10, 8.0, origin="TYPED"),)),
            mark(D2, (leg("a", 10, 6.0, origin="FETCHED"),)),
        )

        cost = cost_since_inception(PositionHistory(marks=marks))

        assert cost.carry is not None
        assert [(r.earlier_mark, r.mark) for r in cost.repricings] == [(D1, D2)]
        assert cost.carry.reconcilable


class TestTheRecordRoundTrips:
    """The origin is stored on the mark, and required."""

    def test_a_leg_mark_carries_its_origin(self) -> None:
        original = leg("a", 10, 10.0, origin="LAST_GOOD")

        restored = LegMark.from_json(original.to_json())

        assert restored == original
        assert restored.volatility_origin == "LAST_GOOD"

    def test_a_leg_mark_without_an_origin_is_refused(self) -> None:
        data = leg("a", 10, 10.0).to_json()
        del data["volatility_origin"]

        with pytest.raises(KeyError, match="volatility_origin"):
            LegMark.from_json(data)
