"""Carry and theta analysis mixin for portfolio analysis."""

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pandas as pd

from deltadewa import constants as const
from deltadewa.analysis.convexity_band import display_matching
from deltadewa.analysis.maturity import DEFAULT_MATURITY_BUCKETS
from deltadewa.formatters.values import PER_YEAR, format_money, format_pct
from deltadewa.utils import abs_sum

if TYPE_CHECKING:
    from deltadewa.analysis._protocols import _AnalyzerProtocol
    from deltadewa.analysis.maturity import MaturityBuckets


@dataclass(frozen=True)
class CarryBudgetStatus:
    """Carry cost measured against the IPS annual budget.

    Attributes:
        carry_pct_of_notional: ``abs(theta_annual) / book_notional`` as a
            percentage.
        within_budget: True when ``carry_pct_of_notional <=
            budget_annual_pct``. ``None`` means unmeasured: set by a caller
            whose theta leaves out a held lot nothing prices.
        theta_annual: Net annual theta in dollars, verbatim from the
            ``theta_annual`` argument (negative = cost; sign-preserving,
            unlike ``carry_pct_of_notional``).

    """

    carry_pct_of_notional: float
    within_budget: bool | None
    theta_annual: float


def display_carry(
    carry_pct: float,
    budget_pct: float,
    *,
    places: int = 2,
) -> str:
    """Print an annual carry so it never reads on the other side of budget.

    The budget is a ceiling, met at or under it (:func:`carry_vs_budget`). A
    reading a hair over it takes more decimals rather than print equal to
    the budget beside FAIL (#493).

    Returns:
        The percentage with its sign, e.g. ``"1.50%"`` or ``"1.504%"``.

    """
    return (
        display_matching(
            carry_pct,
            lambda value: value <= budget_pct,
            places=places,
        )
        + "%"
    )


def carry_vs_budget(
    *,
    theta_annual: float,
    book_notional: float,
    budget_annual_pct: float,
) -> CarryBudgetStatus:
    """Carry cost as a % of notional, compared against the IPS budget.

    Args:
        theta_annual: Net annual theta in dollars (sign-agnostic; ``abs`` is
            taken internally since carry cost is reported as a magnitude).
        book_notional: Protected book notional in dollars.
        budget_annual_pct: IPS carry budget, in percent of notional.

    Returns:
        The carry-vs-budget comparison. ``carry_pct_of_notional`` is
        ``0.0`` when ``book_notional <= 0`` (undefined ratio, not an
        error).

    """
    carry_pct = (
        abs(theta_annual) / book_notional * 100 if book_notional > 0 else 0.0
    )
    return CarryBudgetStatus(
        carry_pct_of_notional=carry_pct,
        # ``bool()``, not the comparison as it comes: the real theta is a
        # numpy float, so ``<=`` yields a ``numpy.bool_``. That duck-types as
        # a bool until something asks ``is True`` / ``is False``, which is how
        # the compliance table reads a row. A ``numpy.False_`` is neither, so
        # a breached carry row was not "failing" and a passing one made
        # ``all_pass`` False (a clean book read "BREACH: 0 IPS metrics").
        within_budget=bool(carry_pct <= budget_annual_pct),
        theta_annual=theta_annual,
    )


@dataclass(frozen=True)
class CarryTrim:
    """How much has to go to bring annual carry back inside budget (#556).

    Attributes:
        over_dollars: Theta a year above the budget, in dollars.
        cut_pct: The share taken off every option lot alike, rounded up,
            that would clear it; ``None`` when no equal cut can be said,
            because the book's net theta is a gain and not a cost.

    """

    over_dollars: float
    cut_pct: int | None

    def sentence(self) -> str:
        """Say the size of the trim, and what is not worked out."""
        if self.cut_pct is None:
            return (
                "The book's net theta is a gain, not a cost, so how much to "
                "trim is not worked out here."
            )
        return (
            "To get inside budget takes about "
            f"{format_money(math.ceil(self.over_dollars), per=PER_YEAR)} "
            "less theta: at least "
            f"{format_pct(self.cut_pct, of=None, places=0)} off every option "
            "lot, short ones too, before rounding to whole contracts. What "
            "that does to convexity, vega and the net loss is not worked out "
            "here."
        )


