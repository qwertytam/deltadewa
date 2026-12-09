"""Build a scenario-local repricing snapshot for the monitor's explorer.

Ties CrashShock, the all-legs crash repricers, and the carry/budget
comparison into the one dataclass the monitor page's two-knob-plus-quantity
scenario explorer (M2.4, app/ layer, not built yet) will render. UI-free —
returns every number the page needs to print; the page must not recompute
any of them.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from deltadewa.analysis.base import PortfolioAnalyzer
from deltadewa.analysis.carry import CarryBudgetStatus, carry_vs_budget
from deltadewa.analysis.crash_repricing import (
    CrashShock,
    crash_hedge_value,
    crash_value_curve,
    hedge_value,
    underlying_pnl,
)
from deltadewa.analysis.hedge_efficiency import (
    HedgeEfficiency,
    hedge_efficiency,
)
from deltadewa.analysis.maturity import MaturityBuckets

if TYPE_CHECKING:
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio


@dataclass(frozen=True)
class ScenarioResult:
    """Every number the monitor's scenario explorer prints.

    Attributes:
        spot_pct: The scenario's spot move, signed percent (echoed back).
        vol_points: The scenario's additive vol bump, in vol points (echoed
            back).
        quantity: The scenario's underlying share quantity (echoed back;
            may differ from the portfolio's stored quantity).
        hedge_value_today: All-legs option value at today's spot/vol.
        hedge_value_shocked: All-legs option value at the scenario shock.
        hedge_gain: ``hedge_value_shocked - hedge_value_today``.
        underlying_loss: Scenario-local underlying P&L under the same spot
            move (see
            :func:`~deltadewa.analysis.crash_repricing.underlying_pnl`).
        net: ``hedge_gain + underlying_loss``, or ``None`` when the scenario
            holds no underlying: there is nothing to net the hedge against,
            and the hedge's gain alone is not "hedge and underlying
            together" (#591).
        offset_ratio: ``hedge_gain / abs(underlying_loss)``, or ``None``
            when ``underlying_loss == 0`` (undefined, not zero).
        book_notional: ``abs(quantity) * spot_price`` — the scenario book,
            not the stored one.
        carry: Carry cost vs. the IPS annual budget, measured against
            ``book_notional`` (so the quantity dial moves this even though
            it doesn't move ``hedge_value_*``).
        unpriced_lots: How many held lots nothing prices. While it is not
            zero every figure here leaves them out, so ``carry.within_budget``
            and ``efficiency``'s ratio and verdict are ``None``.
        efficiency: ``hedge_gain`` per dollar of annual carry, read against
            the IPS band (handbook Part X #5/#15 — `HER Metric
            <https://qwertytam.github.io/deltadewa-handbook/0.1/part-6/hedge-efficiency-ratio/#her-metric>`_
            / `Mathematical Definition of the Ratio
            <https://qwertytam.github.io/deltadewa-handbook/0.1/part-6/hedge-efficiency-ratio/#mathematical-definition-of-the-ratio>`_
            — see :mod:`deltadewa.analysis.hedge_efficiency`).
            **Scenario-local**,
            like everything else here: at the IPS default dials this is the
            handbook's figure, but the spot dial moves ``hedge_gain``, so at
            a shallower shock it is a smaller ratio about a smaller move.
            Unaffected by the quantity dial, which moves neither term.
            Both links are pinned to handbook version 0.1, because "this is
            the handbook's figure" is a claim about a particular definition
            and has to keep naming the one it was checked against. Drop the
            ``/0.1/`` segment for the current pages.

    """

    spot_pct: float
    vol_points: float
    quantity: float
    hedge_value_today: float
    hedge_value_shocked: float
    hedge_gain: float
    underlying_loss: float
    net: float | None
    offset_ratio: float | None
    book_notional: float
    carry: CarryBudgetStatus
    efficiency: HedgeEfficiency
    unpriced_lots: int


class AnchorDials(NamedTuple):
    """The scenario dials at the IPS anchor: where every surface starts (#442).

    ``/monitor``'s opening render, its Reset button, and the scorecard the
    ladder composer grades with all begin here, so their efficiency figures
    are the same number at defaults. Before this the three each read
    ``ips_config.convexity`` for themselves and nothing asserted they agreed.

    Attributes:
        spot_pct: The IPS crash depth, signed percent.
        vol_points: The IPS crash vol shock, in vol points.
        quantity: The book's own underlying quantity.

    """

    spot_pct: float
    vol_points: float
    quantity: float


def ips_anchor_dials(
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
) -> AnchorDials:
    """Return the dials that put :func:`build_scenario` at the IPS anchor."""
    convexity = ips_config.convexity
    return AnchorDials(
        spot_pct=convexity.crash_scenario_pct,
        vol_points=convexity.crash_vol_shock,
        quantity=portfolio.underlying_quantity,
    )


def build_scenario(
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    *,
    spot_pct: float,
    vol_points: float,
    quantity: float,
) -> ScenarioResult:
    """Reprice the hedge at a scenario-local (spot, vol, quantity) point.

    Builds ``CrashShock.from_ips(ips_config.convexity)`` with
    ``crash_vol_shock`` replaced by *vol_points*, re-aimed at *spot_pct* via
    :meth:`CrashShock.at_pct`, then reprices via the shock's own
    :meth:`CrashShock.to_shock` / :meth:`CrashShock.vol_mapping` pair (never
    a raw ``MarketShock`` assembled by hand) — so that at
    ``spot_pct == ips_config.convexity.crash_scenario_pct`` and
    ``vol_points == ips_config.convexity.crash_vol_shock`` this reproduces
    :func:`~deltadewa.analysis.crash_repricing.crash_hedge_value` to the
    cent (the same guarantee M2.1 pinned between the crash gauge and any
    surface reproducing it).

    Args:
        portfolio: Portfolio to evaluate. Never mutated.
        ips_config: Hedge program policy — supplies the crash basis
            (skew/vol shape) and the carry budget.
        spot_pct: Scenario spot move, signed percent (e.g. ``-25.0``).
        vol_points: Scenario additive vol bump, in vol points (e.g.
            ``0.15``), replacing the IPS's own ``crash_vol_shock``.
        quantity: Scenario-local underlying share quantity — independent of
            ``portfolio.underlying_quantity``.

    Returns:
        Every number the scenario explorer needs to render.

    """
    base_shock = CrashShock.from_ips(ips_config.convexity)
    shock = dataclasses.replace(
        base_shock,
        crash_vol_shock=vol_points,
    ).at_pct(spot_pct)

    hedge_today = hedge_value(portfolio)
    hedge_shocked = crash_hedge_value(portfolio, shock=shock)
    hedge_gain = hedge_shocked - hedge_today

    underlying_loss = underlying_pnl(
        quantity=quantity,
        spot_price=portfolio.spot_price,
        spot_shock=shock.crash_move,
    )
    net = _net(hedge_gain, underlying_loss, quantity=quantity)
    offset_ratio = (
        hedge_gain / abs(underlying_loss) if underlying_loss != 0 else None
    )

    book_notional = abs(quantity) * portfolio.spot_price
    theta_annual: float = PortfolioAnalyzer(
        portfolio,
    ).calculate_carry_metrics(
        MaturityBuckets.from_ips(ips_config.maturity_buckets),
    )["total_theta_annual"]
    carry = carry_vs_budget(
        theta_annual=theta_annual,
        book_notional=book_notional,
        budget_annual_pct=ips_config.budget.annual_carry_pct,
    )
    # Dollar form of the handbook's convexity/carry ratio. Identical to the
    # percentage form (crash_convexity_pct / carry_pct_of_notional) only at
    # the IPS anchor dials (``ips_anchor_dials``): the quantity dial must sit
    # at portfolio.underlying_quantity, so both percentages normalize by this
    # same book_notional, and the spot and vol dials at the IPS crash, so
    # hedge_gain is the figure the strip grades. #442 pins it at the anchor.
    # The ratio is payoff per dollar *spent*: a book that earns theta spends
    # nothing, so its carry is zero and the ratio is unmeasured, never an
    # ATTRACTIVE grade for a hedge with no cost to divide by (#588).
    efficiency = hedge_efficiency(
        crash_payoff=hedge_gain,
        annual_carry=max(-theta_annual, 0.0),
        band_min_ratio=ips_config.convexity.efficiency_min_ratio,
        band_max_ratio=ips_config.convexity.efficiency_max_ratio,
    )
    unpriced = len(portfolio.unpriced_legs)
    if unpriced:
        # Both graded readings need the whole hedge. The dollar figures stay,
        # labelled partial by whoever shows them.
        carry = dataclasses.replace(carry, within_budget=None)
        efficiency = dataclasses.replace(efficiency, ratio=None, verdict=None)

    return ScenarioResult(
        spot_pct=spot_pct,
        vol_points=vol_points,
        quantity=quantity,
        hedge_value_today=hedge_today,
        hedge_value_shocked=hedge_shocked,
        hedge_gain=hedge_gain,
        underlying_loss=underlying_loss,
        net=net,
        offset_ratio=offset_ratio,
        book_notional=book_notional,
        carry=carry,
        efficiency=efficiency,
        unpriced_lots=unpriced,
    )


# Below this shock magnitude the underlying hasn't moved enough for
# hedge_gain / abs(underlying_loss) to mean anything — a materiality gate on
# shock_pct rather than a dollar threshold, since underlying_loss's dollar
# magnitude scales with book size but "close enough to zero shock to blow up
# the ratio" does not. Combined (see build_scenario_curve) with an exact
# loss != 0 guard, matching build_scenario's own, for the zero-quantity case
# where the loss is zero at every shock, not just near zero shock.
_OFFSET_RATIO_MATERIAL_SHOCK_PCT = 1.0


@dataclass(frozen=True)
class ScenarioCurvePoint:
    """One point of the monitor's four-series scenario curve.

    Sign convention matches :class:`ScenarioResult`: ``underlying_loss`` is
    signed P&L (negative on a down move, per
    :func:`~deltadewa.analysis.crash_repricing.underlying_pnl`), and ``net``
    is ``hedge_gain + underlying_loss`` on that same convention — negative is
    a net loss, positive is a net gain, at every point on the curve, not just
    the dial's own point.

    Attributes:
        shock_pct: This point's signed spot shock, percent.
        shocked_spot_price: ``portfolio.spot_price * (1 + shock_pct / 100)``
            — the spot level this point represents.
        hedge_value: All-legs option value repriced at this shock (dollars;
            the same quantity
            :func:`~deltadewa.analysis.crash_repricing.crash_value_curve`
            returns — a level, not a change from today).
        underlying_loss: Scenario-local underlying P&L at this shock and
            *quantity* (signed; negative on a down move).
        net: ``hedge_gain + underlying_loss``, where ``hedge_gain`` is this
            point's ``hedge_value`` minus the unshocked hedge value; ``None``
            for a scenario with no underlying (#591).
        offset_ratio: ``hedge_gain / abs(underlying_loss)``, or ``None`` when
            the loss is exactly zero (e.g. a zero-quantity scenario, matching
            :func:`build_scenario`'s own guard) or when
            ``abs(shock_pct) < _OFFSET_RATIO_MATERIAL_SHOCK_PCT`` — never a
            divide-by-near-zero spike.

    """

    shock_pct: float
    shocked_spot_price: float
    hedge_value: float
    underlying_loss: float
    net: float | None
    offset_ratio: float | None


def _net(
    hedge_gain: float,
    underlying_loss: float,
    *,
    quantity: float,
) -> float | None:
    """Return the hedge and underlying together, or ``None`` with no shares.

    The net-loss compliance row reads unmeasured for a book with no
    underlying (#547), and so does this: a hedge's gain alone is not a net.
    """
    if quantity == 0:
        return None
    return hedge_gain + underlying_loss


def build_scenario_curve(
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    *,
    vol_points: float,
    quantity: float,
    shock_range: tuple[float, float] = (-40.0, 10.0),
    n_points: int = 25,
) -> list[ScenarioCurvePoint]:
    """Build the monitor's four-series scenario curve across a shock sweep.

    Reuses :func:`~deltadewa.analysis.crash_repricing.crash_value_curve` for
    the repricing sweep itself — same grid, same basis construction as
    :func:`build_scenario`'s single point — so ``hedge_value`` here is
    identical to what that function already returns at each grid point, not
    a second repricing pass.

    Args:
        portfolio: Portfolio to evaluate. Never mutated.
        ips_config: Hedge program policy — supplies the crash basis
            (skew/vol shape).
        vol_points: Scenario additive vol bump, in vol points, replacing the
            IPS's own ``crash_vol_shock`` — same units as
            :func:`build_scenario`'s ``vol_points``.
        quantity: Scenario-local underlying share quantity — independent of
            ``portfolio.underlying_quantity``.
        shock_range: (min_shock_pct, max_shock_pct) bounding the grid; passed
            through to ``crash_value_curve``.
        n_points: Number of evenly-spaced grid points; passed through to
            ``crash_value_curve``.

    Returns:
        One :class:`ScenarioCurvePoint` per grid point, sorted ascending
        (matching ``crash_value_curve``'s own sort order).

    """
    base_shock = dataclasses.replace(
        CrashShock.from_ips(ips_config.convexity),
        crash_vol_shock=vol_points,
    )
    hedge_today = hedge_value(portfolio)
    value_curve = crash_value_curve(
        portfolio,
        shock=base_shock,
        shock_range=shock_range,
        n_points=n_points,
    )

    points: list[ScenarioCurvePoint] = []
    for pct, hedge_val in value_curve:
        hedge_gain = hedge_val - hedge_today
        spot_shock = pct / 100.0
        loss = underlying_pnl(
            quantity=quantity,
            spot_price=portfolio.spot_price,
            spot_shock=spot_shock,
        )
        net = _net(hedge_gain, loss, quantity=quantity)
        offset_ratio = (
            hedge_gain / abs(loss)
            if loss != 0 and abs(pct) >= _OFFSET_RATIO_MATERIAL_SHOCK_PCT
            else None
        )
        points.append(
            ScenarioCurvePoint(
                shock_pct=pct,
                shocked_spot_price=portfolio.spot_price * (1.0 + spot_shock),
                hedge_value=hedge_val,
                underlying_loss=loss,
                net=net,
                offset_ratio=offset_ratio,
            ),
        )
    return points
