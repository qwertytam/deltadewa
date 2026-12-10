"""What a time roll moves to: a later expiry, sized and priced (#585).

A roll the time trigger asks for cannot keep its expiry, so its target is a
standard expiry further out, read off the fetched chain, which lists every
one. Nothing is fetched for it and nothing is extrapolated.

**The expiry.** Among the listed standard expiries inside
``maturity_selection``'s maintain range and outside the time trigger's own
review band, the one nearest ``entry_tenor_years`` from today; of two as
near, the later.

**Two counts.** As held, like for like, and the count that would cover the
crash offset with every other lot as it is (gross, as every sizing surface
reads it, #436). The first needs only the structure being rolled; the second
needs the whole book priced.

**The cost** is the new legs' price less the held legs' priced value, netted,
before fees. Positive is paid.

Which structure gets a target is the roll planner's decision
(:mod:`deltadewa.analysis.roll_planner`); this module prices one it is given.
Every surface says it with :func:`target_line`, so the Roll plan, the action
queue and the digest cannot word or work out the figures differently.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING

from deltadewa import constants as const
from deltadewa.analysis.convexity_band import NOT_MEASURED
from deltadewa.analysis.crash_repricing import crash_hedge_value, is_expired
from deltadewa.analysis.priced_book import lots_not_priced
from deltadewa.analysis.roll_status import review_edge_days, roll_cost_gap
from deltadewa.analysis.sizing import GROSS_SIZING_NOTE, sizing_basis
from deltadewa.analysis.vol_source import vol_origin_words
from deltadewa.formatters.values import (
    format_count,
    format_date,
    format_index,
    format_money,
)
from deltadewa.portfolio.position import OptionPosition
from deltadewa.portfolio.vol_quote import (
    UnmeasuredVolError,
    VolOrigin,
)
from deltadewa.valuation import OptionValuation

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date

    from deltadewa.analysis.pricing_resolution import InputOrigin
    from deltadewa.ips_config import (
        IpsConfig,
        IpsMaturitySelection,
        IpsTriggers,
    )
    from deltadewa.portfolio.core import OptionPortfolio

__all__ = [
    "RollTarget",
    "TargetLeg",
    "price_roll_target",
    "roll_out_expiry",
    "target_detail",
    "target_line",
    "unmeasured_target",
]

_logger = logging.getLogger(__name__)

#: How directly each volatility was read, least direct last.
_DIRECTNESS: tuple[VolOrigin, ...] = (
    VolOrigin.EXACT,
    VolOrigin.BETWEEN_STRIKES,
    VolOrigin.BETWEEN_EXPIRIES,
)

NO_EXPIRY_IN_RANGE = (
    "the chain lists no standard expiry in the maintain range beyond the "
    "time trigger's review band"
)


@dataclass(frozen=True)
class TargetLeg:
    """One leg of a roll target.

    Attributes:
        position_id: The held lot this replaces.
        option_type: Put or call.
        held_quantity: Its signed contract count.
        strike: The new strike.

    """

    position_id: str
    option_type: const.OptionType
    held_quantity: int
    strike: float


@dataclass(frozen=True)
class RollTarget:
    """What one structure's time roll moves to.

    Attributes:
        expiry: The later expiry, ``None`` when none could be chosen.
        legs: The new legs, in the structure's order.
        held_contracts: The anchor long put's contract count.
        sized_contracts: Anchor contracts that would cover the crash offset
            with every other lot as held; ``None`` when unmeasured.
        sized_gap: Why :attr:`sized_contracts` is unmeasured.
        net_cost: Cost of the roll at the held counts, before fees.
        net_cost_sized: The same at :attr:`sized_contracts`.
        annual_carry: Annual carry of the new legs at the held counts.
        annual_carry_sized: The same at :attr:`sized_contracts`.
        carry_budget: The IPS annual budget, for the whole book.
        vol_origin: The least direct way a new leg's volatility was read.
        close_origins: Where the held lots' prices came from.
        chain_session: The close the new legs are priced from.
        gap: Why the strikes and the cost are unmeasured.
        note: What the figures leave out, said after them (#570).

    """

    expiry: date | None
    legs: tuple[TargetLeg, ...] = ()
    held_contracts: int = 0
    sized_contracts: int | None = None
    sized_gap: str | None = None
    net_cost: float | None = None
    net_cost_sized: float | None = None
    annual_carry: float | None = None
    annual_carry_sized: float | None = None
    carry_budget: float | None = None
    vol_origin: VolOrigin | None = None
    close_origins: tuple[InputOrigin, ...] = ()
    chain_session: date | None = None
    gap: str | None = None
    note: str | None = None


def _target_legs(
    held: Sequence[OptionPosition],
    strikes: Mapping[str, float],
) -> tuple[TargetLeg, ...]:
    return tuple(
        TargetLeg(
            position_id=lot.position_id,
            option_type=lot.option.option_type,
            held_quantity=lot.quantity,
            strike=strikes[lot.position_id],
        )
        for lot in held
        if lot.position_id in strikes
    )


def unmeasured_target(
    gap: str,
    *,
    expiry: date | None = None,
    held: Sequence[OptionPosition] = (),
    strikes: Mapping[str, float] | None = None,
) -> RollTarget:
    """Return a target that says why it has no cost.

    The strikes are kept when they are known: the entry-distance rule needs
    no expiry, so a roll the chain cannot price still has its strikes.
    """
    return RollTarget(
        expiry=expiry,
        legs=_target_legs(held, strikes or {}),
        gap=gap,
    )


def roll_out_expiry(
    listed: Sequence[date],
    *,
    as_of: date,
    selection: IpsMaturitySelection,
    triggers: IpsTriggers,
) -> date | None:
    """Choose the expiry a time roll moves to.

    Args:
        listed: The standard expiries the chain lists.
        as_of: The valuation day.
        selection: The tenors the program buys and holds.
        triggers: The time trigger's window and review buffer.

    Returns:
        The listed expiry nearest the entry tenor among those the program
        would hold and the time trigger would not at once flag; the later of
        two as near. ``None`` when there is none.

    """

    def _out(years: float) -> date:
        return as_of + timedelta(days=round(years * const.DAYS_PER_YEAR))

    earliest = _out(selection.maintain_min_years)
    latest = _out(selection.maintain_max_years)
    wanted = _out(selection.entry_tenor_years)
    flagged = review_edge_days(triggers)
    candidates = [
        expiry
        for expiry in listed
        if earliest <= expiry <= latest and (expiry - as_of).days > flagged
    ]
    return min(
        candidates,
        key=lambda expiry: (abs((expiry - wanted).days), -expiry.toordinal()),
        default=None,
    )


def _new_leg(
    portfolio: OptionPortfolio,
    held: OptionPosition,
    leg: TargetLeg,
    expiry: date,
) -> tuple[OptionPosition, VolOrigin]:
    """Price one new leg at *expiry*, at the chain's volatility for it."""
    quote = portfolio.candidate_vol(
        strike=leg.strike,
        maturity=expiry,
        option_type=leg.option_type,
    )
    option = OptionValuation(
        spot_price=held.option.spot_price,
        strike_price=leg.strike,
        maturity_date=datetime.combine(
            expiry,
            time(),
            tzinfo=held.option.maturity_date.tzinfo,
        ),
        volatility=quote.vol,
        risk_free_rate=held.option.risk_free_rate,
        dividend_yield=held.option.dividend_yield,
        option_type=leg.option_type,
        valuation_date=held.option.valuation_date,
        exercise_style=held.exercise_style,
    )
    position = OptionPosition(
        option=option,
        quantity=held.quantity,
        exercise_style=held.exercise_style,
        contract_size=held.contract_size,
    )
    return position, quote.origin


@dataclass(frozen=True)
class _Sized:
    """The book-after-the-roll count, or why there is none."""

    contracts: int | None = None
    gap: str | None = None
    carry_budget: float | None = None


def _sized(
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    *,
    rolled: Sequence[OptionPosition],
    new_legs: Sequence[OptionPosition],
    anchor_quantity: int,
) -> _Sized:
    """Count the contracts that cover the offset with the other lots held."""
    try:
        basis = sizing_basis(portfolio, ips_config, purpose="roll sizing")
    except ValueError:
        return _Sized(gap="no underlying position is recorded")
    if portfolio.unpriced_legs:
        return _Sized(
            gap=lots_not_priced(len(portfolio.unpriced_legs)),
            carry_budget=basis.carry_budget,
        )
    ids = {leg.position_id for leg in rolled}
    staying = [p for p in portfolio.positions if p.position_id not in ids]
    needed = basis.required_crash_offset - crash_hedge_value(
        portfolio,
        shock=basis.shock,
        positions=staying,
    )
    each = (
        crash_hedge_value(portfolio, shock=basis.shock, positions=new_legs)
        / anchor_quantity
    )
    if each <= 0.0:
        return _Sized(
            gap="the new legs add no value in the crash",
            carry_budget=basis.carry_budget,
        )
    return _Sized(
        contracts=max(0, math.ceil(needed / each)),
        carry_budget=basis.carry_budget,
    )


def price_roll_target(  # pylint: disable=too-many-arguments,too-many-locals  # one roll's full context
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    *,
    held: Sequence[OptionPosition],
    anchor: OptionPosition,
    strikes: Mapping[str, float],
    expiry: date,
) -> RollTarget:
    """Price and size the roll of one structure to *expiry*.

    Args:
        portfolio: The priced book.
        ips_config: The program's policy.
        held: Every lot of the structure, none of them expired or unpriced.
        anchor: The long put the roll is planned around, one of *held*.
        strikes: The new strike of each lot, by position id.
        expiry: The later expiry.

    Returns:
        The target. Where the chain cannot price a new leg it carries the
        strikes and says why there is no cost. Never raises: this is on the
        digest's build path.

    """
    legs = _target_legs(held, strikes)
    unpriced = RollTarget(
        expiry=expiry,
        legs=legs,
        held_contracts=abs(anchor.quantity),
        chain_session=portfolio.chain_session,
    )
    try:
        priced = [
            _new_leg(portfolio, lot, leg, expiry)
            for lot, leg in zip(held, legs, strict=True)
        ]
        new_legs = [position for position, _ in priced]
        premium = sum(
            p.option.price() * p.quantity * p.contract_size for p in new_legs
        )
        close = sum(
            p.option.price() * p.quantity * p.contract_size
            for p in held
            if not is_expired(p, valuation_date=portfolio.valuation_date)
        )
        carry = -sum(
            p.option.theta() * p.quantity * p.contract_size for p in new_legs
        ) * (const.DAYS_PER_YEAR)
        sized = _sized(
            portfolio,
            ips_config,
            rolled=held,
            new_legs=new_legs,
            anchor_quantity=abs(anchor.quantity),
        )
    except UnmeasuredVolError as exc:
        return replace(unpriced, gap=roll_cost_gap(exc))
    except Exception:  # pylint: disable=broad-exception-caught  # contained: said as unmeasured
        _logger.exception("pricing a time roll's later expiry failed")
        return replace(unpriced, gap="it could not be worked out; see the log")
    scale = (
        None
        if sized.contracts is None
        else sized.contracts / abs(anchor.quantity)
    )
    origins = {
        portfolio.leg_origins[lot.position_id]
        for lot in held
        if lot.position_id in portfolio.leg_origins
    }
    return replace(
        unpriced,
        sized_contracts=sized.contracts,
        sized_gap=sized.gap,
        carry_budget=sized.carry_budget,
        net_cost=premium - close,
        net_cost_sized=None if scale is None else premium * scale - close,
        annual_carry=carry,
        annual_carry_sized=None if scale is None else carry * scale,
        vol_origin=max(
            (origin for _, origin in priced),
            key=_DIRECTNESS.index,
        ),
        close_origins=tuple(sorted(origins)),
    )


def _strikes(target: RollTarget) -> str:
    """Name the new strikes, each by side when there is more than one."""
    if len(target.legs) == 1:
        return f"strike {format_index(target.legs[0].strike)}"
    return "strikes " + ", ".join(
        f"{'short' if leg.held_quantity < 0 else 'long'} "
        f"{leg.option_type.value} {format_index(leg.strike)}"
        for leg in target.legs
    )


def target_line(target: RollTarget) -> str:
    """Say a time roll's target in the words every surface prints."""
    line = _figures(target)
    return line if target.note is None else f"{line} {target.note}"


def _figures(target: RollTarget) -> str:
    to = (
        "a later expiry"
        if target.expiry is None
        else f"the {format_date(target.expiry)} expiry"
    )
    if target.net_cost is None:
        at = f" at {_strikes(target)}" if target.legs else ""
        return f"To {to}{at}: cost {NOT_MEASURED}, {target.gap}."
    resize = "If you also resize to the covering count (the decision above)"
    if target.sized_contracts is None or target.net_cost_sized is None:
        sized = (
            f"{resize}: the count that covers the crash offset is "
            f"{NOT_MEASURED}, {target.sized_gap}"
        )
    elif target.sized_contracts == 0:
        sized = (
            "No resize is needed to cover the crash offset: the other lots "
            "already do"
        )
    else:
        sized = (
            f"{resize}: "
            f"{format_count(target.sized_contracts, 'contract')}, about "
            f"{format_money(target.net_cost_sized, signed=True)}"
        )
    source = (
        ""
        if target.vol_origin is None
        else f", {vol_origin_words(target.vol_origin)}"
    )
    session = (
        "the chain"
        if target.chain_session is None
        else f"the {format_date(target.chain_session)} close"
    )
    return (
        f"To {to} at {_strikes(target)}: Roll as held: "
        f"{format_count(target.held_contracts, 'contract')}, about "
        f"{format_money(target.net_cost, signed=True)}. {sized}. Before fees, "
        f"+ is paid; priced from {session}{source}."
    )


def _carry(annual: float) -> str:
    """Say a year's carry: what it costs, or that it is earned instead."""
    amount = format_money(abs(annual))
    return f"{amount} earned" if round(annual) < 0 else amount


def target_detail(target: RollTarget) -> str:
    """Say what the Roll plan adds to :func:`target_line`: the carry."""
    if target.net_cost is None or target.annual_carry is None:
        return ""
    carry = f"{_carry(target.annual_carry)} as held"
    if target.annual_carry_sized is not None and target.sized_contracts:
        carry += f", {_carry(target.annual_carry_sized)} at the covering count"
    budget = (
        ""
        if target.carry_budget is None
        else (
            f" (the whole book's annual budget is "
            f"{format_money(target.carry_budget)})"
        )
    )
    note = "" if target.sized_contracts is None else f" {GROSS_SIZING_NOTE}"
    return f"Annual carry of the new legs: {carry}{budget}.{note}"