def carry_trim(
    *,
    theta_annual: float,
    book_notional: float,
    budget_annual_pct: float,
) -> CarryTrim | None:
    """Size the trim that would bring carry inside budget.

    Theta is linear in the number of contracts and the notional is the
    underlying's, so the same share off every option lot takes the same share
    off the theta.

    Args:
        theta_annual: Net annual theta in dollars, sign kept (negative =
            cost).
        book_notional: Protected book notional in dollars.
        budget_annual_pct: IPS carry budget, in percent of notional.

    Returns:
        The trim, or ``None`` when carry is within budget or there is no
        notional to measure it against.

    """
    status = carry_vs_budget(
        theta_annual=theta_annual,
        book_notional=book_notional,
        budget_annual_pct=budget_annual_pct,
    )
    if book_notional <= 0 or status.within_budget:
        return None
    over = abs(theta_annual) - book_notional * budget_annual_pct / 100.0
    if theta_annual > 0:
        return CarryTrim(over_dollars=over, cut_pct=None)
    # The small allowance keeps an exact share from rounding up a whole point.
    share_pct = over / abs(theta_annual) * 100.0
    return CarryTrim(
        over_dollars=over,
        cut_pct=max(math.ceil(share_pct - 1e-9), 1),
    )


class CarryMixin:
    """Mixin for theta and carry analysis.

    Provides methods for analyzing portfolio carry (theta decay)
    characteristics and creating theta summary tables.
    """

    if TYPE_CHECKING:
        _self: "_AnalyzerProtocol"

    def calculate_carry_metrics(
        self: "_AnalyzerProtocol",
        buckets: "MaturityBuckets",
    ) -> dict[str, Any]:
        """Analyze portfolio carry (theta decay) characteristics.

        Note: All theta calculations use the industry standard convention of
        365 calendar days (not 252 trading days). This matches:
        - Option pricing model assumptions (Black-Scholes, Bjerksund-Stensland)
        - VIX and exchange conventions
        - Volatility calculations which use calendar time in T

        Args:
            buckets: The maturity bucketing scheme. **Required, with no
                default** — the edges are policy (#305). See
                :class:`~deltadewa.analysis.maturity.MaturityBuckets`.

        Returns:
            dict containing:
                - total_theta_daily: Daily theta across all positions
                - total_theta_weekly: Weekly theta (daily * 7 calendar days)
                - total_theta_monthly: Monthly theta (daily * 30 calendar days)
                - total_theta_annual: Annual theta (daily * 365 calendar days)
                - theta_by_bucket: theta total per maturity bucket, one
                  entry per canonical bucket in ``buckets.labels`` order,
                  zero-filled when empty. Before #305 this was a raw
                  ``groupby().to_dict()``: absent buckets were missing
                  keys rather than zeros, and the order was pandas'
                  alphabetical sort of the labels, so it silently did
                  *not* match ``calculate_vega_by_maturity``'s output
                  shape despite sharing its boundaries.
                - theta_by_type: dict of theta totals by option type
                - covered_call_theta: Theta from short calls (income)
                - long_call_theta: Theta from long calls (cost)
                - hedge_put_theta: Theta cost from long puts (protection)
                - short_put_theta: Theta from short puts (income)
                - net_carry: Net daily carry (equals total_theta_daily)
                - carry_efficiency: Theta / position value ratio by
                  bucket, same keys and order as ``theta_by_bucket``

        """
        df = self.portfolio.to_dataframe()
        if df.empty:
            return self._empty_carry_metrics(buckets)

        df = self.add_maturity_buckets(df, buckets)

        # Total theta metrics
        total_theta_daily = df["position_theta"].sum()

        # Theta by bucket, zero-filled and in canonical order so this
        # reconciles to total_theta_daily and lines up row-for-row with the
        # vega term-structure panel (#305).
        grouped_theta = df.groupby("maturity_bucket")["position_theta"].sum()
        theta_by_bucket = {
            bucket: float(grouped_theta.get(bucket, 0.0))
            for bucket in buckets.labels
        }

        # Theta by type
        theta_by_type = (
            df.groupby("option_type")["position_theta"].sum().to_dict()
        )

        # Covered call analysis (short calls - earning premium)
        short_calls = df[
            (df["option_type"] == const.OptionType.CALL) & (df["quantity"] < 0)
        ]
        covered_call_theta = (
            short_calls["position_theta"].sum() if len(short_calls) > 0 else 0.0
        )
        covered_call_premium = (
            short_calls["position_value"].sum() if len(short_calls) > 0 else 0.0
        )

        # Long call analysis (paying premium)
        long_calls = df[
            (df["option_type"] == const.OptionType.CALL) & (df["quantity"] > 0)
        ]
        long_call_theta = (
            long_calls["position_theta"].sum() if len(long_calls) > 0 else 0.0
        )

        # Hedge put analysis (long puts - paying for downside protection)
        long_puts = df[
            (df["option_type"] == const.OptionType.PUT) & (df["quantity"] > 0)
        ]
        hedge_put_theta = (
            long_puts["position_theta"].sum() if len(long_puts) > 0 else 0.0
        )
        hedge_put_delta = (
            long_puts["position_delta"].sum() if len(long_puts) > 0 else 0.0
        )

        # Short put analysis (short puts - earning premium)
        short_puts = df[
            (df["option_type"] == const.OptionType.PUT) & (df["quantity"] < 0)
        ]
        short_put_theta = (
            short_puts["position_theta"].sum() if len(short_puts) > 0 else 0.0
        )

        # Net carry = total theta (they are identical for options portfolios)
        net_carry = total_theta_daily

        # Carry efficiency by bucket (annualized theta / position value)
        bucket_summary = df.groupby("maturity_bucket").agg(
            {
                "position_theta": "sum",
                "position_value": abs_sum,
            },
        )
        bucket_summary["carry_efficiency_pct"] = (
            (
                bucket_summary["position_theta"]
                / bucket_summary["position_value"]
            )
            * 100
            * const.DAYS_PER_YEAR
        )
        raw_efficiency = bucket_summary["carry_efficiency_pct"].to_dict()
        carry_efficiency = {
            bucket: float(raw_efficiency.get(bucket, 0.0))
            for bucket in buckets.labels
        }

        return {
            "total_theta_daily": total_theta_daily,
            "total_theta_weekly": total_theta_daily * const.DAYS_PER_WEEK,
            "total_theta_monthly": total_theta_daily
            * const.CALENDAR_DAYS_PER_MONTH,
            "total_theta_annual": total_theta_daily * const.DAYS_PER_YEAR,
            "theta_by_bucket": theta_by_bucket,
            "theta_by_type": theta_by_type,
            "covered_call_theta": covered_call_theta,
            "covered_call_premium": covered_call_premium,
            "long_call_theta": long_call_theta,
            "hedge_put_theta": hedge_put_theta,
            "hedge_put_delta": hedge_put_delta,
            "short_put_theta": short_put_theta,
            "net_carry": net_carry,
            "carry_efficiency": carry_efficiency,
            "is_positive_carry": net_carry > 0,
        }

    def _empty_carry_metrics(
        self,
        buckets: "MaturityBuckets",
    ) -> dict[str, Any]:
        """Return empty carry metrics structure.

        Buckets are present and zero-filled rather than an empty dict: an
        empty book genuinely has zero theta in every bucket, which is a real
        reading, not missing data.
        """
        return {
            "total_theta_daily": 0.0,
            "total_theta_weekly": 0.0,
            "total_theta_monthly": 0.0,
            "total_theta_annual": 0.0,
            "theta_by_bucket": dict.fromkeys(buckets.labels, 0.0),
            "theta_by_type": {},
            "covered_call_theta": 0.0,
            "covered_call_premium": 0.0,
            "long_call_theta": 0.0,
            "hedge_put_theta": 0.0,
            "hedge_put_delta": 0.0,
            "short_put_theta": 0.0,
            "net_carry": 0.0,
            "carry_efficiency": dict.fromkeys(buckets.labels, 0.0),
            "is_positive_carry": False,
        }

    def create_theta_summary_table(
        self: "_AnalyzerProtocol",
    ) -> pd.DataFrame:
        """Create consolidated theta/carry summary table.

        Returns a DataFrame showing theta breakdown by source (income/cost) and
        timeframe (daily, weekly, monthly, annual). This provides a clear view
        of where theta is coming from and going to in the portfolio.

        Returns:
            DataFrame with theta breakdown by source (income/cost) and
            timeframe with multi-index (category, source) and columns for
            different time periods

        Note:
            **No caller since #279.** Its only call site was the retired
            Jupyter carry display. ``/monitor`` surfaces carry only as the
            scalar ``carry.carry_pct_of_notional``, so this per-leg
            breakdown is on no page — the nearest thing #279 found to a
            genuine surfacing gap, and a candidate panel rather than dead
            code. See ``docs/part-x-coverage.md``.

        """
        carry_metrics = self.calculate_carry_metrics(
            DEFAULT_MATURITY_BUCKETS,
        )

        data = []

        # Income sources (positive theta - earning premium)
        if carry_metrics["covered_call_theta"] != 0:
            data.append(
                {
                    "category": "Income",
                    "source": "Short Calls",
                    "daily": carry_metrics["covered_call_theta"],
                    "weekly": carry_metrics["covered_call_theta"]
                    * const.DAYS_PER_WEEK,
                    "monthly": carry_metrics["covered_call_theta"]
                    * const.CALENDAR_DAYS_PER_MONTH,
                    "annual": carry_metrics["covered_call_theta"]
                    * const.DAYS_PER_YEAR,
                },
            )

        if carry_metrics["short_put_theta"] != 0:
            data.append(
                {
                    "category": "Income",
                    "source": "Short Puts",
                    "daily": carry_metrics["short_put_theta"],
                    "weekly": carry_metrics["short_put_theta"]
                    * const.DAYS_PER_WEEK,
                    "monthly": carry_metrics["short_put_theta"]
                    * const.CALENDAR_DAYS_PER_MONTH,
                    "annual": carry_metrics["short_put_theta"]
                    * const.DAYS_PER_YEAR,
                },
            )

        # Cost sources (negative theta - paying premium)
        if carry_metrics["hedge_put_theta"] != 0:
            data.append(
                {
                    "category": "Cost",
                    "source": "Long Puts (Hedge)",
                    "daily": carry_metrics["hedge_put_theta"],
                    "weekly": carry_metrics["hedge_put_theta"]
                    * const.DAYS_PER_WEEK,
                    "monthly": carry_metrics["hedge_put_theta"]
                    * const.CALENDAR_DAYS_PER_MONTH,
                    "annual": carry_metrics["hedge_put_theta"]
                    * const.DAYS_PER_YEAR,
                },
            )

        if carry_metrics["long_call_theta"] != 0:
            data.append(
                {
                    "category": "Cost",
                    "source": "Long Calls",
                    "daily": carry_metrics["long_call_theta"],
                    "weekly": carry_metrics["long_call_theta"]
                    * const.DAYS_PER_WEEK,
                    "monthly": carry_metrics["long_call_theta"]
                    * const.CALENDAR_DAYS_PER_MONTH,
                    "annual": carry_metrics["long_call_theta"]
                    * const.DAYS_PER_YEAR,
                },
            )

        # Net total (always show, even if zero)
        data.append(
            {
                "category": "NET",
                "source": "Total Theta/Carry",
                "daily": carry_metrics["total_theta_daily"],
                "weekly": carry_metrics["total_theta_weekly"],
                "monthly": carry_metrics["total_theta_monthly"],
                "annual": carry_metrics["total_theta_annual"],
            },
        )

        df = pd.DataFrame(data)
        return df.set_index(["category", "source"])
