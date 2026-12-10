"""Per-tranche roll status evaluation driven by ips.yaml thresholds.

Combines existing health metrics (crash convexity) with new entry-tracking
data (``OptionPosition.entry_spot``/``entry_date``) to produce a
HOLD/MONITOR/REVIEW/ROLL verdict for every position in a portfolio, or
``EXPIRED`` for a leg that is already gone (#373).
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Literal

from deltadewa.analysis.base import PortfolioAnalyzer
from deltadewa.analysis.convexity_band import (
    CONVEXITY_BASIS,
    COULD_NOT_BE_MEASURED,
    NOT_MEASURED,
    UNMEASURED_NOT_BREACHING,
    ConvexityGrade,
    ConvexityGrading,
    grade_convexity,
    matching_places,
)
from deltadewa.analysis.crash_repricing import (
    CrashShock,
    crash_hedge_value,
    hedge_value,
    is_expired,
)
from deltadewa.clock import days_between, days_in_months_before
from deltadewa.constants import OptionType
from deltadewa.formatters.values import (
    format_date,
    format_days,
    format_pct,
    format_pct_band,
)
from deltadewa.portfolio.vol_quote import (
    BeyondChainError,
    ChainGapError,
    NoSurfaceError,
    UnmeasuredVolError,
)
from deltadewa.valuation import OptionValuation

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import date

    from deltadewa.ips_config import IpsConfig, IpsTriggers
    from deltadewa.portfolio.book_record import LegRecord
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.portfolio.position import OptionPosition

_logger = logging.getLogger(__name__)


class RollVerdict(StrEnum):
    """Per-tranche roll recommendation.

    ``HOLD < MONITOR < REVIEW < ROLL`` is the urgency scale, and
    :data:`_SEVERITY` is the only place it is written down.

    ``EXPIRED`` (#373) is deliberately **not on that scale**. It is a
    lifecycle fact, not a policy grade -- the same disposition
    :class:`~deltadewa.analysis.position_aging.ExpiryBucketLabel` gives its
    own ``EXPIRED`` member, and read off the same boundary
    (:func:`~deltadewa.analysis.crash_repricing.is_expired`) rather than an
    IPS threshold. An expired leg is not urgent, it is gone: ranking it
    above ``ROLL`` would let it dominate a headline over a real roll, and
    below ``HOLD`` would read as "fine". So it gets no severity at all and
    every reduction over verdicts iterates :data:`GRADABLE_VERDICTS`.
    """

    HOLD = "HOLD"
    MONITOR = "MONITOR"
    REVIEW = "REVIEW"
    ROLL = "ROLL"
    EXPIRED = "EXPIRED"


_SEVERITY: dict[RollVerdict, int] = {
    RollVerdict.HOLD: 0,
    RollVerdict.MONITOR: 1,
    RollVerdict.REVIEW: 2,
    RollVerdict.ROLL: 3,
}

GRADABLE_VERDICTS: Final[frozenset[RollVerdict]] = frozenset(_SEVERITY)
"""The verdicts that sit on the urgency scale -- everything but ``EXPIRED``.

Callers reducing many records to one (the digest's worst-verdict line, a
panel headline) must filter on this rather than assuming every member of
:class:`RollVerdict` has a severity.
"""

_EXPIRED_TRIGGER_REASON: Final[str] = "not evaluated - leg expired"
"""Stand-in reason for an expired leg's three (un-run) roll triggers.

An expired leg short-circuits before any trigger is evaluated, so the
per-trigger cells have nothing real to report. Saying so beats rendering
three readings computed from a negative day count.
"""

RollTriggerName = Literal["time", "convexity", "rally"]
"""The three roll triggers a verdict is the worst of."""

TRIGGER_PRECEDENCE: Final[tuple[RollTriggerName, ...]] = (
    "time",
    "convexity",
    "rally",
)
"""Which trigger is named when more than one is at the leg's worst grade.

Time first because Rule 1 is the rule with a calendar behind it, convexity
second because it is the book's own outcome, rally last because it is an
input to the other two (a rally only matters through what it did to
convexity). One order for every surface that says what drove a verdict: the
roll status table's reason (:func:`verdict_reason`) and the roll plan's
rationale (``roll_planner``) both read it, so a leg's verdict and its action
cannot name different triggers for the same tie (#461).
"""


@dataclass(frozen=True)
class MoneynessDrift:
    """%OTM at entry vs now, and the drift between them.

    %OTM is signed so positive always means "out of the money": for a
    CALL, ``(strike - spot) / spot * 100``; for a PUT,
    ``(spot - strike) / spot * 100``.
    """

    entry_otm_pct: float | None
    current_otm_pct: float
    drift_pct: float | None


@dataclass(frozen=True)
class TriggerReason:
    """One roll trigger's verdict and the plain-language reason for it."""

    verdict: RollVerdict
    reason: str
    #: Whether the trigger could not be read at all. Its verdict is then
    #: ``HOLD`` because it cannot fire, which is not the same as clear.
    unmeasured: bool = False


@dataclass(frozen=True)
class RollStatusRecord:
    """One row of the roll status table — one option tranche.

    Two convexity numbers, deliberately (#306). ``crash_convexity_pct`` is
    the **book's** crash convexity, which is what
    ``convexity_target_min_pct``/``_max_pct`` band and what
    ``convexity_trigger`` grades — the IPS target is stated against the whole
    book, so the gate cannot be applied per leg. Before #306 that book figure
    was the only one here, repeated down a per-tranche column as though each
    tranche had been tested on its own.

    ``leg_convexity_contribution_pct`` is **this leg's share** of it, in the
    same units (percentage points of the protected book), computed on the same
    :class:`~deltadewa.analysis.crash_repricing.CrashShock`. Contributions are
    exactly additive: they sum to ``crash_convexity_pct``, because both terms
    of the ratio are sums over legs and the denominator is constant. That is
    the number that answers *which* tranche to roll, which the book figure
    never could.

    It is ``None`` — not ``0.0`` — for an expired leg, which
    :func:`~deltadewa.analysis.crash_repricing.crash_hedge_value` excludes
    from pricing entirely (#362). Zero would read as "this leg is worthless";
    ``None`` reads as "this leg was not priced", which is what happened.

    ``roll_window_days`` is the window the time trigger compares, as the float
    it is (``roll_at_months_remaining`` x the calendar month), not rounded to
    a whole day: a 4.55-month window is 136.5 days, and a sentence or a
    column that printed 136 would disagree with a trigger that fires at 136
    and not at 137 only because day counts are whole (#470). Print it with
    ``:g``.

    ``convexity`` is the referee's grading
    (:func:`~deltadewa.analysis.convexity_band.grade_convexity`) of
    ``crash_convexity_pct`` against the band beside it, resolved once here so
    every consumer reads one grade rather than repeating the comparison
    (#408, #434). ``convexity_target_met`` is derived from it, never stored.
    Like ``crash_convexity_pct`` itself it is a **book-level** fact, so it is
    populated for an expired leg too — the book has a convexity standing
    whether or not this particular leg contributed to it.
    """

    position: OptionPosition
    moneyness: MoneynessDrift
    days_to_maturity: int
    roll_window_days: float
    crash_convexity_pct: float | None
    leg_convexity_contribution_pct: float | None
    convexity_target_min_pct: float
    convexity_target_max_pct: float
    convexity: ConvexityGrading
    verdict: RollVerdict
    estimated_roll_up_cost: float | None
    time_trigger: TriggerReason
    convexity_trigger: TriggerReason
    rally_trigger: TriggerReason
    #: Why a roll cost that was wanted is unmeasured, else ``None``.
    roll_cost_gap: str | None = None

    @property
    def convexity_target_met(self) -> bool | None:
        """Whether the book's convexity is in band; ``None`` if unmeasured."""
        return self.convexity.meets

    @property
    def partly_unmeasured(self) -> bool:
        """Whether a trigger could not be read on a leg that was graded."""
        return self.verdict is not RollVerdict.EXPIRED and any(
            trigger.unmeasured
            for trigger in (
                self.time_trigger,
                self.convexity_trigger,
                self.rally_trigger,
            )
        )


def _otm_pct(option_type: OptionType, spot: float, strike: float) -> float:
    if option_type == OptionType.CALL:
        return (strike - spot) / spot * 100
    return (spot - strike) / spot * 100


def compute_moneyness_drift(
    position: OptionPosition,
    current_spot: float,
) -> MoneynessDrift:
    """Compute %OTM at entry vs now for *position*.

    Returns ``entry_otm_pct=None`` and ``drift_pct=None`` when the position
    has no recorded ``entry_spot`` (e.g. imported from a file predating
    entry tracking).
    """
    current_otm_pct = _otm_pct(
        position.option.option_type,
        current_spot,
        position.option.strike_price,
    )

    if position.entry_spot is None:
        return MoneynessDrift(
            entry_otm_pct=None,
            current_otm_pct=current_otm_pct,
            drift_pct=None,
        )

    entry_otm_pct = _otm_pct(
        position.option.option_type,
        position.entry_spot,
        position.option.strike_price,
    )
    return MoneynessDrift(
        entry_otm_pct=entry_otm_pct,
        current_otm_pct=current_otm_pct,
        drift_pct=current_otm_pct - entry_otm_pct,
    )


def roll_target_vol(
    portfolio: OptionPortfolio,
    position: OptionPosition,
    new_strike: float,
) -> float:
    """Return the volatility a roll's new strike is priced at: the chain's.

    The new strike has its own IV on the chain's smile, at the rate and yield
    the held leg's IV was solved at, so the cost of the roll is measured on
    one surface. Where the chain cannot price it the cost is unmeasured, as a
    candidate at that strike is everywhere else: the held leg's own IV is no
    stand-in, since on a skewed chain it misstates the cost badly.

    Raises:
        UnmeasuredVolError: The chain cannot price that strike, or reading it
            failed (logged). Both callers catch it: this is on the digest's
            build path.

    """
    try:
        return portfolio.candidate_vol(
            strike=new_strike,
            maturity=position.option.maturity_date,
            option_type=position.option.option_type,
        ).vol
    except UnmeasuredVolError:
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught  # contained: raised again as unmeasured, which both callers catch
        # An unexpected fault in a chain read must not take the whole digest
        # (and so the send and the heartbeat) down for one estimate.
        _logger.exception(
            "reading the candidate surface for a roll's new strike failed",
        )
        msg = "reading the chain for a roll's new strike failed"
        raise UnmeasuredVolError(msg) from exc


def roll_cost_gap(exc: UnmeasuredVolError) -> str:
    """Say in a few words why a roll's cost is unmeasured."""
    if isinstance(exc, NoSurfaceError):
        return "there is no option chain"
    if isinstance(exc, BeyondChainError):
        return "the expiry is past the chain's last"
    if isinstance(exc, ChainGapError):
        return "the chain has no usable quotes at the new strike"
    return "the chain could not be read; see the log"


def estimate_roll_up_cost(
    position: OptionPosition,
    new_strike: float,
    vol: float,
) -> float:
    """Estimate the cash cost of rolling *position* to *new_strike*.

    Prices a same-maturity option at *new_strike* using *vol* and the
    position's current spot/rate/dividend/valuation date (i.e.
    ``position.option``'s current market snapshot), and returns
    ``(new_price - current_price) * quantity * contract_size``. Positive
    means the roll costs money; negative means it's a credit.
    """
    new_option = OptionValuation(
        spot_price=position.option.spot_price,
        strike_price=new_strike,
        maturity_date=position.option.maturity_date,
        volatility=vol,
        risk_free_rate=position.option.risk_free_rate,
        dividend_yield=position.option.dividend_yield,
        option_type=position.option.option_type,
        valuation_date=position.option.valuation_date,
        exercise_style=position.exercise_style,
    )
    multiplier = position.quantity * position.contract_size
    return (new_option.price() - position.option.price()) * multiplier


def time_trigger_phrase(
    days_to_maturity: int,
    roll_window_days: float,
    review_buffer: float,
    verdict: RollVerdict,
) -> str:
    """State Rule 1's rule, worded for the verdict it produced (#463).

    The old reason, "NNNd to maturity, 180d roll window", was one string for
    all three verdicts, and read as though a leg in the buffer were already
    past the window. It was graded REVIEW because it sits in the review buffer.
    This says which side of the window the leg is on and where both edges
    are:

    - ROLL: ``inside the roll window (opens at 180 days)``
    - REVIEW: ``approaching the roll window (opens at 180 days; review
      starts at 270 days)``
    - HOLD: ``not near the roll window (opens at 180 days; review starts at
      270 days)``

    Both numbers are read from the IPS (``roll_at_months_remaining`` calendar
    months before the leg's expiry, and x ``roll_review_buffer``), never
    written here. They
    print unrounded, so a non-integral edge shows as it is (``283.5 days``)
    rather than rounding to a day the trigger does not fire on.

    Args:
        days_to_maturity: Calendar days to expiry.
        roll_window_days: The roll window, in days (the ROLL edge).
        review_buffer: ``triggers.roll_review_buffer``; the REVIEW edge is
            the window times this.
        verdict: The time trigger's own verdict for the leg.

    Returns:
        The reason sentence, leading with the leg's own day count.

    """
    review_days = _review_days(roll_window_days, review_buffer)
    window = format_days(roll_window_days)
    edges = f"(opens at {window}; review starts at {format_days(review_days)})"
    if verdict is RollVerdict.ROLL:
        rule = f"inside the roll window (opens at {window})"
    elif verdict is RollVerdict.REVIEW:
        rule = f"approaching the roll window {edges}"
    else:
        rule = f"not near the roll window {edges}"
    return f"{format_days(days_to_maturity)} to maturity \u2014 {rule}"


def _edge(days: float) -> float:
    """Drop binary float error from a day edge (#579).

    4.1 months is 122.99999999999999 days in floating point, so a leg with
    exactly 123 days left read as outside the window. A half or quarter day
    that policy really means is kept.
    """
    return round(days, 6)


def time_window_days(triggers: IpsTriggers, expiry: date) -> float:
    """Return the roll window in days: the time trigger's ROLL edge.

    The policy counts it in calendar months before the leg's own *expiry*,
    so its length in days depends on the expiry by a few days.
    """
    return _edge(
        days_in_months_before(expiry, triggers.roll_at_months_remaining),
    )


def _review_days(roll_window_days: float, review_buffer: float) -> float:
    return _edge(roll_window_days * review_buffer)


def review_edge_days(triggers: IpsTriggers, expiry: date) -> float:
    """Return the days to maturity at which the time trigger reads REVIEW."""
    return _review_days(
        time_window_days(triggers, expiry),
        triggers.roll_review_buffer,
    )


def _time_trigger_verdict(
    days_to_maturity: int,
    roll_window_days: float,
    review_buffer: float,
) -> TriggerReason:
    if days_to_maturity <= roll_window_days:
        verdict = RollVerdict.ROLL
    elif days_to_maturity <= _review_days(roll_window_days, review_buffer):
        verdict = RollVerdict.REVIEW
    else:
        verdict = RollVerdict.HOLD
    return TriggerReason(
        verdict,
        reason=time_trigger_phrase(
            days_to_maturity,
            roll_window_days,
            review_buffer,
            verdict,
        ),
    )


def convexity_unchecked(
    gradings: Iterable[ConvexityGrading],
    *,
    unpriced: int,
) -> str | None:
    """Say why a roll answer could not read the convexity trigger (#577).

    An unmeasured trigger grades ``HOLD``, which is not a "no". With a lot
    unpriced, the answer's own sentence about it already says why.

    Args:
        gradings: The convexity grading on each leg's record.
        unpriced: Held lots with no price.

    Returns:
        The clause naming what was not checked and why, or ``None``.

    """
    if unpriced or not any(
        g.grade is ConvexityGrade.UNMEASURED for g in gradings
    ):
        return None
    # The only other way the book's figure is not taken (#433).
    return "crash convexity, because no underlying holding is recorded"


def _convexity_trigger_verdict(convexity: ConvexityGrading) -> TriggerReason:
    """Grade the convexity trigger from the referee's grading.

    Below the floor is under-hedged and reads ``ROLL``; above the ceiling is
    over-hedged and reads ``MONITOR``; inside the band (inclusive) is
    ``HOLD``. The reading is shown and drives ``ON_BREACH``; it is not part
    of the leg's verdict, which is the worst of the time and rally triggers.
    An unmeasured reading is ``HOLD`` with a reason saying so: it is neither
    a breach nor a pass (#433).
    """
    if convexity.grade is ConvexityGrade.UNMEASURED:
        return TriggerReason(
            RollVerdict.HOLD,
            reason=(
                f"crash convexity {NOT_MEASURED}. {UNMEASURED_NOT_BREACHING}"
            ),
            unmeasured=True,
        )
    reason = (
        f"{convexity.display(of=CONVEXITY_BASIS)} crash convexity against "
        f"{convexity.band_display(of=None, sep='-')} band"
    )
    if convexity.grade is ConvexityGrade.BELOW:
        return TriggerReason(RollVerdict.ROLL, reason=reason)
    if convexity.grade is ConvexityGrade.ABOVE:
        return TriggerReason(
            RollVerdict.MONITOR,
            reason=(
                f"{reason}. No roll is asked for this: being over the band "
                "is a compliance breach, which the action queue asks about"
            ),
        )
    return TriggerReason(RollVerdict.HOLD, reason=reason)


def rally_from_entry_pct(
    position: OptionPosition | LegRecord,
    current_spot: float,
) -> float | None:
    """Percent the underlying has rallied since *position* was entered.

    ``(current_spot - entry_spot) / entry_spot * 100``, signed, so a
    selloff reads negative. This is the reading the handbook's `Rule 2 —
    Market Rally Rebalance Trigger
    <https://qwertytam.github.io/deltadewa-handbook/0.1/part-7/rolling-rules/#rule-2-market-rally-rebalance-trigger>`_
    bands, and it is measured from **the hedge's entry spot** — each
    tranche has its own, which is why this is a per-tranche reading and
    not a book-level one.

    Distinct from :class:`MoneynessDrift`'s ``drift_pct``, an entry-vs-now
    %OTM reading still carried on every record for display. The two are
    deterministically related for a given leg but on very different
    scales: a rally ``r`` on a put entered ``m``% OTM moves its moneyness
    by only ``(1 - m/100) * r/(1+r)`` percentage points, so the handbook's
    most severe rally band (>+20%) produces about 14 pp of drift on a
    15%-OTM put. A former strike-drift trigger banded ``drift_pct``
    directly against a flat 40 pp threshold — a handbook rule that no
    longer exists, and one this scale relationship meant could not fire in
    the direction that mattered; retired in #384, superseded by this
    rally-from-entry reading.

    Args:
        position: The tranche to measure, priced or not: only its entry
            spot is read.
        current_spot: Spot to measure against.

    Returns:
        Percent rally since entry, or ``None`` when the position has no
        recorded ``entry_spot`` — the reading is then unavailable, which is
        not the same as zero.

    """
    entry_spot = position.entry_spot
    if entry_spot is None or entry_spot == 0:
        return None
    return (current_spot - entry_spot) / entry_spot * 100.0


def _convexity_recheck(convexity: ConvexityGrading) -> str:
    """Resolve the REVIEW band's "if the convexity target is no longer met".

    One sentence, stating the recomputation and its answer, so the
    conditional never reaches a reader unevaluated (#408). Both branches
    quote the reading and the band they were measured against — the same
    never-a-bare-verdict convention every other reason in this module
    follows. The answer is the referee's grade, not a second comparison.
    """
    band = f"{convexity.band_display(of=None, sep='-')} IPS target band"
    shown = convexity.display(of=CONVEXITY_BASIS)
    if convexity.grade is ConvexityGrade.UNMEASURED:
        # The outcome is said here, once, because every surface already
        # renders this sentence: the band's condition could not be checked,
        # so it gives no roll action (#471). Not CHECKED, which asserts the
        # condition was checked and holds.
        return (
            f"Recomputed: crash convexity {COULD_NOT_BE_MEASURED}, so the"
            " target cannot be said to be met or not met: this band's"
            " condition could not be checked, and it gives no roll action."
            f" {UNMEASURED_NOT_BREACHING}"
        )
    if convexity.grade is ConvexityGrade.WITHIN:
        return (
            f"Recomputed: crash convexity {shown} is"
            f" still inside the {band}, so the protection target is met."
        )
    if convexity.grade is ConvexityGrade.ABOVE:
        # Rule 2 asks a roll up only when protection fell short. Over the
        # ceiling the target is met with room to spare, so this band asks
        # for no roll; the excess is a compliance breach, which the action
        # queue asks about (5.0.0).
        return (
            f"Recomputed: crash convexity {shown} is above"
            f" the {band}, so the target is not short: this band asks a roll"
            " up only below its floor. Being over the band is a compliance"
            " breach, which the action queue asks about."
        )
    return (
        f"Recomputed: crash convexity {shown} is"
        f" below the {band}, so the target is no longer met — roll"
        " strikes up."
    )


def _edge_pct(edge: float) -> str:
    """Return a policy edge as a percentage, with every decimal it has."""
    return format_pct(edge, of=None, places=None)


def _edge_band(low: float, high: float) -> str:
    """Return a band of policy edges, hyphenated as the panel quotes it."""
    return format_pct_band(low, high, of=None, sep="-")


def _rally_trigger_verdict(
    rally_pct: float | None,
    triggers: IpsTriggers,
    *,
    convexity: ConvexityGrading,
) -> TriggerReason:
    """Band a rally-since-entry reading against the handbook's four bands.

    Five regions onto four gradable verdicts: the handbook's ACTION and
    URGENT bands both map to ``ROLL``, because ``RollVerdict`` has four
    rungs and inventing a fifth would imply an urgency the rest of the
    package has no vocabulary for. The distinction is not lost — the band's
    own name and recommended action are carried in the reason, which is
    this package's standing convention for never letting a verdict arrive
    as a bare word.

    **The REVIEW band is a conditional, and this function resolves it
    (#408).** Alone among the four, the handbook's REVIEW band does not
    prescribe an action outright — it says *"roll strikes up IF the
    convexity target is no longer met"*. Rendering that sentence without
    evaluating the "if" left three surfaces (``/design``'s roll plan and
    roll status table, ``/monitor``'s Decisions) each handing the reader an
    open conditional, and the roll planner completing it in the wrong
    direction. So the book's convexity grading comes in here, where
    the conditional is written, and the answer is appended to the reason —
    which every one of those surfaces already renders. Resolving it once at
    the source is what makes them agree by construction rather than by
    three parallel edits.

    The **verdict** is unchanged by the recomputation: REVIEW is a true
    statement about which band the rally landed in, and this table is the
    evidence layer. Turning the resolved condition into an *action* is
    :func:`~deltadewa.analysis.roll_planner.rally_review_cleared`'s job,
    one layer up.

    Args:
        rally_pct: Percent rally since this tranche's own entry spot, or
            ``None`` when it has none recorded.
        triggers: IPS trigger policy, supplying the four band edges.
        convexity: The referee's grading of the book's crash convexity —
            the reading the REVIEW band's condition is stated against.

    Returns:
        The band's verdict and a reason naming the reading, the band, the
        band's own recommended action, and — in the REVIEW band — whether
        that band's condition actually holds right now.

    """
    if rally_pct is None:
        # Not "0% rally": unmeasurable. The verdict stays HOLD because
        # RollVerdict has no UNAVAILABLE rung and adding one would land on
        # the digest's severity scale (see _SEVERITY), so the reason is the
        # only place that can say so — and it must, or a leg with no entry
        # data reads as one that is comfortably below the monitor band.
        return TriggerReason(
            RollVerdict.HOLD,
            reason=(
                "rally since entry unavailable — no entry spot recorded"
                " for this leg"
            ),
            unmeasured=True,
        )

    edges = (
        triggers.rally_monitor_pct,
        triggers.rally_review_pct,
        triggers.rally_action_pct,
        triggers.rally_urgent_pct,
    )
    shown = format_pct(
        rally_pct,
        of=None,
        places=matching_places(
            rally_pct,
            lambda value: sum(value >= edge for edge in edges),
        ),
        signed=True,
    )
    reading = f"{shown} rally since entry"
    review, action, urgent = (
        triggers.rally_review_pct,
        triggers.rally_action_pct,
        triggers.rally_urgent_pct,
    )
    if rally_pct >= triggers.rally_urgent_pct:
        return TriggerReason(
            RollVerdict.ROLL,
            reason=(
                f"{reading} — urgent band "
                f"({_edge_pct(triggers.rally_urgent_pct)} and over):"
                " original strikes may provide negligible protection; close"
                " and re-establish"
            ),
        )
    if rally_pct >= triggers.rally_action_pct:
        return TriggerReason(
            RollVerdict.ROLL,
            reason=(
                f"{reading} — action band "
                f"({_edge_band(triggers.rally_action_pct, urgent)}"
                "): strikes "
                "likely too deep OTM; roll the ladder closer to spot"
            ),
        )
    if rally_pct >= triggers.rally_review_pct:
        return TriggerReason(
            RollVerdict.REVIEW,
            reason=(
                f"{reading} — review band "
                f"({_edge_band(triggers.rally_review_pct, action)}"
                "): roll "
                "strikes up if the convexity target is no longer met."
                f" {_convexity_recheck(convexity)}"
            ),
        )
    if rally_pct >= triggers.rally_monitor_pct:
        return TriggerReason(
            RollVerdict.MONITOR,
            reason=(
                f"{reading} — monitor band "
                f"({_edge_band(triggers.rally_monitor_pct, review)}"
                "): recompute "
                "crash convexity at current spot"
            ),
        )
    return TriggerReason(
        RollVerdict.HOLD,
        reason=(
            f"{reading} — below the "
            f"{_edge_pct(triggers.rally_monitor_pct)} monitor band"
        ),
    )


def new_strike_for_entry_otm(
    option_type: OptionType,
    current_spot: float,
    entry_otm_pct: float,
) -> float:
    """Return the strike that restores entry OTM% at *current_spot*.

    Args:
        option_type: PUT or CALL.
        current_spot: Current underlying spot price.
        entry_otm_pct: Percent OTM recorded at position entry (positive).

    Returns:
        Strike price that places the option at *entry_otm_pct* OTM from
        *current_spot*.

    """
    if option_type == OptionType.CALL:
        return current_spot * (1 + entry_otm_pct / 100)
    return current_spot * (1 - entry_otm_pct / 100)


def leg_convexity_contribution_pct(
    portfolio: OptionPortfolio,
    position: OptionPosition,
    *,
    shock: CrashShock,
) -> float | None:
    """Return one leg's share of the book's crash convexity, same units.

    ``(V_crash(leg) - V_today(leg)) / P_today * 100`` against the same
    protected book ``P_today`` that
    :func:`~deltadewa.analysis.crash_repricing.crash_convexity_pct` divides
    by, so contributions across every leg sum **exactly** to the book figure
    — both terms of the ratio are sums over legs and the denominator does not
    depend on which legs are selected. Short legs need no special handling:
    ``position_value`` already carries the quantity sign.

    Do not compare the result against the IPS convexity band. The band is
    stated against the whole book; a leg's contribution is a fraction of it,
    so grading one against the other would fail every row (#306).

    Args:
        portfolio: The book the leg belongs to — supplies the protected-book
            denominator and the market state the leg is repriced in.
        position: The single leg to value.
        shock: The crash basis, built once by the caller with
            :meth:`CrashShock.from_ips` so every leg and the book figure share
            one crash state.

    Returns:
        The leg's contribution in percentage points of the protected book, or
        ``None`` when the book has no underlying (the ratio is undefined) or
        the leg is expired and therefore never priced (#362) — ``None`` rather
        than ``0.0``, which would read as a worthless leg rather than an
        unpriced one.

    """
    book = abs(portfolio.underlying_quantity * portfolio.spot_price)
    if book == 0:
        return None
    if is_expired(position, valuation_date=portfolio.valuation_date):
        return None
    legs = [position]
    v_today = hedge_value(portfolio, positions=legs)
    v_crash = crash_hedge_value(portfolio, shock=shock, positions=legs)
    return (v_crash - v_today) / book * 100.0


def expired_reason(position: OptionPosition, days_to_maturity: int) -> str:
    """Plain-language reason text for an expired leg (#373).

    Says it in words rather than leaving a negative day count as the only
    signal. Matches the wording
    :func:`~deltadewa.analysis.crash_repricing.describe_expired_legs` uses for
    #375's convexity caveat, so one leg reads identically wherever it is
    named.

    Args:
        position: The expired leg.
        days_to_maturity: Its (negative or zero) day count, as
            :func:`~deltadewa.clock.days_between` computed it.

    Returns:
        E.g. ``"expired 17 Jun 2025 (435 days ago) — no roll
        recommendation"``.

    """
    expiry = position.option.maturity_date.date()
    return (
        f"expired {format_date(expiry)} "
        f"({format_days(abs(days_to_maturity))} ago)"
        " — no roll recommendation"
    )


def trigger_reading(
    record: RollStatusRecord,
    name: RollTriggerName,
) -> TriggerReason:
    """Return one of the record's three trigger readings by name."""
    if name == "time":
        return record.time_trigger
    if name == "convexity":
        return record.convexity_trigger
    return record.rally_trigger


def driving_trigger(record: RollStatusRecord) -> RollTriggerName | None:
    """Name the trigger that earned the record's verdict (#461).

    The first trigger, in :data:`TRIGGER_PRECEDENCE`, graded at the verdict:
    the verdict is the worst of the time and rally triggers (the convexity
    trigger grades the book, not the leg), so one of them always matches.
    ``None`` for an ``EXPIRED`` leg, whose triggers were never run.

    This names the cause of a *verdict*. The roll plan asks a different
    question, which trigger produced the *action*, and answers it from its
    own per-trigger resolution, because an action is not a verdict: two
    triggers at the same verdict can resolve to different actions. Both use
    :data:`TRIGGER_PRECEDENCE` to break a tie.
    """
    if record.verdict is RollVerdict.EXPIRED:
        return None
    for name in TRIGGER_PRECEDENCE:
        if name == "convexity":
            continue
        if trigger_reading(record, name).verdict == record.verdict:
            return name
    return None  # pragma: no cover - the verdict is the max of the two


def roll_window_opens(record: RollStatusRecord) -> date:
    """Return the first calendar date the time trigger reads ROLL (#461).

    Maturity less the roll window. Read off the leg's fixed expiry rather
    than counted forward from today, so it is the same date on every
    surface and does not move as the valuation date does.

    The trigger fires when ``days_to_maturity <= window`` and a day count is
    a whole number, so the first day it fires is the one where the count
    equals ``floor(window)``: a 136.5-day window opens 136 days before
    maturity (ROLL at 136, REVIEW at 137), and a whole window opens exactly
    that many days before. The floor is the trigger's own edge, not a
    rounding of it (#470).
    """
    maturity = record.position.option.maturity_date.date()
    return maturity - timedelta(days=math.floor(record.roll_window_days))


def verdict_reason(record: RollStatusRecord) -> str:
    """Return the plain-language reason driving ``record.verdict``.

    Lives here rather than in ``app/`` because the digest needs it too and
    ``reporting/`` must not import from ``app/``; ``app.format`` keeps a thin
    delegating alias.

    ``EXPIRED`` is answered first — its three triggers were never evaluated,
    so matching against them would return a stand-in string. Otherwise the
    trigger named by :func:`driving_trigger` (precedence time, convexity,
    rally) supplies its ``.reason`` — the verdict is defined as the max of
    the three, so one of them always matches; the fallback below is
    defensive only.

    Args:
        record: One position's roll status record.

    Returns:
        A one-sentence, human-readable explanation of the verdict.

    """
    if record.verdict is RollVerdict.EXPIRED:
        return expired_reason(record.position, record.days_to_maturity)

    driver = driving_trigger(record)
    if driver is not None:
        return trigger_reading(record, driver).reason

    return f"Held at {record.verdict.value}."  # pragma: no cover - defensive


def evaluate_roll_status(  # pylint: disable=too-many-locals  # four triggers, their verdicts, and the crash basis they share
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    current_spot: float | None = None,
) -> list[RollStatusRecord]:
    """Evaluate roll status for every position in *portfolio*.

    Args:
        portfolio: Live OptionPortfolio to evaluate.
        ips_config: Hedge program policy (see deltadewa.ips_config).
        current_spot: Spot price to evaluate against. Defaults to
            portfolio.spot_price.

    Returns:
        One RollStatusRecord per position, in portfolio.positions order.
        An already-expired leg gets a record graded ``EXPIRED`` with its
        three triggers un-run and no roll-up cost (#373) — it is reported,
        never dropped, and never graded on the urgency scale.

    """
    if current_spot is None:
        current_spot = portfolio.spot_price

    triggers = ips_config.triggers
    convexity = ips_config.convexity

    analyzer = PortfolioAnalyzer(portfolio)
    # Source the whole crash basis from the IPS so the roll trigger's convexity
    # matches the health gauge / scenario table exactly; passing spot-only
    # (vol_shock=0) understated convexity and biased the roll toward firing.
    # The band below is read straight off `convexity` — pricing and policy
    # travel separately by design.
    #
    # Built once and reused for every leg's contribution below, so the book
    # figure and its per-leg decomposition can only ever be on one crash
    # state — the property that makes the contributions sum back to it (#306).
    shock = CrashShock.from_ips(convexity)
    crash_convexity_pct = analyzer.calculate_crash_convexity_pct(shock)
    # Resolved once for the whole book (#408, #434): the convexity trigger,
    # the rally REVIEW band's own condition, and the roll planner's action
    # all read this one grading rather than three separate comparisons.
    convexity_grading = grade_convexity(
        crash_convexity_pct,
        convexity,
        at_shock_pct=shock.crash_scenario_pct,
    )

    # Measure DTE against the portfolio's (what-if) valuation date, not the
    # wall clock, so moving the valuation date moves every roll verdict.
    as_of = portfolio.valuation_date
    records: list[RollStatusRecord] = []

    for position in portfolio.positions:
        days_to_maturity = days_between(as_of, position.option.maturity_date)
        window_days = time_window_days(
            triggers,
            position.option.maturity_date.date(),
        )
        moneyness = compute_moneyness_drift(position, current_spot)

        # An expired leg short-circuits before any trigger runs (#373). Its
        # day count is a large negative, which trivially satisfies the roll
        # window and used to grade it ROLL — the most urgent possible verdict
        # on a position that is simply gone. Moneyness is still computed: it
        # is a fact about the strike, and the table's entry/now OTM columns
        # stay populated.
        if is_expired(position, valuation_date=as_of):
            expired_trigger = TriggerReason(
                RollVerdict.EXPIRED,
                reason=_EXPIRED_TRIGGER_REASON,
            )
            records.append(
                RollStatusRecord(
                    position=position,
                    moneyness=moneyness,
                    days_to_maturity=days_to_maturity,
                    roll_window_days=window_days,
                    crash_convexity_pct=crash_convexity_pct,
                    leg_convexity_contribution_pct=None,
                    convexity_target_min_pct=convexity.target_min_pct,
                    convexity_target_max_pct=convexity.target_max_pct,
                    convexity=convexity_grading,
                    verdict=RollVerdict.EXPIRED,
                    estimated_roll_up_cost=None,
                    time_trigger=expired_trigger,
                    convexity_trigger=expired_trigger,
                    rally_trigger=expired_trigger,
                ),
            )
            continue

        time_trigger = _time_trigger_verdict(
            days_to_maturity,
            window_days,
            triggers.roll_review_buffer,
        )
        convexity_trigger = _convexity_trigger_verdict(convexity_grading)
        rally_trigger = _rally_trigger_verdict(
            rally_from_entry_pct(position, current_spot),
            triggers,
            convexity=convexity_grading,
        )
        # The convexity trigger is read, shown and acted on (ON_BREACH), but
        # it is the book's outcome, not the leg's: a shortfall is one breach
        # decided once, so it does not grade each leg (#587, 9e.6).
        verdict = max(
            (time_trigger.verdict, rally_trigger.verdict),
            key=lambda v: _SEVERITY[v],
        )

        estimated_roll_up_cost = None
        cost_gap = None
        if (
            verdict in (RollVerdict.REVIEW, RollVerdict.ROLL)
            and moneyness.entry_otm_pct is not None
        ):
            new_strike = new_strike_for_entry_otm(
                position.option.option_type,
                current_spot,
                moneyness.entry_otm_pct,
            )
            try:
                target_vol = roll_target_vol(portfolio, position, new_strike)
            except UnmeasuredVolError as exc:
                cost_gap = roll_cost_gap(exc)
            else:
                estimated_roll_up_cost = estimate_roll_up_cost(
                    position,
                    new_strike,
                    target_vol,
                )

        records.append(
            RollStatusRecord(
                position=position,
                moneyness=moneyness,
                days_to_maturity=days_to_maturity,
                roll_window_days=window_days,
                crash_convexity_pct=crash_convexity_pct,
                leg_convexity_contribution_pct=(
                    leg_convexity_contribution_pct(
                        portfolio,
                        position,
                        shock=shock,
                    )
                ),
                convexity_target_min_pct=convexity.target_min_pct,
                convexity_target_max_pct=convexity.target_max_pct,
                convexity=convexity_grading,
                verdict=verdict,
                estimated_roll_up_cost=estimated_roll_up_cost,
                time_trigger=time_trigger,
                convexity_trigger=convexity_trigger,
                rally_trigger=rally_trigger,
                roll_cost_gap=cost_gap,
            ),
        )

    return records
