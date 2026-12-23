"""Staged hedge-gain monetization planner.

Handbook Part VIII, `Typical Monetization Triggers
<https://qwertytam.github.io/deltadewa-handbook/part-8/typical-monetization-triggers/>`_.

Evaluates the IPS monetization schedule against the current hedge book and
produces a recommended sell programme.  No positions are altered; every
output is advisory.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from deltadewa.analysis.convexity_band import UNMEASURED_NOT_BREACHING
from deltadewa.analysis.market_environment import RegimeLabel
from deltadewa.analysis.priced_book import lots_not_priced
from deltadewa.analysis.vocabulary import say
from deltadewa.constants import OptionType
from deltadewa.formatters.values import plural_phrase

if TYPE_CHECKING:
    from deltadewa.analysis.market_environment import MarketEnvironment
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.portfolio.position import OptionPosition


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MonetizationStepStatus:
    """One IPS schedule step annotated with its trigger status.

    Attributes:
        gain_pct: Threshold gain at which this step activates (mirrors
            ``IpsMonetizationStep.gain_pct``).
        sell_pct: Fraction of hedge value to sell at this step (mirrors
            ``IpsMonetizationStep.sell_pct``).
        triggered: ``True`` when current hedge gain >= gain_pct.
        cumulative_sell_value: Dollars sold if every triggered step
            through and including this one fires — the running total
            of ``sell_pct`` across triggered steps so far, times the
            current long-put mark, the same computation
            :attr:`MonetizationPlan.value_to_harvest` makes at plan
            granularity (#327). Chosen over a marginal (this-step-alone)
            figure because it reconciles directly against that existing
            summary line rather than sitting beside it in a different
            convention. ``0.0`` when this step hasn't triggered, or when
            ``gain_basis`` is not ``"paid"`` (no triggers fire without a
            known gain).

    """

    gain_pct: float
    sell_pct: float
    triggered: bool
    cumulative_sell_value: float


@dataclass(frozen=True)
class MonetizationPlan:
    """Advisory monetization programme at current hedge gain.

    Everything here is a recommendation based on the current mark — no
    positions have been altered.

    Attributes:
        current_gain_pct: Weighted gain of long protective puts vs. their
            cost basis, or ``None`` when cost basis is unknown.
        steps: Each IPS schedule step with its trigger status.
        recommended_cumulative_sell_pct: Sum of sell_pct for all triggered
            steps, capped at 100.
        value_to_harvest: recommended_cumulative_sell_pct / 100 times the
            current long-put mark (dollars).
        remaining_sell_capacity: Sum of sell_pct for untriggered steps;
            headroom still available in the IPS schedule.
        gain_basis: ``"paid"`` when all relevant legs have entry_premium;
            ``"unknown"`` when cost basis is missing for one or more long
            puts; ``"unpriced"`` when a held long put is not priced;
            ``"no_long_put"`` when the book holds none, so there is no
            hedge gain to measure (#589).
        vol_spike_context: Optional note added when market_env.regime_label
            is HIGH, flagging that elevated vol may argue for harvesting
            sooner.

    """

    current_gain_pct: float | None
    steps: list[MonetizationStepStatus]
    recommended_cumulative_sell_pct: float
    value_to_harvest: float
    remaining_sell_capacity: float
    gain_basis: Literal["paid", "unknown", "unpriced", "no_long_put"]
    vol_spike_context: str | None
    unpriced_long_puts: int = 0

    @property
    def unevaluated_reason(self) -> str | None:
        """Why the gain and schedule are not evaluated, or ``None``."""
        if self.gain_basis == "unpriced":
            count = self.unpriced_long_puts
            held = plural_phrase(count, "a held long put", "held long puts")
            return (
                f"{lots_not_priced(count)} ({held}), so hedge gain over the "
                "rest is not the hedge's, and this monetization schedule is "
                f"not evaluated. {UNMEASURED_NOT_BREACHING}"
            )
        if self.gain_basis == "no_long_put":
            return (
                "The book holds no long put, so there is no hedge gain to "
                "measure and no monetization schedule to evaluate."
            )
        if self.gain_basis == "unknown":
            return (
                "No entry price is recorded for the protective puts, so "
                "hedge gain — and this monetization schedule — can't be "
                "evaluated."
            )
        return None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _long_protective_puts(portfolio: OptionPortfolio) -> list[OptionPosition]:
    """Return long put positions from *portfolio*."""
    return [
        p
        for p in portfolio.positions
        if p.quantity > 0 and p.option.option_type == OptionType.PUT
    ]


def _unpriced_long_puts(portfolio: OptionPortfolio) -> int:
    """Count the held long puts nothing prices."""
    return sum(
        1
        for leg in portfolio.unpriced_legs
        if leg.quantity > 0 and leg.option_type == OptionType.PUT
    )


# ---------------------------------------------------------------------------
# Public functions
# ---------------------------------------------------------------------------


def compute_hedge_gain_pct(portfolio: OptionPortfolio) -> float | None:
    """Compute the weighted gain% of the long protective put legs.

    Gain is measured against the aggregate cost basis using
    ``entry_premium``.  Returns ``None`` (degrades gracefully) when there
    are no long put legs or any such leg is missing ``entry_premium`` —
    never raises.

    Args:
        portfolio: Live portfolio whose positions are inspected.

    Returns:
        Gain percentage relative to aggregate cost basis, or ``None`` when
        cost basis cannot be determined for all relevant legs.

    """
    legs = _long_protective_puts(portfolio)
    if not legs or _unpriced_long_puts(portfolio):
        return None
    if any(p.entry_premium is None for p in legs):
        return None
    total_cost = sum(
        ep * p.quantity * p.contract_size
        for p in legs
        if (ep := p.entry_premium) is not None
    )
    if math.isclose(total_cost, 0.0, abs_tol=1e-9):
        return None
    total_mark = sum(p.position_value() for p in legs)
    return (total_mark - total_cost) / total_cost * 100.0


def build_monetization_plan(
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    *,
    market_env: MarketEnvironment | None = None,
) -> MonetizationPlan:
    """Build an advisory monetization programme at the current hedge gain.

    Marks each IPS schedule step as triggered when the current gain
    percentage meets or exceeds its threshold, sums the triggered sell
    percentages into a cumulative recommendation, and values the harvest
    against the current long-put mark.  Everything is advisory; no
    positions are altered.

    Args:
        portfolio: Live portfolio supplying current marks and cost basis.
        ips_config: Policy parameters including the monetization schedule.
        market_env: Optional market environment.  When provided and
            ``regime_label`` is ``RegimeLabel.HIGH``, a vol-spike context
            note is added to the plan.

    Returns:
        :class:`MonetizationPlan` describing the recommended sell programme.

    """
    legs = _long_protective_puts(portfolio)
    unpriced = _unpriced_long_puts(portfolio)
    gain_basis: Literal["paid", "unknown", "unpriced", "no_long_put"] = (
        "unknown"
    )
    if unpriced:
        gain_basis = "unpriced"
    elif not legs:
        gain_basis = "no_long_put"
    elif all(p.entry_premium is not None for p in legs):
        gain_basis = "paid"
    current_gain_pct = compute_hedge_gain_pct(portfolio)
    current_hedge_mark = sum(p.position_value() for p in legs)

    # Running total, not a per-step marginal figure: each triggered
    # step's cumulative_sell_value is priced off the sum of sell_pct
    # for every triggered step up to and including it, so the last
    # triggered step in the schedule reconciles exactly against
    # value_to_harvest below (#327) -- both cap the same way, at the
    # same 100.0 ceiling.
    running_sell_pct = 0.0
    steps: list[MonetizationStepStatus] = []
    for step in ips_config.monetization.schedule:
        triggered = (
            current_gain_pct is not None and current_gain_pct >= step.gain_pct
        )
        cumulative_sell_value = 0.0
        if triggered:
            running_sell_pct = min(100.0, running_sell_pct + step.sell_pct)
            cumulative_sell_value = (
                running_sell_pct / 100.0 * current_hedge_mark
            )
        steps.append(
            MonetizationStepStatus(
                gain_pct=step.gain_pct,
                sell_pct=step.sell_pct,
                triggered=triggered,
                cumulative_sell_value=cumulative_sell_value,
            ),
        )

    recommended_cumulative_sell_pct = min(
        100.0,
        sum(s.sell_pct for s in steps if s.triggered),
    )
    value_to_harvest = (
        recommended_cumulative_sell_pct / 100.0 * current_hedge_mark
    )
    remaining_sell_capacity = sum(s.sell_pct for s in steps if not s.triggered)

    vol_spike_context: str | None = None
    if market_env is not None and market_env.regime_label == RegimeLabel.HIGH:
        vol_spike_context = (
            f"Vol spike detected (VIX regime: {say(RegimeLabel.HIGH)})"
            " — consider harvesting gains promptly."
        )

    return MonetizationPlan(
        current_gain_pct=current_gain_pct,
        steps=steps,
        recommended_cumulative_sell_pct=recommended_cumulative_sell_pct,
        value_to_harvest=value_to_harvest,
        remaining_sell_capacity=remaining_sell_capacity,
        gain_basis=gain_basis,
        unpriced_long_puts=unpriced,
        vol_spike_context=vol_spike_context,
    )
