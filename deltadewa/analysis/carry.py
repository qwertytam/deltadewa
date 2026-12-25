"""Carry and theta analysis mixin for portfolio analysis."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

import pandas as pd

from deltadewa import constants as const
from deltadewa.analysis.convexity_band import NOT_MEASURED, matching_places
from deltadewa.analysis.maturity import DEFAULT_MATURITY_BUCKETS
from deltadewa.formatters.values import (
    PER_YEAR,
    format_count,
    format_money,
    format_pct,
)
from deltadewa.utils import abs_sum

if TYPE_CHECKING:
    from deltadewa.analysis._protocols import _AnalyzerProtocol
    from deltadewa.analysis.maturity import MaturityBuckets


@dataclass(frozen=True)
class CarryBudgetStatus:
    """Carry cost measured against the IPS annual budget.

    The budget is written against *net* carry: the hedge's theta over every
    leg, short legs included. A short leg that earns theta is part of what
    holding the structure costs, and grading long legs alone would fail the
    spread the handbook recommends for cutting carry (#588).

    Attributes:
        carry_pct_of_notional: What the book spends a year as a percentage
            of notional: ``max(-theta_annual, 0) / book_notional``. Zero for
            a book whose net theta is a gain, which spends nothing.
        within_budget: True when ``carry_pct_of_notional <=
            budget_annual_pct``. ``None`` means unmeasured: a caller whose
            theta leaves out a held lot nothing prices, or a book with no
            notional to set the budget against (#607).
        theta_annual: Net annual theta in dollars, verbatim from the
            ``theta_annual`` argument (negative = cost; sign-preserving,
            unlike ``carry_pct_of_notional``).
        earned_pct_of_notional: What the book earns a year as a percentage
            of notional, when its net theta is a gain; otherwise ``0.0``.

    """

    carry_pct_of_notional: float
    within_budget: bool | None
    theta_annual: float
    earned_pct_of_notional: float = 0.0

    @property
    def earns(self) -> bool:
        """Whether net theta is a gain, so nothing is spent on the budget."""
        return self.earned_pct_of_notional > 0


#: Said on a row, and beside the gauge, when there is no notional.
NO_NOTIONAL: Final = (
    f"{NOT_MEASURED}: the book holds no underlying to set the budget against"
)

#: What every carry percentage is a share of, stated beside it.
CARRY_BASIS: Final = "notional a year"


def display_carry(
    carry_pct: float,
    budget_pct: float,
    *,
    of: str | None,
    places: int = 2,
) -> str:
    """Print an annual carry so it never reads on the other side of budget.

    The budget is a ceiling, met at or under it (:func:`carry_vs_budget`). A
    reading a hair over it takes more decimals rather than print equal to
    the budget beside FAIL (#493).

    Args:
        carry_pct: The carry, in percent.
        budget_pct: The IPS budget, in percent.
        of: What it is a percentage of (:data:`CARRY_BASIS`), or ``None``
            where the label or header says.
        places: The fewest decimals.

    Returns:
        The percentage with its sign, e.g. ``"1.50%"`` or ``"1.504%"``.

    """
    return format_pct(
        carry_pct,
        of=of,
        places=matching_places(
            carry_pct,
            lambda value: value <= budget_pct,
            places=places,
        ),
    )


def carry_phrase(carry_pct: float, budget_pct: float) -> str:
    """Say a carry as the budget is written: ``"1.50% of notional a year"``.

    The one phrase for the theta row and the realized gauge, so the two are
    told apart by their figures and never by their units (#607).
    """
    return display_carry(carry_pct, budget_pct, of=CARRY_BASIS)


def carry_vs_budget(
    *,
    theta_annual: float,
    book_notional: float,
    budget_annual_pct: float,
) -> CarryBudgetStatus:
    """Carry cost as a % of notional, compared against the IPS budget.

    Args:
        theta_annual: Net annual theta in dollars, sign kept: negative is
            a cost, positive a gain. A gain spends nothing against the
            budget.
        book_notional: Protected book notional in dollars.
        budget_annual_pct: IPS carry budget, in percent of notional.

    Returns:
        The carry-vs-budget comparison. With ``book_notional <= 0`` there is
        no notional to set the budget against, so ``within_budget`` is
        ``None`` and the percentages are ``0.0``: not measured, never
        "within budget" (#607).

    """
    if book_notional <= 0:
        return CarryBudgetStatus(
            carry_pct_of_notional=0.0,
            within_budget=None,
            theta_annual=theta_annual,
        )
    cost_pct = max(-theta_annual, 0.0) / book_notional * 100
    earned_pct = max(theta_annual, 0.0) / book_notional * 100
    return CarryBudgetStatus(
        carry_pct_of_notional=cost_pct,
        # ``bool()``, not the comparison as it comes: the real theta is a
        # numpy float, so ``<=`` yields a ``numpy.bool_``. That duck-types as
        # a bool until something asks ``is True`` / ``is False``, which is how
        # the compliance table reads a row. A ``numpy.False_`` is neither, so
        # a breached carry row was not "failing" and a passing one made
        # ``all_pass`` False (a clean book read "BREACH: 0 IPS metrics").
        within_budget=bool(cost_pct <= budget_annual_pct),
        theta_annual=theta_annual,
        earned_pct_of_notional=float(earned_pct),
    )


def carry_split(
    long_theta_annual: float,
    short_theta_annual: float,
) -> str:
    """Say what the long legs cost and what the short legs earn a year.

    Net carry is the sum, and the budget is graded on it, so a reader sees
    how the net came about (#588). A side that earns or costs nothing is
    still said.
    """
    long_part = _side_phrase(long_theta_annual, "long")
    short_part = _side_phrase(short_theta_annual, "short")
    return f"{long_part}, {short_part}"


def _side_phrase(theta_annual: float, side: str) -> str:
    if round(theta_annual) == 0:
        return f"{side} legs: {format_money(0, per=PER_YEAR)}"
    if theta_annual > 0:
        return f"{side} legs earn {format_money(theta_annual, per=PER_YEAR)}"
    return f"{side} legs cost {format_money(-theta_annual, per=PER_YEAR)}"


#: How many lots a trim names before it says how many more there are.
_LOTS_NAMED: Final = 4


@dataclass(frozen=True)
class CarryTrim:
    """How much has to go to bring annual carry back inside budget (#556).

    Attributes:
        over_dollars: Theta a year above the budget, in dollars.
        cut_pct: The share taken off every option lot alike, rounded up,
            that would clear it.
        lots: Each option lot the trim reaches, as ``(name, contracts)``:
            every one, long and short, since the same share comes off all of
            them (#662).

    """

    over_dollars: float
    cut_pct: int
    lots: tuple[tuple[str, int], ...] = ()

    def sentence(self) -> str:
        """Say the size of the trim, which lots it reaches, and what is not.

        The lots and their counts come from the same percentage, rounded up
        to whole contracts, so Act never says "every option lot" and leaves
        the reader to find them.
        """
        head = (
            "To get inside budget takes about "
            f"{format_money(math.ceil(self.over_dollars), per=PER_YEAR)} "
            "less theta: at least "
            f"{format_pct(self.cut_pct, of=None, places=0)} off every option "
            "lot, short ones too."
        )
        return (
            f"{head}{self._lots_sentence()} This page does not work out its "
            "effect on convexity, vega or the net loss."
        )

    def _lots_sentence(self) -> str:
        """Name the lots and what comes off each, or nothing without lots."""
        if not self.lots:
            return ""
        named = [
            f"Trim {math.ceil(self.cut_pct / 100.0 * contracts - 1e-9)} of "
            f"{format_count(contracts, 'contract')}: {name}."
            for name, contracts in self.lots[:_LOTS_NAMED]
        ]
        more = len(self.lots) - _LOTS_NAMED
        if more > 0:
            named.append(f"Trim the {format_count(more, 'other lot')} alike.")
        return " " + " ".join(named)


def carry_trim(
    *,
    theta_annual: float,
    book_notional: float,
    budget_annual_pct: float,
    lots: Sequence[tuple[str, int]] = (),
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
        lots: Each option lot as ``(name, contracts)``, said beside the trim.

    Returns:
        The trim, or ``None`` when carry is within budget or cannot be
        measured. A net theta gain is within budget, so it has none.

    """
    status = carry_vs_budget(
        theta_annual=theta_annual,
        book_notional=book_notional,
        budget_annual_pct=budget_annual_pct,
    )
    if status.within_budget is not False:
        return None
    over = abs(theta_annual) - book_notional * budget_annual_pct / 100.0
    # The small allowance keeps an exact share from rounding up a whole point.
    share_pct = over / abs(theta_annual) * 100.0
    return CarryTrim(
        over_dollars=over,
        cut_pct=max(math.ceil(share_pct - 1e-9), 1),
        lots=tuple(lots),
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
                - long_theta_annual, short_theta_annual: the annual theta
                  of the long legs and of the short legs; they sum to
                  total_theta_annual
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

        # The same net, split by side: what the long legs cost and the short
        # legs earn, which the carry row says beside its one grade (#588).
        long_theta_daily = df.loc[df["quantity"] > 0, "position_theta"].sum()
        short_theta_daily = df.loc[df["quantity"] < 0, "position_theta"].sum()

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
            * const.MEAN_DAYS_PER_MONTH,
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
            "long_theta_annual": long_theta_daily * const.DAYS_PER_YEAR,
            "short_theta_annual": short_theta_daily * const.DAYS_PER_YEAR,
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
            "long_theta_annual": 0.0,
            "short_theta_annual": 0.0,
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
                    * const.MEAN_DAYS_PER_MONTH,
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
                    * const.MEAN_DAYS_PER_MONTH,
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
                    * const.MEAN_DAYS_PER_MONTH,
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
                    * const.MEAN_DAYS_PER_MONTH,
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
