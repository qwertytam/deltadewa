"""Health metrics mixin for portfolio analysis."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from deltadewa import constants as const
from deltadewa.analysis.crash_repricing import (
    CrashShock,
    crash_convexity_pct,
    is_expiry_reached,
)
from deltadewa.clock import days_between

if TYPE_CHECKING:
    from deltadewa.portfolio.core import OptionPortfolio

# Vol-regime rank window. The normalization band (decimal implied vol) is
# the IPS ``market_environment.vol_regime_low``/``_high``: no band literal
# lives here, and callers pass the policy value in.
VOL_REGIME_LOOKBACK_DAYS: Final[int] = 252

# Returned by ``calculate_convexity_cliff_days`` when the book holds no long
# puts, i.e. there is no convexity to decay and the metric does not apply. Named
# so consumers test for "not applicable" instead of comparing against a literal;
# it is a sentinel, not a runway of 999 days, and must never be rendered as one.
NO_LONG_PUTS_CLIFF_DAYS: Final[int] = 999


@dataclass(frozen=True)
class CliffLeg:
    """A long put the convexity runway is measured from."""

    position_id: str
    structure_id: str | None
    quantity: float
    strike: float
    expiry: date


@dataclass(frozen=True)
class ConvexityCliff:
    """How long before the nearest long put enters its high-gamma region.

    Attributes:
        days: The runway, zero once inside.
        nearest: The live long puts at the soonest expiry.

    """

    days: int
    nearest: tuple[CliffLeg, ...] = ()


class VolRegimeBasis(StrEnum):
    """How a vol-regime figure was derived.

    Distinguishes an honest percentile from the min-max fallback so no caller
    can present a normalized number as a percentile it never computed.
    """

    PERCENTILE = "percentile"
    """True rank of current vol against a VIX history distribution."""
    NORMALIZED = "normalized"
    """Min-max normalization between the historical band — NOT a percentile."""


@dataclass(frozen=True)
class VolRegime:
    """A vol-regime reading and the basis it was computed on.

    Attributes:
        value: Regime figure on a 0-100 scale (0 = cheap, 100 = expensive).
        basis: Whether ``value`` is a true percentile or a normalized figure.
        lookback_days: Rank window in trading days when
            ``basis is VolRegimeBasis.PERCENTILE``; ``None`` for the normalized
            fallback (a normalized figure has no lookback).
        sample_size: Number of historical observations ranked against when
            ``basis is VolRegimeBasis.PERCENTILE``; ``None`` otherwise.

    """

    value: float
    basis: VolRegimeBasis
    lookback_days: int | None
    sample_size: int | None


def _normalized_vol_regime(
    current_vol: float,
    low: float,
    high: float,
) -> float:
    """Min-max normalize *current_vol* into 0-100 between *low* and *high*.

    This is the legacy figure: linear interpolation between a hardcoded band,
    clamped to [0, 100]. It is NOT a percentile — it is only ever returned
    labelled ``VolRegimeBasis.NORMALIZED``.
    """
    if current_vol <= low:
        return 0.0
    if current_vol >= high:
        return 100.0
    return (current_vol - low) / (high - low) * 100.0


def compute_vol_regime(
    current_vol: float,
    *,
    vix_history: Sequence[float] | None,
    normalized_low: float,
    normalized_high: float,
    lookback_days: int = VOL_REGIME_LOOKBACK_DAYS,
) -> VolRegime:
    """Rank *current_vol* against VIX history, or normalize honestly.

    When *vix_history* is non-empty, computes a **true** percentile: the
    fraction of the last *lookback_days* VIX closes at or below *current_vol*,
    scaled to 0-100 (inclusive ``<=`` rank, the same convention as
    ``MarketDataProvider.get_skew_percentile``). When it is ``None`` or empty
    — the offline/no-history case — falls back to min-max normalization
    between *normalized_low*/*normalized_high* and labels it
    ``VolRegimeBasis.NORMALIZED`` so it is never mistaken for a percentile.

    Args:
        current_vol: Current implied volatility as a decimal (e.g. ``0.20``).
        vix_history: Historical VIX closes in **vol points** (e.g. ``20.0``),
            as returned by ``MarketDataProvider.get_vix_history``. ``None`` or
            empty selects the normalized fallback.
        normalized_low: Historical low vol (decimal) for the fallback.
        normalized_high: Historical high vol (decimal) for the fallback.
        lookback_days: Number of trailing observations to rank against.

    Returns:
        A ``VolRegime`` carrying the figure and its basis.

    """
    if vix_history:
        # VIX history is in points; convert to decimal to match current_vol.
        window = [level / 100.0 for level in list(vix_history)[-lookback_days:]]
        at_or_below = sum(1 for level in window if level <= current_vol)
        percentile = at_or_below / len(window) * 100.0
        return VolRegime(
            value=percentile,
            basis=VolRegimeBasis.PERCENTILE,
            lookback_days=lookback_days,
            sample_size=len(window),
        )
    normalized = _normalized_vol_regime(
        current_vol,
        normalized_low,
        normalized_high,
    )
    return VolRegime(
        value=normalized,
        basis=VolRegimeBasis.NORMALIZED,
        lookback_days=None,
        sample_size=None,
    )


def delta_deviation_from_target(
    net_delta: float,
    underlying_qty: float,
    target_delta_ratio_pct: float,
) -> float | None:
    """Signed deviation of net delta from a target net-delta ratio.

    Renamed from ``delta_drift_from_target`` (4.2, #335): "Delta Drift" is the
    handbook's own name for a different figure — Part X §13's
    Δ(spot -5%) - Δ(spot now) (see ``scenarios.calculate_delta_drift``,
    ``/design``'s "Delta drift" panel). This function computes something the
    handbook does not name at all: how far net delta has wandered from the
    program's *intended* net-delta-to-equity ratio. The two panels sharing
    one label on ``/design`` was the actual bug #335 reported; this rename is
    half the fix (the other half is the ``triggers.delta_drift_*`` IPS keys,
    also renamed to ``delta_ratio_deviation_*``).

    A tail-hedged book is deliberately net long, so deviation is measured
    against a stated ``target_delta_ratio_pct`` (the intended
    net-delta-to-equity ratio, e.g. ``90.0``) rather than against full
    delta-neutrality. This is the single definition shared by the health
    gauge (:meth:`HealthMixin.calculate_delta_ratio_deviation_pct`) and the
    trigger (``hedge_triggers.evaluate_hedge_trigger_set``).

    Args:
        net_delta: Net portfolio delta (options + underlying).
        underlying_qty: Equity/underlying quantity being hedged.
        target_delta_ratio_pct: Intended net-delta-to-equity ratio, as a percent
            (single-sourced from ``IpsTriggers.target_delta_ratio_pct``).

    Returns:
        Signed deviation from target in percentage points (0 = at target,
        positive = under-hedged / more net long, negative = over-hedged), or
        ``None`` when ``underlying_qty`` is unset — the ratio is then undefined
        and the metric is reported unavailable, never a fabricated ``0.0``.

    """
    if underlying_qty == 0:
        return None
    return net_delta / underlying_qty * 100.0 - target_delta_ratio_pct


class HealthMixin:
    """Mixin for portfolio health metrics calculation.

    Provides methods for calculating various hedge health metrics including
    carry, convexity, vega sufficiency, delta ratio deviation, and overall
    health scores.
    """

    if TYPE_CHECKING:
        portfolio: "OptionPortfolio"

    def calculate_net_carry_pct(self) -> float | None:
        """Calculate net carry (theta) as annualized % of underlying value.

        .. note::

           **No product consumer since Stage 4.3.** Its last caller was
           ``calculate_health_metrics`` → ``widgets/health_dashboard.py``,
           the Jupyter gauge wall, deleted with the notebooks; that
           aggregator was itself retired in #435 (it had no caller of its
           own). Kept —
           deliberately, on the same reasoning as
           ``analysis/crash_payoff.crash_scenario_table`` — because it is a
           real metric with no Dash home, not scaffolding: re-deriving it
           later is work, and it stays unit-tested meanwhile. It is *not*
           the carry number ``/monitor`` shows; that is
           ``analysis/carry.carry_vs_budget``, which reads the net cost
           against notional (|underlying| x spot), not the signed value.
           See ``docs/part-x-coverage.md``, "Stage 4.3".

        Returns:
            Annualized theta as percentage of underlying value (positive =
            earning carry, negative = paying carry), or ``None`` when the
            underlying position is unset — the ratio is then undefined and the
            metric is reported unavailable, never a fabricated ``0.0``.

        """
        stats = self.portfolio.summary_stats()
        daily_theta = stats["total_theta"]
        underlying_value = abs(stats["total_underlying_value"])

        if underlying_value == 0:
            return None

        # Annualize and convert to percentage
        annual_theta = daily_theta * const.DAYS_PER_YEAR
        return float((annual_theta / underlying_value) * 100)

    def calculate_crash_convexity_pct(
        self,
        shock: CrashShock,
    ) -> float | None:
        """Calculate crash convexity, hedge-only and repriced (§1-3).

        Repriced, hedge-only value change of the option legs at the crash
        state, as a percentage of the protected book. The underlying / equity
        position is excluded from both terms, the legs are repriced at the
        crash spot and shocked vol (full option value, not intrinsic, not
        value at expiry), and the valuation date does not advance. See
        ``docs/repricing-methodology.md``.

        A positive value means the hedge gains value in a crash.

        Args:
            shock: The crash basis — depth, flat vol bump, and wing steepening
                with its anchor. **Required, with no default**, and every
                caller (this gauge, the scenario table, and the roll trigger)
                builds it with ``CrashShock.from_ips`` so no site can reprice
                against a different crash state than the others. Note the
                target band is *not* on it: read that from ``IpsConvexity``.

        Returns:
            Hedge-only crash convexity as a percentage of the protected book
            (``abs(underlying_quantity * spot)``), or ``None`` when the book
            is empty: the ratio is undefined, which is unmeasured, not a
            measured ``0.0`` (#433).

        """
        return crash_convexity_pct(self.portfolio, shock=shock)

    def calculate_vega_sufficiency_pct(
        self,
        vol_shock_points: float = 10.0,
    ) -> float | None:
        """Calculate vega sufficiency: Portfolio % impact per vol shock.

        Shows how much the portfolio value changes for a vol point increase.
        High absolute values indicate significant volatility exposure.

        Args:
            vol_shock_points: Volatility shock in points (default: 10.0)

        Returns:
            Percentage change in portfolio value per vol point shock, or
            ``None`` when the book has no value to normalise by (no
            underlying and no options) or any held lot is unpriced, since
            both terms would then cover only part of the book. The ratio is
            undefined there, and a
            literal ``0.0`` is a number: it would be graded as a below-floor
            miss on a book that has nothing to measure, and its FAIL would
            hide the INCOMPLETE state behind a breach that is not real. The
            same root fix #433 made for crash convexity (#467); consumers
            already read ``None`` as "unmeasured, not breaching" (#409).
            A book with no underlying but a long put has a defined value
            (the put's), so this is a real number there.

        """
        stats = self.portfolio.summary_stats()
        total_vega = stats["total_vega"]
        portfolio_value = abs(stats["total_portfolio_value"])

        if portfolio_value == 0 or self.portfolio.unpriced_legs:
            return None

        # Vega is $ change per 1% vol change
        # For vol_shock_points, impact = vega * vol_shock_points
        vol_shock_impact = total_vega * vol_shock_points

        return float((vol_shock_impact / portfolio_value) * 100)

    def calculate_delta_ratio_deviation_pct(
        self,
        target_delta_ratio_pct: float,
    ) -> float | None:
        """Calculate net delta's deviation from the target hedge ratio.

        No product consumer since #435 retired ``calculate_health_metrics``,
        its last caller; ``hedge_triggers`` reads the module-level
        :func:`delta_deviation_from_target` instead, which stays live. Kept
        and unit-tested as the method form of that figure.

        Renamed from ``calculate_delta_drift_pct`` (4.2, #335) — see
        :func:`delta_deviation_from_target` for why "drift" was the wrong
        word here. Deviation is the net-delta-to-equity ratio minus the
        stated ``target_delta_ratio_pct``. 0 = at target, positive =
        under-hedged (more net long than target), negative = over-hedged.

        Args:
            target_delta_ratio_pct: Intended net-delta-to-equity ratio (%),
                single-sourced from ``IpsTriggers.target_delta_ratio_pct``.

        Returns:
            Signed deviation from target in percentage points, or ``None`` when
            ``underlying_quantity`` is unset (metric unavailable).

        """
        stats = self.portfolio.summary_stats()
        return delta_deviation_from_target(
            stats["net_delta"],
            stats["underlying_quantity"],
            target_delta_ratio_pct,
        )

    def calculate_convexity_cliff(
        self,
        cliff_threshold_days: int,
        *,
        as_of: date | None = None,
    ) -> ConvexityCliff:
        """Find the long puts nearest the high-gamma region, and how near.

        A maturity needs no price, so a long put nothing prices counts too.
        An expired one does not (#576): it is waiting to be settled, and has
        no convexity left to lose.

        Args:
            cliff_threshold_days: The IPS
                ``convexity.cliff_threshold_days``: the remaining maturity at
                which a long put is in the high-gamma region. No default
                (#474).
            as_of: The day expiry is judged on; the portfolio's valuation
                date when not given.

        Returns:
            The runway in days and the lots it is measured from.
            :data:`NO_LONG_PUTS_CLIFF_DAYS` and no lots when no live long
            put exists.

        """
        judged = self.portfolio.valuation_date
        if as_of is not None:
            judged = datetime.combine(as_of, time.min)
        # Long puts only: a negative quantity means short.
        legs = [
            CliffLeg(
                position_id=pos.position_id,
                structure_id=pos.structure_id,
                quantity=pos.quantity,
                strike=pos.option.strike_price,
                expiry=pos.option.maturity_date.date(),
            )
            for pos in self.portfolio.positions
            if pos.option.option_type == const.OptionType.PUT
            and pos.quantity > 0
        ]
        legs += [
            CliffLeg(
                position_id=lot.position_id,
                structure_id=lot.structure_id,
                quantity=lot.quantity,
                strike=lot.strike_price,
                expiry=lot.maturity_date.date(),
            )
            for lot in self.portfolio.unpriced_legs
            if lot.option_type == const.OptionType.PUT and lot.quantity > 0
        ]
        live = [
            leg
            for leg in legs
            if not is_expiry_reached(leg.expiry, valuation_date=judged)
        ]
        if not live:
            return ConvexityCliff(days=NO_LONG_PUTS_CLIFF_DAYS)
        soonest = min(leg.expiry for leg in live)
        runway = (
            days_between(judged, datetime.combine(soonest, time.min))
            - cliff_threshold_days
        )
        return ConvexityCliff(
            days=min(NO_LONG_PUTS_CLIFF_DAYS, max(0, runway)),
            nearest=tuple(leg for leg in live if leg.expiry == soonest),
        )

    def calculate_convexity_cliff_days(
        self,
        cliff_threshold_days: int,
    ) -> int:
        """Return :meth:`calculate_convexity_cliff`'s runway alone."""
        return self.calculate_convexity_cliff(cliff_threshold_days).days

    def calculate_overall_health_score(
        self,
        metrics: dict[str, Any],
    ) -> float:
        """Calculate an overall health score (0-100) based on all metrics.

        .. note::

           **No product consumer since Stage 4.3**, which deleted the
           Jupyter gauge wall that aggregated into it (and #435 then
           retired ``calculate_health_metrics``, the dict that fed it). The
           ``metrics`` values are duck-typed: only ``actual``, ``min_val``,
           ``max_val`` and ``invert_colors`` are read, so it no longer
           depends on any gauge class. Kept and tested; see
           ``docs/part-x-coverage.md``.

        Args:
            metrics: dictionary containing metric configurations with keys:
                - actual: Actual metric value
                - min_val: Minimum threshold value
                - max_val: Maximum threshold value
                - invert_colors: Whether lower values are better

        Returns:
            Overall health score (0-100).

        """
        scores = []

        for metric in metrics.values():
            # Skip metrics reported unavailable (e.g. delta ratio deviation
            # with no underlying_quantity) — they contribute no score rather
            # than a fabricated one.
            if metric.actual is None:
                continue

            # Normalize metric to 0-100 score
            # For non-inverted metrics: min_val=0, max_val=100
            # For inverted metrics: min_val=100, max_val=0

            if metric.actual <= metric.min_val:
                raw_score: float = 0 if not metric.invert_colors else 100
            elif metric.actual >= metric.max_val:
                raw_score = 100 if not metric.invert_colors else 0
            else:
                # Linear interpolation between min and max
                range_val = metric.max_val - metric.min_val
                position = (metric.actual - metric.min_val) / range_val
                if metric.invert_colors:
                    raw_score = (1 - position) * 100
                else:
                    raw_score = position * 100

            scores.append(max(0, min(100, raw_score)))

        return sum(scores) / len(scores) if scores else 50
