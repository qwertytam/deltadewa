"""The convexity runway is measured from live long puts, named (#576)."""

from __future__ import annotations

from datetime import datetime, timedelta

from deltadewa.analysis.base import PortfolioAnalyzer
from deltadewa.analysis.health import NO_LONG_PUTS_CLIFF_DAYS
from deltadewa.analysis.queue_items import ActionQueue
from deltadewa.analysis.queue_sources import cliff_keys, describe_leg
from deltadewa.analysis.roll_planner import build_roll_plan
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.ips_config import load_ips_config
from tests.book_helpers import FlatVolPortfolio
from tests.feed_fixtures import EXAMPLE_IPS
from tests.queue_helpers import queue_of

_TODAY = datetime(2027, 3, 10)


def _book(*days: int) -> FlatVolPortfolio:
    """Long puts expiring *days* from the invented day, nearest first or not."""
    portfolio = FlatVolPortfolio(
        underlying_quantity=1000.0,
        spot_price=5000.0,
        valuation_date=_TODAY,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    for number, out in enumerate(days):
        portfolio.add_position(
            4000.0 - 100 * number,
            _TODAY + timedelta(days=out),
            10,
            OptionType.PUT,
            entry_spot=5000.0,
            reject_expired=False,
        )
    return portfolio


def test_an_expired_unsettled_put_is_not_the_nearest() -> None:
    portfolio = _book(-3, 200)

    cliff = PortfolioAnalyzer(portfolio).calculate_convexity_cliff(150)

    assert cliff.days == 50
    assert [leg.strike for leg in cliff.nearest] == [3900.0]


def test_only_expired_puts_leave_no_runway_to_say() -> None:
    cliff = PortfolioAnalyzer(_book(-3)).calculate_convexity_cliff(150)

    assert cliff.days == NO_LONG_PUTS_CLIFF_DAYS
    assert cliff.nearest == ()


def test_expiry_is_judged_on_the_day_the_queue_is_read() -> None:
    """An app left running past a lot's expiry must not count it."""
    portfolio = _book(1, 200)

    cliff = PortfolioAnalyzer(portfolio).calculate_convexity_cliff(
        150,
        as_of=(_TODAY + timedelta(days=1)).date(),
    )

    assert [leg.strike for leg in cliff.nearest] == [3900.0]
    # And counted from that day, so the date the queue gives is the right one.
    assert cliff.days == 49


def test_a_tagged_put_is_keyed_by_its_structure() -> None:
    portfolio = _book()
    portfolio.add_position(
        4000.0,
        _TODAY + timedelta(days=200),
        10,
        OptionType.PUT,
        entry_spot=5000.0,
        structure_id="tail",
    )

    cliff = PortfolioAnalyzer(portfolio).calculate_convexity_cliff(150)

    assert cliff_keys(cliff) == {"roll:tail"}


def test_the_queue_and_the_roll_plan_name_the_same_leg() -> None:
    ips = load_ips_config(EXAMPLE_IPS)
    # Listed second, so "the first long put" would be the wrong answer.
    portfolio = _book(560, 150)
    cliff = PortfolioAnalyzer(portfolio).calculate_convexity_cliff(
        ips.convexity.cliff_threshold_days,
    )
    plan = build_roll_plan(portfolio, ips)

    (flagged,) = [r for r in plan if r.time_target is not None]

    assert cliff_keys(cliff) == {f"roll:{flagged.position.position_id}"}
    queue = queue_of(ips, cliff=cliff, as_of=_TODAY.date())
    assert isinstance(queue, ActionQueue)
    (item,) = [i for i in queue.items if i.key == "cliff:runway"]
    assert describe_leg(flagged.position) in item.what
