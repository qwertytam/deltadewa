"""Hedge decision triggers for the deltadewa options dashboard.

Two entry points over one evaluation:

- :func:`evaluate_hedge_trigger_set` is the pure core — it reads a
  portfolio and returns each trigger's status and the plain-language
  reason for it, with no output of any kind. This is what a UI renders.
- :func:`evaluate_hedge_triggers` is the console report the notebook
  cell this module came from used. It calls the core and prints; its
  return value and its printed output are both unchanged.

The split exists because until M2.7 only the printing form existed, so
the delta, expiry, theta and gamma triggers — which M1.3 and M1.4 did
substantial correctness work on — could not be shown on either Dash page
and were live nowhere in the product.

The module is side-effect-free with respect to its inputs: neither
function mutates any object it receives.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import pandas as pd

import deltadewa.constants as const
from deltadewa.analysis.convexity_band import (
    UNMEASURED_NOT_BREACHING,
    display_matching,
    format_band_edge,
)
from deltadewa.analysis.crash_repricing import is_expired
from deltadewa.analysis.health import delta_deviation_from_target
from deltadewa.analysis.priced_book import lots_not_priced
from deltadewa.analysis.roll_status import rally_from_entry_pct
from deltadewa.clock import days_between
from deltadewa.constants import OptionType
from deltadewa.formatters.values import (
    format_days,
    format_pct,
    format_pp,
    format_strike,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from deltadewa.ips_config import IpsTriggers
    from deltadewa.portfolio.book_record import LegRecord
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.portfolio.position import OptionPosition
    from deltadewa.reporting import ConsoleReporter


def gamma_drift_from_spot(
    total_gamma: float,
    spot_price: float,
    underlying_quantity: float,
) -> float | None:
    """Net-delta drift per 1% spot move, as % of the hedged equity.

    ``|total_gamma| * spot / |underlying_quantity|`` — the net-delta change (in
    index units) for a 1% spot move, divided by the equity units. Unlike raw
    gamma it is independent of book size, so a fixed band means the same thing
    on a $5M and a $50M book. Returns ``None`` when ``underlying_quantity`` is
    unset — the ratio is then undefined and the trigger reports unavailable.

    Args:
        total_gamma: Portfolio total gamma (``summary_stats`` ``total_gamma``).
        spot_price: Current underlying spot.
        underlying_quantity: Equity/underlying quantity being hedged.

    Returns:
        Gamma drift as a percent, or ``None`` when ``underlying_quantity`` is 0.

    """
    if underlying_quantity == 0:
        return None
    return abs(total_gamma) * spot_price / abs(underlying_quantity)


# ---------------------------------------------------------------------------
# Threshold configuration
# ---------------------------------------------------------------------------


@dataclass
class HedgeTriggerThresholds:
    """Configurable thresholds for each hedge decision trigger.

    All values use the same units as the notebook defaults so existing
    callers get identical output without passing any arguments.

    Parameters
    ----------
    target_delta_ratio_pct:
        Intended net-delta-to-equity ratio (%) the book is run at; net delta's
        deviation from it is measured against the two bands below. Renamed
        from "delta drift" (4.2, #335) — the handbook's own "Delta Drift" is
        a different metric (Part X §13, ``scenarios.calculate_delta_drift``).
    delta_ratio_deviation_warn_pct:
        Deviation (pp from target) at which a MONITOR warning is raised
        (default 5 pp).
    delta_ratio_deviation_action_pct:
        Deviation (pp from target) at which an ACTION REQUIRED alert is
        raised (default 10 pp).
    expiry_urgent_days:
        Days-to-expiry below which a position is classified as URGENT
        (default 7 days).
    expiry_soon_days:
        Days-to-expiry below which a position is classified as SOON
        (default 21 days).
    theta_cost_excellent_pct:
        Annualised theta cost % of portfolio below which the cost is EXCELLENT
        (default 1.0 %).
    theta_cost_acceptable_pct:
        Annualised theta cost % of portfolio below which the cost is ACCEPTABLE
        (default 2.0 %).
    gamma_drift_moderate_pct:
        Gamma drift (% of hedged equity that net delta shifts per 1% spot move)
        below which gamma risk is LOW (default 2 %).
    gamma_drift_high_pct:
        Gamma drift above which gamma risk is HIGH (default 5 %).
    rally_monitor_pct:
        Rally since a tranche's entry at or above which the book is put on
        MONITOR — the handbook's Rule 2 first band (default 5 %).
    rally_action_pct:
        Rally at or above which the reading is ACTION (default 15 %). The
        handbook's URGENT band sits above this and is named in the reason;
        ``TriggerStatus`` has three gradable levels on purpose, and
        inventing a fourth would imply an action this book-level evaluation
        does not itself recommend.

    """

    target_delta_ratio_pct: float = 90.0
    delta_ratio_deviation_warn_pct: float = 5.0
    delta_ratio_deviation_action_pct: float = 10.0
    expiry_urgent_days: int = 7
    expiry_soon_days: int = 21
    theta_cost_excellent_pct: float = 1.0
    theta_cost_acceptable_pct: float = 2.0
    gamma_drift_moderate_pct: float = 2.0
    gamma_drift_high_pct: float = 5.0
    rally_monitor_pct: float = 5.0
    rally_action_pct: float = 15.0
    rally_review_pct: float = 10.0
    rally_urgent_pct: float = 20.0

    @classmethod
    def from_ips(cls, triggers: IpsTriggers) -> HedgeTriggerThresholds:
        """Build thresholds from an ``IpsTriggers`` section.

        Every threshold this dataclass carries is mapped here — no policy
        value is left on a dataclass literal.

        Note:
            This is *not* the whole of ``IpsTriggers``.
            ``roll_at_months_remaining`` and ``roll_review_buffer`` are roll
            policy, consumed by ``roll_planner``/``roll_status`` rather
            than here. (``strike_drift_max_otm_pct`` and
            ``strike_drift_review_fraction`` were also roll-policy-only
            fields here until #384 retired them.) The rally bands are
            consumed by **both**:
            ``roll_status`` grades each tranche against all four, and this
            book-level set carries the outer two so the digest and the
            hedge-trigger panel can report one reading for the book.

            ``TriggerStatus`` has three gradable levels, so the book-level
            reading is graded on monitor/action alone.
            ``rally_review_pct``/``rally_urgent_pct`` move no status: they
            let :func:`rally_reason` name the handbook band the reading
            landed in, and say which status it is shown as here (#493).

            Until #297 the IPS carried a single ``rally_rebalance_pct``
            that was consumed by nothing at all, and an earlier wording of
            this docstring ("every threshold the IPS defines is mapped
            here") is why that went unnoticed for two and a half months.
            See ``docs/part-x-coverage.md``.

        """
        return cls(
            target_delta_ratio_pct=triggers.target_delta_ratio_pct,
            delta_ratio_deviation_warn_pct=triggers.delta_ratio_deviation_warn_pct,
            delta_ratio_deviation_action_pct=triggers.delta_ratio_deviation_action_pct,
            expiry_urgent_days=triggers.expiry_urgent_days,
            expiry_soon_days=triggers.expiry_soon_days,
            theta_cost_excellent_pct=triggers.theta_cost_excellent_pct,
            theta_cost_acceptable_pct=triggers.theta_cost_acceptable_pct,
            gamma_drift_moderate_pct=triggers.gamma_drift_moderate_pct,
            gamma_drift_high_pct=triggers.gamma_drift_high_pct,
            rally_monitor_pct=triggers.rally_monitor_pct,
            rally_action_pct=triggers.rally_action_pct,
            rally_review_pct=triggers.rally_review_pct,
            rally_urgent_pct=triggers.rally_urgent_pct,
        )


# ---------------------------------------------------------------------------
# Result dataclass (returned for programmatic use / testing)
# ---------------------------------------------------------------------------


class TriggerStatus(StrEnum):
    """One trigger's reading, in increasing order of urgency.

    Deliberately three values rather than mirroring
    :class:`~deltadewa.analysis.roll_status.RollVerdict`'s four: these
    triggers have no ROLL-equivalent, and inventing one to make the two
    enums match would imply an action this evaluation does not recommend.

    ``UNAVAILABLE`` is not "fine" — it means the metric could not be
    measured (almost always a missing ``underlying_quantity``) and must be
    shown as such rather than folded into ``OK``.
    """

    OK = "OK"
    MONITOR = "MONITOR"
    ACTION = "ACTION"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True)
class HedgeTriggerReason:
    """One trigger's status and the plain-language reason for it.

    The counterpart of
    :class:`~deltadewa.analysis.roll_status.TriggerReason`, and rendered
    the same way: the reason states the reading *and* the threshold it was
    read against, so a verdict is never a bare word.
    """

    label: str
    status: TriggerStatus
    reason: str


@dataclass(frozen=True)
class HedgeTriggerSet:
    """Every hedge rebalance trigger, evaluated for one book.

    Distinct from :func:`~deltadewa.analysis.roll_status.evaluate_roll_status`,
    which answers "should *this tranche* be replaced" per position. These
    answer "is the book still hedged the way policy says" for the book as a
    whole, and the two sets are never merged. The rally trigger appears in
    both, from one shared evaluator, because the handbook does not say
    whether Rule 2 is per-tranche or book-level: per-tranche is where the
    re-strike decision is made, book-level is what the digest reports.

    A set recommends nothing: how urgent anything is, is the action queue's
    to say (#583).

    Attributes:
        delta: Net delta's deviation vs the IPS target hedge ratio.
        expiry: Nearest expiry vs the URGENT / SOON windows.
        theta: Annualised carry cost vs the EXCELLENT / ACCEPTABLE bands.
        gamma: Net-delta drift per 1% spot move vs the gamma bands.
        rally: The book's worst rally-since-entry vs the handbook's Rule 2
            bands (#297), naming the leg it came from.
        metrics: The raw figures behind the four readings — the same
            values :class:`HedgeTriggerResult` carries.

    """

    delta: HedgeTriggerReason
    expiry: HedgeTriggerReason
    theta: HedgeTriggerReason
    gamma: HedgeTriggerReason
    rally: HedgeTriggerReason
    metrics: HedgeTriggerResult

    def __iter__(self) -> Iterator[HedgeTriggerReason]:
        """Iterate the triggers in the order the report prints them."""
        return iter(
            (self.delta, self.expiry, self.theta, self.gamma, self.rally),
        )


@dataclass
class HedgeTriggerResult:
    """Structured result of ``evaluate_hedge_triggers``.

    Attributes
    ----------
    delta_ratio_deviation_pct:
        Signed deviation from the target hedge ratio, in percentage points
        (0 = at target), or ``None`` when ``underlying_quantity`` is unset and
        the metric is unavailable.
    days_to_nearest_expiry:
        Calendar days to the nearest position's expiry.
    near_expiry_count:
        Number of positions within ``thresholds.expiry_urgent_days``.
    theta_cost_pct:
        Annualised theta cost as a percentage of notional value, or ``None``
        when ``underlying_quantity`` is unset (the metric is unavailable).
    total_gamma:
        Absolute total portfolio gamma (raw, for reference).
    gamma_drift_pct:
        Net-delta drift per 1% spot move as % of the hedged equity — the figure
        the gamma trigger bands on. ``None`` when ``underlying_quantity`` is
        unset (the metric is then unavailable).
    actions:
        Ordered list of ``(priority_label, description)`` tuples.
        Empty when the portfolio is well-managed.

    """

    delta_ratio_deviation_pct: float | None
    days_to_nearest_expiry: int
    near_expiry_count: int
    theta_cost_pct: float | None
    total_gamma: float
    gamma_drift_pct: float | None
    actions: list[tuple[str, str]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Banding: one decision per trigger, rendered two ways
# ---------------------------------------------------------------------------
#
# Each ``_*_reason`` below is the single place its trigger's thresholds are
# compared. The console printers dispatch on the resulting status rather than
# re-deciding, so the report and any UI can never disagree about whether a
# trigger has fired.


def _left_unmeasured(
    reason: HedgeTriggerReason,
    unpriced: int,
) -> HedgeTriggerReason:
    """Say *reason*'s reading is unmeasured because lots are unpriced."""
    return replace(
        reason,
        status=TriggerStatus.UNAVAILABLE,
        reason=(
            f"{lots_not_priced(unpriced)}, so a reading over the rest is not "
            f"the book's. {UNMEASURED_NOT_BREACHING}"
        ),
    )


def _delta_reason(
    delta_ratio_deviation_pct: float | None,
    t: HedgeTriggerThresholds,
) -> HedgeTriggerReason:
    """Band net delta's deviation against the IPS target hedge ratio.

    Labelled "Net delta vs target" (4.2, #335) — not "Delta drift", which is
    the handbook's own name for a different figure (Part X §13,
    ``/design``'s Delta drift panel).
    """
    label = "Net delta vs target"
    if delta_ratio_deviation_pct is None:
        return HedgeTriggerReason(
            label=label,
            status=TriggerStatus.UNAVAILABLE,
            reason=(
                "no underlying quantity set, so the hedge ratio cannot be "
                "measured"
            ),
        )

    reason = (
        f"{format_pp(delta_ratio_deviation_pct)} from the "
        f"{format_band_edge(t.target_delta_ratio_pct)}% delta-ratio target; "
        f"inner line {format_band_edge(t.delta_ratio_deviation_warn_pct)} pp, "
        f"outer line {format_band_edge(t.delta_ratio_deviation_action_pct)} pp"
    )
    drift = abs(delta_ratio_deviation_pct)
    if drift < t.delta_ratio_deviation_warn_pct:
        return HedgeTriggerReason(label, TriggerStatus.OK, reason)
    if drift < t.delta_ratio_deviation_action_pct:
        return HedgeTriggerReason(label, TriggerStatus.MONITOR, reason)
    return HedgeTriggerReason(label, TriggerStatus.ACTION, reason)


def _expiry_reason(
    days_to_nearest_expiry: int,
    t: HedgeTriggerThresholds,
) -> HedgeTriggerReason:
    """Band the nearest expiry against the URGENT / SOON windows."""
    label = "Expiry"
    reason = (
        f"{format_days(days_to_nearest_expiry)} to the nearest expiry; "
        "urgent under "
        f"{t.expiry_urgent_days}d, plan rolls under {t.expiry_soon_days}d"
    )
    if days_to_nearest_expiry > t.expiry_soon_days:
        return HedgeTriggerReason(label, TriggerStatus.OK, reason)
    if days_to_nearest_expiry > t.expiry_urgent_days:
        return HedgeTriggerReason(label, TriggerStatus.MONITOR, reason)
    return HedgeTriggerReason(label, TriggerStatus.ACTION, reason)


def _theta_reason(
    theta_cost_pct: float | None,
    t: HedgeTriggerThresholds,
) -> HedgeTriggerReason:
    """Band annualised carry cost against the EXCELLENT / ACCEPTABLE bands."""
    label = "Theta cost"
    if theta_cost_pct is None:
        return HedgeTriggerReason(
            label=label,
            status=TriggerStatus.UNAVAILABLE,
            reason=(
                "no underlying quantity set, so cost as a share of the book "
                "cannot be measured"
            ),
        )

    reason = (
        f"{format_pct(theta_cost_pct, of='the book', places=2)} a year; "
        f"excellent under {format_band_edge(t.theta_cost_excellent_pct)}%, "
        f"acceptable under {format_band_edge(t.theta_cost_acceptable_pct)}%"
    )
    if theta_cost_pct < t.theta_cost_excellent_pct:
        return HedgeTriggerReason(label, TriggerStatus.OK, reason)
    if theta_cost_pct < t.theta_cost_acceptable_pct:
        return HedgeTriggerReason(label, TriggerStatus.MONITOR, reason)
    return HedgeTriggerReason(label, TriggerStatus.ACTION, reason)


def _gamma_reason(
    gamma_drift_pct: float | None,
    t: HedgeTriggerThresholds,
) -> HedgeTriggerReason:
    """Band net-delta drift per 1% spot move against the gamma bands."""
    label = "Gamma drift"
    if gamma_drift_pct is None:
        return HedgeTriggerReason(
            label=label,
            status=TriggerStatus.UNAVAILABLE,
            reason=(
                "no underlying quantity set, so drift per 1% move cannot be "
                "measured"
            ),
        )

    reason = (
        f"{format_pct(gamma_drift_pct, of='equity', places=2)} per 1% spot "
        f"move; inner line {format_band_edge(t.gamma_drift_moderate_pct)}%, "
        f"outer line {format_band_edge(t.gamma_drift_high_pct)}%"
    )
    if gamma_drift_pct < t.gamma_drift_moderate_pct:
        return HedgeTriggerReason(label, TriggerStatus.OK, reason)
    if gamma_drift_pct < t.gamma_drift_high_pct:
        return HedgeTriggerReason(label, TriggerStatus.MONITOR, reason)
    return HedgeTriggerReason(label, TriggerStatus.ACTION, reason)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def worst_rally_from_entry(
    portfolio: OptionPortfolio,
) -> tuple[float, str] | None:
    """Return the largest rally-since-entry across long puts (#297).

    A book-level reading of a per-tranche quantity. Each tranche has its own
    ``entry_spot``, and a ladder legged in over eighteen months has no single
    entry to measure from — so the worst leg is what answers "has the market
    moved away from where this book's protection was struck".

    A max is exactly the kind of reduction that loses the reader's ability to
    act, so the leg comes back with it. Expired legs are excluded (they are
    not protection any more), as are legs with no recorded ``entry_spot``.

    Args:
        portfolio: The book to read.

    Returns:
        ``(rally_pct, leg_label)`` for the most-rallied long put, or
        ``None`` when no long put has a usable ``entry_spot`` — unavailable,
        which is not the same as a 0% rally.

    """
    today = portfolio.valuation_date
    long_puts: list[tuple[float, OptionPosition | LegRecord]] = [
        (position.option.strike_price, position)
        for position in portfolio.positions
        if position.option.option_type == OptionType.PUT
        and position.quantity > 0
        and not is_expired(position, valuation_date=today)
    ]
    # A rally is measured from the entry spot and needs no option price.
    long_puts += [
        (leg.strike_price, leg)
        for leg in portfolio.unpriced_legs
        if leg.option_type == OptionType.PUT
        and leg.quantity > 0
        and leg.expiry > today.date()
    ]
    best: tuple[float, str] | None = None
    for strike, held in long_puts:
        rally = rally_from_entry_pct(held, portfolio.spot_price)
        if rally is None:
            continue
        if best is None or rally > best[0]:  # pylint: disable=unsubscriptable-object  # narrowed by the `is None or` short-circuit
            best = (rally, f"{OptionType.PUT.value} {format_strike(strike)}")
    return best


def rally_reason(
    worst: tuple[float, str] | None,
    t: HedgeTriggerThresholds,
) -> HedgeTriggerReason:
    """Band the book's worst rally-since-entry (handbook Rule 2).

    Public, unlike the other four ``_*_reason`` banders: the weekly digest
    reports this same book-level reading (#297), and mirroring the banding
    there would be a second place for the handbook's thresholds to drift.

    **The label names the basis (#412).** Rally-since-entry is computed on
    two bases by two producers — per tranche from each leg's own
    ``entry_spot``
    (:func:`~deltadewa.analysis.roll_status._rally_trigger_verdict`, all
    four handbook bands) and book-level as the worst leg (here, banded on
    the outer two). The split is deliberate and documented in
    ``docs/part-x-coverage.md``'s "Two surfaces, one evaluator", but a
    reader seeing a book-level figure beside a per-leg column had nothing
    on screen telling them which was which — and if every leg happens to
    share one entry spot, as this program's book does, the two readings are
    numerically identical and the distinction is invisible. So the basis
    now travels with the label, the same way the roll-status table already
    marks its convexity column "(book)". ``weekly_snapshot`` already
    labelled its own crossing "(worst leg)"; this brings the panel and the
    console into line with it.
    """
    label = "Rally since entry (book — worst leg)"
    if worst is None:
        return HedgeTriggerReason(
            label=label,
            status=TriggerStatus.UNAVAILABLE,
            reason=(
                "no long put has a recorded entry spot, so the rally"
                " trigger cannot be measured"
            ),
        )

    rally, leg = worst
    edges = (
        t.rally_monitor_pct,
        t.rally_review_pct,
        t.rally_action_pct,
        t.rally_urgent_pct,
    )
    shown = display_matching(
        rally,
        lambda value: sum(value >= edge for edge in edges),
        signed=True,
    )
    reading = f"{leg} is {shown}% from its entry spot"
    if rally >= t.rally_action_pct:
        band = (
            f"{format_band_edge(t.rally_urgent_pct)}% urgent band"
            if rally >= t.rally_urgent_pct
            else f"{format_band_edge(t.rally_action_pct)}% action band"
        )
        return HedgeTriggerReason(
            label=label,
            status=TriggerStatus.ACTION,
            reason=(
                f"{reading}, at or past the {band} — strikes are likely too"
                " deep OTM; roll the ladder closer to spot"
            ),
        )
    if t.rally_review_pct <= rally < t.rally_action_pct:
        return HedgeTriggerReason(
            label=label,
            status=TriggerStatus.MONITOR,
            reason=(
                f"{reading}, in the "
                f"{format_band_edge(t.rally_review_pct)}-"
                f"{format_band_edge(t.rally_action_pct)}% review band, where "
                "each such leg's"
                " crash convexity is rechecked (Roll status by tranche)"
            ),
        )
    if rally >= t.rally_monitor_pct:
        return HedgeTriggerReason(
            label=label,
            status=TriggerStatus.MONITOR,
            reason=(
                f"{reading}, past the "
                f"{format_band_edge(t.rally_monitor_pct)}% monitor band and "
                f"below the {format_band_edge(t.rally_action_pct)}% action "
                "band —"
                " recompute crash convexity at current spot"
            ),
        )
    return HedgeTriggerReason(
        label=label,
        status=TriggerStatus.OK,
        reason=(
            f"{reading}, below the "
            f"{format_band_edge(t.rally_monitor_pct)}% monitor band"
        ),
    )


def evaluate_hedge_trigger_set(
    portfolio: OptionPortfolio,
    thresholds: HedgeTriggerThresholds | None = None,
) -> HedgeTriggerSet:
    """Evaluate every hedge rebalance trigger for *portfolio*.

    The pure counterpart of :func:`evaluate_hedge_triggers`: same metrics,
    same thresholds, same firing points — but returned as structured
    statuses and reasons instead of printed. This is what a dashboard
    renders.

    Args:
        portfolio: Live ``OptionPortfolio``. Never mutated.
        thresholds: Optional :class:`HedgeTriggerThresholds`. Pass ``None``
            for the built-in defaults; production callers should pass
            ``HedgeTriggerThresholds.from_ips(ips_config.triggers)`` so no
            threshold comes from a dataclass literal.

    Returns:
        The triggers and the raw metrics behind them.

    """
    t = thresholds or HedgeTriggerThresholds()
    # Evaluate DTE/expiry against the portfolio's (what-if) valuation date, not
    # the wall clock, so a moved valuation date moves the trigger logic.
    now = portfolio.valuation_date
    stats = portfolio.summary_stats()
    # A lot nothing prices is in no Greek, so delta, theta and gamma over the
    # rest are not the book's (A1). An expiry needs no price: it is counted.
    unpriced = len(portfolio.unpriced_legs)

    delta_ratio_deviation_pct = (
        None
        if unpriced
        else delta_deviation_from_target(
            stats["net_delta"],
            stats["underlying_quantity"],
            t.target_delta_ratio_pct,
        )
    )

    maturities = [
        *(pos.option.maturity_date for pos in portfolio.positions),
        *(leg.maturity_date for leg in portfolio.unpriced_legs),
    ]
    days_to_nearest_expiry = min(
        (days_between(now, maturity) for maturity in maturities),
        default=999,
    )
    near_expiry = [
        maturity
        for maturity in maturities
        if days_between(now, maturity) < t.expiry_urgent_days
    ]

    theta_cost_per_day = abs(stats["total_theta"])
    theta_annual_cost = theta_cost_per_day * const.DAYS_PER_YEAR

    # Theta cost is a % of the hedged equity; unavailable (not a fabricated 0)
    # when there is no underlying position to measure it against.
    portfolio_value = abs(stats["underlying_quantity"] * portfolio.spot_price)
    theta_cost_pct: float | None = (
        (theta_annual_cost / portfolio_value * 100)
        if portfolio_value > 0 and not unpriced
        else None
    )

    total_gamma = abs(stats["total_gamma"])
    gamma_drift = (
        None
        if unpriced
        else gamma_drift_from_spot(
            stats["total_gamma"],
            portfolio.spot_price,
            stats["underlying_quantity"],
        )
    )

    actions = _build_action_list(
        stats,
        delta_ratio_deviation_pct,
        near_expiry,
        days_to_nearest_expiry,
        theta_cost_pct,
        gamma_drift,
        t,
    )

    worst_rally = worst_rally_from_entry(portfolio)

    delta = _delta_reason(delta_ratio_deviation_pct, t)
    theta = _theta_reason(theta_cost_pct, t)
    gamma = _gamma_reason(gamma_drift, t)
    if unpriced:
        delta, theta, gamma = (
            _left_unmeasured(reason, unpriced)
            for reason in (delta, theta, gamma)
        )

    return HedgeTriggerSet(
        delta=delta,
        expiry=_expiry_reason(days_to_nearest_expiry, t),
        theta=theta,
        gamma=gamma,
        rally=rally_reason(worst_rally, t),
        metrics=HedgeTriggerResult(
            delta_ratio_deviation_pct=delta_ratio_deviation_pct,
            days_to_nearest_expiry=days_to_nearest_expiry,
            near_expiry_count=len(near_expiry),
            theta_cost_pct=theta_cost_pct,
            total_gamma=total_gamma,
            gamma_drift_pct=gamma_drift,
            actions=actions,
        ),
    )


def evaluate_hedge_triggers(
    portfolio: OptionPortfolio,
    reporter: ConsoleReporter,
    thresholds: HedgeTriggerThresholds | None = None,
) -> HedgeTriggerResult:
    """Evaluate hedge decision triggers and print a formatted alert report.

    Reproduces the five-section "Hedge Decision Triggers" notebook cell:

    1. **Delta hedge effectiveness** — drift vs the target hedge ratio
    2. **Position expiration status** — nearest expiry and urgent positions
    3. **Time decay cost** — annualised theta as % of portfolio
    4. **Gamma exposure** — portfolio-level gamma risk
    5. **Recommended actions** — priority-ordered action list

    Parameters
    ----------
    portfolio:
        Live ``OptionPortfolio`` instance.
    reporter:
        ``ConsoleReporter`` for headers, status messages, and dividers.
    thresholds:
        Optional :class:`HedgeTriggerThresholds` to override the defaults.
        Pass ``None`` (or omit) to use the built-in defaults.

    Returns
    -------
    HedgeTriggerResult
        Structured result for programmatic use or testing.
        The function also prints the full formatted report as a side-effect.

    """
    t = thresholds or HedgeTriggerThresholds()
    triggers = evaluate_hedge_trigger_set(portfolio, t)
    metrics = triggers.metrics
    now = portfolio.valuation_date
    stats = portfolio.summary_stats()

    # Only the console form needs the positions themselves (it names each
    # one); the structured form carries the count.
    near_expiry_positions = [
        pos
        for pos in portfolio.positions
        if days_between(now, pos.option.maturity_date) < t.expiry_urgent_days
    ]
    theta_cost_per_day = abs(stats["total_theta"])
    theta_annual_cost = theta_cost_per_day * const.DAYS_PER_YEAR

    reporter.header("  HEDGE DECISION TRIGGERS")
    print()

    unpriced = len(portfolio.unpriced_legs)
    _print_delta_trigger(
        stats,
        metrics.delta_ratio_deviation_pct,
        triggers.delta.status,
        reporter,
        t,
        unpriced,
    )
    _print_expiry_trigger(
        portfolio,
        near_expiry_positions,
        metrics.days_to_nearest_expiry,
        triggers.expiry.status,
        reporter,
        t,
        now,
    )
    _print_theta_trigger(
        theta_annual_cost,
        theta_cost_per_day,
        metrics.theta_cost_pct,
        triggers.theta.status,
        reporter,
        unpriced,
    )
    _print_gamma_trigger(
        metrics.total_gamma,
        metrics.gamma_drift_pct,
        triggers.gamma.status,
        reporter,
        unpriced,
    )
    _print_rally_trigger(triggers.rally, reporter)
    _print_action_summary(metrics.actions, reporter, t)

    return metrics


# ---------------------------------------------------------------------------
# Private section printers
# ---------------------------------------------------------------------------


def _shares_to_target(
    stats: dict[str, Any],
    t: HedgeTriggerThresholds,
) -> float:
    """Underlying shares needed to restore the target net-delta ratio.

    Positive = buy, negative = sell. Restores ``net_delta`` to
    ``target_delta_ratio_pct`` of the equity position (rather than to full
    neutrality). Equivalent to the option-delta adjustment toward target.
    """
    target_net_delta = (
        t.target_delta_ratio_pct / 100.0 * stats["underlying_quantity"]
    )
    return float(target_net_delta - stats["net_delta"])


def _missing(unpriced: int) -> str:
    """Say why a console reading is unavailable."""
    return (
        lots_not_priced(unpriced) if unpriced else "no underlying_quantity set"
    )


def _print_delta_trigger(  # pylint: disable=too-many-arguments  # a printer over one already-banded trigger; every argument is a distinct print input
    stats: dict[str, Any],
    delta_ratio_deviation_pct: float | None,
    status: TriggerStatus,
    reporter: ConsoleReporter,
    t: HedgeTriggerThresholds,
    unpriced: int,
) -> None:
    print("1️⃣  DELTA HEDGE EFFECTIVENESS:")
    reporter.divider()
    if delta_ratio_deviation_pct is None or status is TriggerStatus.UNAVAILABLE:
        reporter.warning(
            f"    Net delta vs target: unavailable - {_missing(unpriced)}",
        )
        if not unpriced:
            print("     → Set the equity position to measure the hedge ratio")
        print()
        return

    deviation_label = (
        f"    Net delta vs target: {delta_ratio_deviation_pct:+.1f}pp from "
        f"{t.target_delta_ratio_pct:.0f}% target"
    )
    if status is TriggerStatus.OK:
        reporter.success(f"{deviation_label} - ON TARGET")
        print("     → Hedge ratio is at target, no action needed")
    elif status is TriggerStatus.MONITOR:
        direction = (
            "under-hedged" if delta_ratio_deviation_pct > 0 else "over-hedged"
        )
        reporter.warning(f"{deviation_label} - MONITOR")
        print(
            f"     → {direction}; rebalance if deviation exceeds "
            f"{t.delta_ratio_deviation_action_pct:.0f}pp",
        )
        print(
            f"     → Current net delta: {stats['net_delta']:.0f} "
            f"vs {stats['underlying_quantity']:.0f} equity",
        )
    else:
        direction = (
            "under-hedged" if delta_ratio_deviation_pct > 0 else "over-hedged"
        )
        shares = _shares_to_target(stats, t)
        verb = "Buy" if shares > 0 else "Sell"
        reporter.error(f"{deviation_label} - ACTION REQUIRED")
        print(f"     → Hedge is {direction} vs target!")
        print(
            f"     → {verb} {abs(shares):.0f} shares to restore the "
            f"{t.target_delta_ratio_pct:.0f}% target ratio",
        )
        print(
            f"     → Or adjust option delta by ~{abs(shares):.0f} to target",
        )
    print()


def _print_expiry_trigger(  # pylint: disable=too-many-arguments  # a printer over one already-banded trigger; every argument is a distinct print input
    portfolio: OptionPortfolio,
    near_expiry_positions: list[Any],
    days_to_nearest_expiry: int,
    status: TriggerStatus,
    reporter: ConsoleReporter,
    t: HedgeTriggerThresholds,
    now: datetime.datetime,
) -> None:
    print("2️⃣  POSITION EXPIRATION STATUS:")
    reporter.divider()
    if status is TriggerStatus.OK:
        reporter.success(
            f"    Nearest expiry: {days_to_nearest_expiry} days - NO URGENCY",
        )
    elif status is TriggerStatus.MONITOR:
        reporter.warning(
            f"    Nearest expiry: {days_to_nearest_expiry} days - "
            f"PLAN ROLLS WITHIN {t.expiry_soon_days} DAYS",
        )

        # Per-position details inside the soon-but-not-urgent window. The
        # maturity column is a date string; `days_between` compares calendar
        # dates, so the tz-stripping dance this used to need is gone and the
        # count matches the scalar triggers above exactly (#182).
        df_positions = portfolio.to_dataframe()
        if (
            not df_positions.empty
            and "days_to_expiry" not in df_positions.columns
        ):
            df_positions["days_to_expiry"] = df_positions["maturity"].apply(
                lambda x: days_between(now, pd.to_datetime(x)),
            )
        urgent_theta = (
            df_positions[df_positions["days_to_expiry"] < t.expiry_urgent_days][
                "position_theta"
            ].sum()
            if not df_positions.empty
            else 0.0
        )
        soon_theta = (
            df_positions[
                (df_positions["days_to_expiry"] >= t.expiry_urgent_days)
                & (df_positions["days_to_expiry"] < t.expiry_soon_days)
            ]["position_theta"].sum()
            if not df_positions.empty
            else 0.0
        )
        print(
            f"  • Urgent positions (<{t.expiry_urgent_days}d): "
            f"Burning ${abs(urgent_theta):.2f}/day",
        )
        print(
            f"  • Near-term positions ({t.expiry_urgent_days}-"
            f"{t.expiry_soon_days}d): "
            f"Burning ${abs(soon_theta):.2f}/day",
        )
        print("  • Recommendation: Focus rolls on urgent positions first")
    else:
        reporter.error(
            f"    {len(near_expiry_positions)} position(s) expiring in "
            f"<{t.expiry_urgent_days} days - IMMEDIATE ACTION REQUIRED",
        )
        for pos in near_expiry_positions:
            days_left = days_between(now, pos.option.maturity_date)
            reporter.warning(
                f"    {pos.option.option_type.upper()} "
                f"${pos.option.strike_price:.0f} expires in {days_left}d",
            )
        print("     → IMMEDIATE ACTION:  Roll or close these positions")
    reporter.divider()
    print()


def _print_theta_trigger(  # pylint: disable=too-many-arguments  # a printer over one already-banded trigger; every argument is a distinct print input
    theta_annual_cost: float,
    theta_cost_per_day: float,
    theta_cost_pct: float | None,
    status: TriggerStatus,
    reporter: ConsoleReporter,
    unpriced: int,
) -> None:
    # As with the gamma printer: the banding moved to _theta_reason, and
    # this output names no threshold, so no thresholds argument survives.
    print("3️⃣  TIME DECAY COST:")
    reporter.divider()
    if theta_cost_pct is None or status is TriggerStatus.UNAVAILABLE:
        reporter.warning(
            f"    Theta cost: unavailable - {_missing(unpriced)}",
        )
        if not unpriced:
            print(f"     → Annual theta: ${theta_annual_cost:,.0f}/yr")
            print("     → Set the equity position to measure cost as % of book")
        print()
        return
    if status is TriggerStatus.OK:
        reporter.success(
            f"    Annual theta cost: ${theta_annual_cost:,.0f} "
            f"({theta_cost_pct:.2f}% of portfolio) - EXCELLENT",
        )
        print(f"     → Daily bleed:  ${theta_cost_per_day:.2f}/day")
        print("     → Hedge cost is very reasonable")
    elif status is TriggerStatus.MONITOR:
        reporter.warning(
            f"    Annual theta cost: ${theta_annual_cost:,.0f} "
            f"({theta_cost_pct:.2f}% of portfolio) - ACCEPTABLE",
        )
        print(f"     → Daily bleed: ${theta_cost_per_day:.2f}/day")
        print("     → Monitor if hedge is providing sufficient protection")
    else:
        reporter.error(
            f"    Annual theta cost: ${theta_annual_cost:,.0f} "
            f"({theta_cost_pct:.2f}% of portfolio) - EXPENSIVE",
        )
        print(f"     → Daily bleed: ${theta_cost_per_day:.2f}/day")
        print(
            "     → Consider:  Moving strikes further OTM, using longer dated"
            " options, or reducing hedge size",
        )
    print()


def _print_rally_trigger(
    rally: HedgeTriggerReason,
    reporter: ConsoleReporter,
) -> None:
    """Print the handbook Rule 2 rally reading (#297).

    A fifth section. Until #297 this module printed four, because the IPS
    key for this trigger was validated and read by nothing; the printed
    output is deliberately no longer identical to M2.7's, and this is the
    only reason it changed.

    Takes the already-banded ``HedgeTriggerReason`` rather than a metric
    plus thresholds: ``_rally_reason`` names the band and its recommended
    action in the reason itself, so re-deriving anything here would be a
    second opinion on a settled reading.
    """
    print("5️⃣  RALLY SINCE ENTRY (BOOK — WORST LEG):")
    reporter.divider()
    label = f"    {rally.reason}"
    if rally.status is TriggerStatus.UNAVAILABLE:
        reporter.warning("    Rally since entry: unavailable")
        print("     → Record entry_spot on the long puts to measure it")
    elif rally.status is TriggerStatus.OK:
        reporter.success(f"{label} - IN RANGE")
    elif rally.status is TriggerStatus.MONITOR:
        reporter.warning(f"{label} - MONITOR")
        print("     → Recompute crash convexity at current spot")
    else:
        reporter.error(f"{label} - ACTION REQUIRED")
        print("     → Roll the ladder closer to current spot")
    print()


def _print_gamma_trigger(
    total_gamma: float,
    gamma_drift_pct: float | None,
    status: TriggerStatus,
    reporter: ConsoleReporter,
    unpriced: int,
) -> None:
    # No ``thresholds`` argument, unlike the other three printers: once the
    # banding moved to _gamma_reason this printer stopped naming any
    # threshold in its output, so carrying one would be decoration.
    print("4️⃣  GAMMA EXPOSURE:")
    reporter.divider()
    if gamma_drift_pct is None or status is TriggerStatus.UNAVAILABLE:
        reporter.warning(
            f"    Gamma drift: unavailable - {_missing(unpriced)}",
        )
        if not unpriced:
            print("     → Set the equity position to measure gamma drift")
        print()
        return

    label = (
        f"    Gamma drift: {gamma_drift_pct:.2f}% of equity per 1% move "
        f"(gamma {total_gamma:.2f})"
    )
    if status is TriggerStatus.OK:
        reporter.success(f"{label} - LOW RISK")
        print("     → Delta will be stable as spot moves")
    elif status is TriggerStatus.MONITOR:
        reporter.warning(f"{label} - MODERATE")
        print("     → Delta will change moderately with spot price moves")
        print("     → May need intraday rebalancing on large moves")
    else:
        reporter.error(f"{label} - HIGH RISK")
        print("     → Delta is highly sensitive to spot price changes")
        print("     → Expect frequent rebalancing needs")
        print("     → Consider spreading strikes to reduce gamma concentration")
    print()


def _build_action_list(
    stats: dict[str, Any],
    delta_ratio_deviation_pct: float | None,
    near_expiry_positions: list[Any],
    days_to_nearest_expiry: int,
    theta_cost_pct: float | None,
    gamma_drift_pct: float | None,
    t: HedgeTriggerThresholds,
) -> list[tuple[str, str]]:
    """Build a priority-ordered list of (label, description) action tuples."""
    actions: list[tuple[str, str]] = []

    # Urgent
    if near_expiry_positions:
        actions.append(
            (
                "🔴 URGENT",
                (
                    f"Roll {len(near_expiry_positions)} "
                    "expiring position(s) → Use the roll planner"
                ),
            ),
        )
    if (
        delta_ratio_deviation_pct is not None
        and abs(delta_ratio_deviation_pct) > t.delta_ratio_deviation_action_pct
    ):
        shares = _shares_to_target(stats, t)
        side = "buy" if shares > 0 else "sell"
        actions.append(
            (
                "🔴 URGENT",
                (
                    f"Rebalance delta ({side} {abs(shares):.0f} shares) to "
                    f"restore the {t.target_delta_ratio_pct:.0f}% target ratio"
                ),
            ),
        )

    # Important but not urgent
    if (
        days_to_nearest_expiry <= t.expiry_soon_days
        and not near_expiry_positions
    ):
        actions.append(
            (
                "🟡 SOON",
                "Plan rolls for approaching expiration → Use the roll planner",
            ),
        )
    if (
        delta_ratio_deviation_pct is not None
        and t.delta_ratio_deviation_warn_pct
        < abs(delta_ratio_deviation_pct)
        <= t.delta_ratio_deviation_action_pct
    ):
        actions.append(
            (
                "🟡 SOON",
                (
                    "Monitor net delta vs target "
                    f"({delta_ratio_deviation_pct:+.1f}pp from target) → "
                    "May need adjustment"
                ),
            ),
        )
    if (
        theta_cost_pct is not None
        and theta_cost_pct > t.theta_cost_acceptable_pct
    ):
        actions.append(
            (
                "🟡 REVIEW",
                "Theta cost is high → Consider structure optimization",
            ),
        )

    # Monitoring
    if gamma_drift_pct is not None and gamma_drift_pct > t.gamma_drift_high_pct:
        actions.append(
            (
                "🟢 MONITOR",
                "High gamma drift → Watch for delta changes on large moves",
            ),
        )

    return actions


def _print_action_summary(
    actions: list[tuple[str, str]],
    reporter: ConsoleReporter,
    t: HedgeTriggerThresholds,
) -> None:
    reporter.header("📌 RECOMMENDED ACTIONS (Priority Order)")
    if not actions:
        reporter.success(
            " No immediate actions required - portfolio is well-managed",
        )
        print("\n  Continue monitoring:")
        print(
            f"    • Net delta vs target (rebalance if "
            f">{t.delta_ratio_deviation_action_pct:.0f}pp from target)",
        )
        print(
            f"    • Approaching expirations (roll before "
            f"<{t.expiry_urgent_days} days)",
        )
        print("    • Theta bleed relative to protection value")
    else:
        for i, (priority, action) in enumerate(actions, 1):
            print(f"\n{i}. {priority}:  {action}")
    print()
    reporter.divider()
