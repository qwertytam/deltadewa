"""A time roll moves to a later expiry, sized and priced (#585).

Invented books at an invented date. The counts and costs use one flat
volatility; the cases about where a volatility came from use synthetic chains
priced by the engine.
"""

from __future__ import annotations

import dataclasses
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from deltadewa.analysis import roll_planner
from deltadewa.analysis.crash_repricing import crash_hedge_value
from deltadewa.analysis.roll_planner import (
    RollAction,
    build_roll_plan,
    time_targets,
    unplanned_note,
)
from deltadewa.analysis.roll_status import evaluate_roll_status
from deltadewa.analysis.roll_target import (
    NO_EXPIRY_IN_RANGE,
    RollTarget,
    roll_out_expiry,
    target_detail,
    target_line,
)
from deltadewa.analysis.sizing import sizing_basis
from deltadewa.analysis.vol_source import ChainVolSource
from deltadewa.app.pages.design.planning.roll_plan import (
    _roll_plan_panel_view,
)
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.formatters.values import format_date
from deltadewa.ips_config import load_ips_config
from deltadewa.marketdata.marketdata_chain import parse_marketdata_chain
from tests.book_helpers import FlatVolPortfolio, FlatVolSource
from tests.chain_builders import (
    DIVIDEND,
    JUNE_THURSDAY,
    RATE,
    SPOT,
    WEEKLY_ONLY,
    close_stamp,
    payload,
    priced_contract,
    standard_chain,
)
from tests.feed_fixtures import EXAMPLE_IPS, held_lot
from tests.ips_sections import PRICING_FEED
from tests.layout_helpers import collect_text

if TYPE_CHECKING:
    from collections.abc import Iterator

    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.position import OptionPosition

#: The invented day the book is read. The example IPS then rolls at 180 days,
#: reviews at 270, and holds one to two years, buying at eighteen months.
_TODAY = datetime(2027, 3, 10)
_AS_OF = _TODAY.date()


def _out(days: int) -> date:
    return _AS_OF + timedelta(days=days)


#: Listed standard expiries: one in the review band, three in the range.
_LISTED = (_out(250), _out(400), _out(560), _out(700))
_CHOSEN = _out(560)


@pytest.fixture(name="ips")
def _ips() -> IpsConfig:
    return load_ips_config(EXAMPLE_IPS)


def _book(
    *,
    expiries: tuple[date, ...] = _LISTED,
) -> FlatVolPortfolio:
    portfolio = FlatVolPortfolio(
        underlying_quantity=1000.0,
        spot_price=SPOT,
        risk_free_rate=RATE,
        dividend_yield=DIVIDEND,
        valuation_date=_TODAY,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    portfolio.vol_source = FlatVolSource(0.2, expiries=expiries)
    return portfolio


def _put(  # pylint: disable=too-many-arguments
    portfolio: FlatVolPortfolio,
    *,
    days: int,
    strike: float = 4000.0,
    quantity: int = 10,
    entry_spot: float = SPOT,
    tag: str | None = None,
    position_id: str = "",
) -> OptionPosition:
    return portfolio.add_position(
        strike,
        _TODAY + timedelta(days=days),
        quantity,
        OptionType.PUT,
        entry_spot=entry_spot,
        structure_id=tag,
        position_id=position_id,
    )


def _target(portfolio: FlatVolPortfolio, ips: IpsConfig) -> RollTarget:
    (target,) = time_targets(build_roll_plan(portfolio, ips)).values()
    return target


def test_carry_that_is_earned_does_not_read_as_a_cost(
    ips: IpsConfig,
) -> None:
    book = _book()
    _put(book, days=150)
    target = _target(book, ips)

    earned = dataclasses.replace(
        target,
        annual_carry=-1200.0,
        annual_carry_sized=None,
    )

    assert "$1,200 earned as held" in target_detail(earned)


class TestTheExpiryChosen:
    def _choose(self, ips: IpsConfig, *listed: date) -> date | None:
        return roll_out_expiry(
            listed,
            as_of=_AS_OF,
            selection=ips.maturity_selection,
            triggers=ips.triggers,
        )

    def test_the_nearest_to_the_entry_tenor(self, ips: IpsConfig) -> None:
        assert self._choose(ips, *_LISTED) == _CHOSEN

    def test_of_two_as_near_the_later(self, ips: IpsConfig) -> None:
        assert self._choose(ips, _out(538), _out(558)) == _out(558)

    def test_outside_the_maintain_range_is_not_held(
        self,
        ips: IpsConfig,
    ) -> None:
        assert self._choose(ips, _out(300), _out(900)) is None

    def test_one_the_time_trigger_would_flag_is_not_chosen(
        self,
        ips: IpsConfig,
    ) -> None:
        short = dataclasses.replace(
            ips.maturity_selection,
            entry_tenor_years=0.7,
            maintain_min_years=0.5,
        )

        chosen = roll_out_expiry(
            (_out(260), _out(400)),
            as_of=_AS_OF,
            selection=short,
            triggers=ips.triggers,
        )

        assert chosen == _out(400)

    def test_the_chain_lists_standard_expiries_by_symbol_only(self) -> None:
        """A holiday's Thursday is listed; a weekly-only date is not one."""
        chain = parse_marketdata_chain(standard_chain())
        source = ChainVolSource(
            chain,
            risk_free_rate=RATE,
            dividend_yield=DIVIDEND,
            feed=PRICING_FEED,
            now=datetime.fromtimestamp(
                close_stamp(chain.session_date)
            ).astimezone(),
        )

        listed = source.standard_expiries()

        assert JUNE_THURSDAY in listed
        assert WEEKLY_ONLY not in listed


class TestWhichRollsMoveOut:
    @pytest.mark.parametrize("days", [150, 250])
    def test_a_flagged_leg_moves_to_a_later_expiry(
        self,
        ips: IpsConfig,
        days: int,
    ) -> None:
        book = _book()
        _put(book, days=days)

        (planned,) = build_roll_plan(book, ips)

        assert planned.time_target is not None
        assert planned.time_target.expiry == _CHOSEN
        # No re-strike at the held expiry stands beside it.
        assert planned.roll_up_cost is None
        assert planned.target_strike == planned.time_target.legs[0].strike

    def test_a_deferred_roll_has_the_later_expiry_too(
        self,
        ips: IpsConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(roll_planner, "gamma_theta_delay", lambda **_: True)
        book = _book()
        _put(book, days=250)

        (planned,) = build_roll_plan(book, ips)

        assert planned.action is RollAction.DELAY
        assert planned.time_target is not None

    def test_a_rally_roll_in_the_review_band_goes_up_and_out(
        self,
        ips: IpsConfig,
    ) -> None:
        book = _book()
        _put(book, days=250, entry_spot=SPOT / 1.3)

        (planned,) = build_roll_plan(book, ips)

        assert planned.driver == "rally"
        assert planned.time_target is not None

    def test_a_rally_roll_with_time_to_spare_keeps_its_expiry(
        self,
        ips: IpsConfig,
    ) -> None:
        book = _book()
        _put(book, days=560, entry_spot=SPOT / 1.3)

        (planned,) = build_roll_plan(book, ips)

        assert planned.driver == "rally"
        assert planned.time_target is None
        assert planned.roll_up_cost is not None


class TestCountsAndCost:
    def test_as_held_costs_the_new_legs_less_the_old_netted(
        self,
        ips: IpsConfig,
    ) -> None:
        book = _book()
        long_leg = _put(book, days=150, tag="s", quantity=10)
        short_leg = _put(book, days=150, tag="s", strike=3500.0, quantity=-10)

        target = _target(book, ips)

        long_new, short_new = target.legs
        assert long_new.strike / short_new.strike == pytest.approx(4000 / 3500)
        assert (long_new.held_quantity, short_new.held_quantity) == (10, -10)
        assert target.held_contracts == 10
        assert target.net_cost is not None
        held = sum(
            leg.option.price() * leg.quantity * leg.contract_size
            for leg in (long_leg, short_leg)
        )
        after = _book()
        new = sum(
            leg.option.price() * leg.quantity * leg.contract_size
            for leg in (
                _put(after, days=560, strike=long_new.strike, quantity=10),
                _put(after, days=560, strike=short_new.strike, quantity=-10),
            )
        )
        assert target.net_cost == pytest.approx(new - held)

    def test_the_covering_count_covers_the_offset_with_the_rest_held(
        self,
        ips: IpsConfig,
    ) -> None:
        book = _book()
        _put(book, days=150, position_id="rolled")
        staying = _put(book, days=560, quantity=5, position_id="stays")

        target = _target(book, ips)

        assert target.sized_contracts is not None
        basis = sizing_basis(book, ips, purpose="test")
        after = _book()
        new = _put(
            after,
            days=560,
            strike=target.legs[0].strike,
            quantity=target.sized_contracts,
        )
        kept = crash_hedge_value(book, shock=basis.shock, positions=[staying])
        got = crash_hedge_value(after, shock=basis.shock, positions=[new])
        each = got / target.sized_contracts
        assert kept + got >= basis.required_crash_offset
        assert kept + got - each < basis.required_crash_offset
        assert target.net_cost_sized is not None

    def test_a_lot_nothing_prices_leaves_only_the_covering_count_unmeasured(
        self,
        ips: IpsConfig,
    ) -> None:
        book = _book()
        _put(book, days=150)
        book.unpriced_legs = (held_lot(3000.0),)

        target = _target(book, ips)

        assert target.net_cost is not None
        assert target.sized_contracts is None
        assert target.sized_gap == "1 lot is not priced"
        assert "not measured, 1 lot is not priced" in target_line(target)

    def test_the_line_says_both_counts_and_the_close_it_is_priced_from(
        self,
        ips: IpsConfig,
    ) -> None:
        book = _book()
        _put(book, days=150)

        target = _target(book, ips)
        line = target_line(target)

        assert f"the {format_date(_CHOSEN)} expiry" in line
        assert "Roll as held: 10 contracts" in line
        assert (
            "If you also resize to the covering count (the decision above): "
            "7 contracts"
        ) in line
        # The roll is the as-held figure; the resize comes after it.
        assert line.index("Roll as held") < line.index("resize")
        assert f"from the {format_date(book.chain_session)} close" in line
        assert "Before fees" in line
        assert "budget" in target_detail(target)


class TestNoFigureIsSaidSo:
    def test_no_expiry_in_range_keeps_the_strike(self, ips: IpsConfig) -> None:
        book = _book(expiries=(_out(250),))
        _put(book, days=150)

        target = _target(book, ips)

        assert target.expiry is None
        assert target.gap == NO_EXPIRY_IN_RANGE
        assert target.net_cost is None
        assert target.legs[0].strike == pytest.approx(4000.0)
        assert "cost not measured" in target_line(target)

    def test_no_chain_says_there_is_none(self, ips: IpsConfig) -> None:
        book = _book()
        _put(book, days=150)
        book.vol_source = None

        assert _target(book, ips).gap == "there is no option chain"

    def test_legs_on_different_dates_choose_no_one_expiry(
        self,
        ips: IpsConfig,
    ) -> None:
        book = _book()
        _put(book, days=150, tag="s")
        _put(book, days=170, tag="s", strike=3500.0, quantity=-10)

        gap = _target(book, ips).gap

        assert gap is not None
        assert "different dates" in gap

    def test_a_fault_is_contained_and_said(
        self,
        ips: IpsConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def _boom(*_args: object, **_kwargs: object) -> None:
            msg = "deliberately broken for this test"
            raise RuntimeError(msg)

        monkeypatch.setattr(roll_planner, "price_roll_target", _boom)
        book = _book()
        _put(book, days=150)

        gap = _target(book, ips).gap

        assert gap == "it could not be worked out; see the log"


def _chain_book(
    *,
    entry_spot: float,
) -> FlatVolPortfolio:
    """A book priced against a synthetic chain listing the chosen expiry."""
    session = _AS_OF - timedelta(days=1)
    chain = parse_marketdata_chain(
        payload(
            [
                priced_contract(
                    "SPX",
                    _CHOSEN,
                    OptionType.PUT,
                    float(strike),
                    valuation=session,
                )
                for strike in range(3000, 5001, 100)
            ],
            session=session,
        ),
    )
    book = _book()
    _put(book, days=150, entry_spot=entry_spot)
    book.vol_source = ChainVolSource(
        chain,
        risk_free_rate=RATE,
        dividend_yield=DIVIDEND,
        feed=PRICING_FEED,
        now=datetime.fromtimestamp(close_stamp(session)).astimezone(),
    )
    return book


class TestWhereTheVolatilityCameFrom:
    def test_a_listed_strike_is_priced_at_its_own_contract(
        self,
        ips: IpsConfig,
    ) -> None:
        # Entered 20% out at this spot, so the target is the listed 4000.
        target = _target(_chain_book(entry_spot=SPOT), ips)

        assert "at a listed contract" in target_line(target)

    def test_an_unlisted_strike_is_priced_between_listed_ones(
        self,
        ips: IpsConfig,
    ) -> None:
        target = _target(_chain_book(entry_spot=5100.0), ips)

        assert "between listed strikes" in target_line(target)

    def test_a_strike_off_the_chain_is_not_measured(
        self,
        ips: IpsConfig,
    ) -> None:
        target = _target(_chain_book(entry_spot=9000.0), ips)

        assert target.net_cost is None
        assert target.gap == "the chain has no usable quotes at the new strike"


class TestAStructureThatIsNotWhole:
    """#570: an unpriced or expired leg is never netted as if it were zero."""

    @pytest.mark.parametrize("days", [150, 400])
    def test_an_unpriced_leg_leaves_the_cost_unmeasured_and_names_it(
        self,
        ips: IpsConfig,
        days: int,
    ) -> None:
        book = _book()
        _put(book, days=days, tag="s")
        book.unpriced_legs = (
            dataclasses.replace(
                held_lot(3500.0, quantity=-10),
                maturity_date=_TODAY + timedelta(days=days),
                structure_id="s",
            ),
        )

        (planned,) = build_roll_plan(book, ips)

        expiry = (_TODAY + timedelta(days=days)).date()
        reason = (
            f"the short PUT 3,500 {format_date(expiry)} of this structure "
            "is not priced"
        )
        assert planned.roll_up_cost is None
        if planned.time_target is None:
            assert planned.roll_cost_gap == reason
        else:
            assert planned.time_target.net_cost is None
            assert planned.time_target.gap == reason
            assert reason in target_line(planned.time_target)

    def test_a_short_leg_whose_long_put_is_unpriced_says_so(
        self,
        ips: IpsConfig,
    ) -> None:
        book = _book()
        _put(book, days=400, tag="s", strike=3500.0, quantity=-10)
        book.unpriced_legs = (
            dataclasses.replace(held_lot(4000.0), structure_id="s"),
        )

        (planned,) = build_roll_plan(book, ips)

        assert planned.excluded_reason is not None
        assert "long PUT 4,000" in planned.excluded_reason
        assert "is not priced" in planned.excluded_reason

    @pytest.mark.parametrize("days", [150, 400])
    def test_an_expired_leg_is_neither_anchor_nor_netted(
        self,
        ips: IpsConfig,
        days: int,
    ) -> None:
        # The expired long put is listed first, so it would have anchored.
        book = _book()
        book.add_position(
            4200.0,
            _TODAY - timedelta(days=2),
            10,
            OptionType.PUT,
            entry_spot=SPOT,
            structure_id="s",
            reject_expired=False,
        )
        _put(book, days=days, tag="s", strike=4000.0)
        alone = _book()
        _put(alone, days=days, strike=4000.0)

        expired, live = build_roll_plan(book, ips)
        (single,) = build_roll_plan(alone, ips)

        assert expired.action is None
        assert expired.leg_target_strike is None
        assert live.structure_note is not None
        assert "settle it first" in live.structure_note
        assert live.target_strike == single.target_strike
        if live.time_target is None:
            assert live.roll_up_cost == pytest.approx(single.roll_up_cost)
        else:
            assert single.time_target is not None
            assert live.time_target.net_cost == pytest.approx(
                single.time_target.net_cost,
            )
            assert "settle it first" in target_line(live.time_target)

    def test_a_short_leg_whose_long_put_expired_says_that(
        self,
        ips: IpsConfig,
    ) -> None:
        book = _book()
        book.add_position(
            4200.0,
            _TODAY - timedelta(days=2),
            10,
            OptionType.PUT,
            entry_spot=SPOT,
            structure_id="s",
            reject_expired=False,
        )
        # Inside the roll window, so its own time trigger asks.
        _put(book, days=150, tag="s", strike=3500.0, quantity=-10)

        records = evaluate_roll_status(book, ips)
        expired, short = build_roll_plan(book, ips)
        header = collect_text(_roll_plan_panel_view([expired, short]))

        assert short.excluded_reason is not None
        assert "expired and is not settled" in short.excluded_reason
        assert unplanned_note(records[1], records) == (
            f"Roll plan: {short.excluded_reason}."
        )
        assert "no roll target" in header
        assert "roll together" not in header

    def test_an_unpriced_leg_is_counted_and_nothing_claims_a_netted_cost(
        self,
        ips: IpsConfig,
    ) -> None:
        book = _book()
        _put(book, days=400, tag="s", strike=4000.0)
        _put(book, days=400, tag="s", strike=3500.0, quantity=-10)
        book.unpriced_legs = (
            dataclasses.replace(held_lot(3800.0), structure_id="s"),
        )

        long_leg, short = build_roll_plan(book, ips)

        assert "2 other legs." in long_leg.rationale
        assert short.excluded_reason is not None
        assert "no netted cost" in short.excluded_reason
        assert "priced in" not in short.excluded_reason

    def test_the_header_and_the_reasoning_count_one_set_of_legs(
        self,
        ips: IpsConfig,
    ) -> None:
        """#635: "N legs" in the header is "N other legs" plus the leg itself.

        The unpriced lot has no row of its own but rolls with its tag, so the
        header names it in the count the reasoning already did.
        """
        book = _book()
        _put(book, days=400, tag="s", strike=4000.0)
        _put(book, days=400, tag="s", strike=3500.0)
        book.unpriced_legs = (
            dataclasses.replace(held_lot(3800.0), structure_id="s"),
        )

        records = build_roll_plan(book, ips)
        header = collect_text(_roll_plan_panel_view(records))

        assert {r.structure_legs for r in records} == {3}
        assert "2 other legs." in records[0].rationale
        assert "s — 3 legs" in header

    def test_two_long_puts_each_show_their_own_target(
        self,
        ips: IpsConfig,
    ) -> None:
        book = _book()
        _put(book, days=400, tag="s", strike=4000.0)
        _put(book, days=400, tag="s", strike=3500.0)

        records = build_roll_plan(book, ips)
        panel = _roll_plan_panel_view(records)

        own = [f"{r.leg_target_strike:,.0f}" for r in records]
        assert own == ["4,000", "3,500"]
        rows = [
            collect_text(row)
            for row in _walk(panel)
            if getattr(row, "className", None) == "plan-row--grouped"
        ]
        assert "3,500" in rows[1]
        assert "4,000" not in rows[1]


def _walk(node: object) -> Iterator[object]:
    yield node
    children = getattr(node, "children", None)
    if isinstance(children, list | tuple):
        for child in children:
            yield from _walk(child)
    elif children is not None and not isinstance(children, str):
        yield from _walk(children)
