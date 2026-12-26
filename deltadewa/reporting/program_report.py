"""Part VII hedge program report — cost, protection, market context, compliance.

Assembles pre-computed crash, carry, and market-environment results into a
single exportable ``ProgramReport`` and renders it as plain Markdown or a
self-contained HTML document.  No repricing or recalculation is performed
here; every figure is drawn from the arguments supplied by the caller.
"""

from __future__ import annotations

import datetime
import math
from dataclasses import dataclass, replace
from enum import StrEnum
from html import escape
from typing import TYPE_CHECKING, Any, Final

from deltadewa.analysis.book_changes import build_book_change_log
from deltadewa.analysis.breach_escalation import BreachState
from deltadewa.analysis.carry import (
    CARRY_BASIS,
    NO_NOTIONAL,
    carry_split,
    carry_trim,
    carry_vs_budget,
    display_carry,
)
from deltadewa.analysis.compliance import (
    ComplianceStanding,
    HedgeDirection,
    IpsComplianceRow,
    IpsComplianceSection,
)
from deltadewa.analysis.convexity_band import (
    CONVEXITY_BASIS,
    COULD_NOT_BE_MEASURED,
    NOT_MEASURED,
    UNMEASURED_NOT_BREACHING,
    ConvexityGrade,
    classify_band,
    display_graded,
    format_depth,
    grade_convexity,
    same_crash_depth,
)
from deltadewa.analysis.crash_repricing import describe_expired_legs
from deltadewa.analysis.decision_matrix import (
    DecisionResult,
    DecisionVerdict,
    decision_matrix,
    entry_timing_tree,
)
from deltadewa.analysis.drawdown import CRASH_LOSS_BASIS
from deltadewa.analysis.history_health import HistoryCondition
from deltadewa.analysis.market_environment import describe_skew_percentile
from deltadewa.analysis.priced_book import lots_not_priced
from deltadewa.analysis.pricing_resolution import stale_verdict_mark
from deltadewa.analysis.realized_carry import (
    Break,
    CostStatus,
    HedgedReturn,
    ProgramCost,
    RealizedCarry,
    cost_since_inception,
    hedged_return,
    latest_period,
)
from deltadewa.analysis.roll_planner import leg_name
from deltadewa.analysis.timing_answer import timing_answer
from deltadewa.analysis.vocabulary import NO_WORD, say
from deltadewa.formatters.values import (
    PER_YEAR,
    edge_places,
    format_band_edge,
    format_carry_cost,
    format_count,
    format_date,
    format_day,
    format_days,
    format_money,
    format_multiple,
    format_number,
    format_pct,
    format_pct_band,
    format_sessions,
)
from deltadewa.marketdata.chain import is_trading_day
from deltadewa.marketdata.releases import (
    chain_sessions_behind,
    previous_trading_day,
)
from deltadewa.portfolio.decisions import BreachDirection
from deltadewa.reporting.program_cost import (
    CLEAN_SPAN,
    CostLines,
    cost_lines,
    grouped_reasons,
    mark_ages,
    repricing_lead,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import date

    from deltadewa.analysis.convexity_band import ConvexityGrading
    from deltadewa.analysis.crash_payoff import CrashConvexityResult
    from deltadewa.analysis.drawdown import CrashLossGrading
    from deltadewa.analysis.history_health import HistoryHealth
    from deltadewa.analysis.market_environment import MarketEnvironment
    from deltadewa.analysis.monetization import MonetizationPlan
    from deltadewa.analysis.pricing_resolution import FeedAlarm, OldQuotes
    from deltadewa.analysis.provenance import ProvenanceLedger
    from deltadewa.ips_config import IpsConfig, IpsVega
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.portfolio.history import PositionHistory

#: ``date.weekday()`` of a Saturday; this and Sunday's are the weekend.
_SATURDAY: Final = 5

# One unbroken literal, deliberately: the "Handbook links" workflow greps
# the tree for handbook URLs, and a `\` line continuation inside the URL
# made it extract `.../part-6/\` and report a 404 for a link that renders
# fine.
_RATIO_DISAMBIGUATION_URL: Final[str] = (
    "https://qwertytam.github.io/deltadewa-handbook/0.1/part-6/ratio-disambiguation/"
)

#: The protection table's convexity row (#432). The figure behind it is
#: ``crash_repricing.crash_convexity_pct``: ``(V_crash - V_today) / book``,
#: the **hedge's** gain alone. It leaves out the underlying's loss, so it is
#: not a "net" figure: everywhere else in the program (``monitor_scenario``,
#: ``crash_charts_plotly``) "net" means ``hedge_gain + underlying_loss``. The
#: Ratio Disambiguation page exists to keep those two apart. Both renderers
#: read this one constant, and a test pins it against the figure's definition.
#: What the vega sufficiency band is a percentage of.
VEGA_BASIS: Final[str] = "total portfolio value per +10 vol pts"
CONVEXITY_ROW_LABEL: Final[str] = "Crash convexity (hedge gain % of book)"

#: Section 7's title and what it covers (9c.4, #483). The verdict is the
#: handbook's Part X.2 table (adequacy x cost x gains) and nothing more, so it
#: says so beside itself: a ``MAINTAIN`` here is about market timing, and the
#: program as a whole is the action queue's.
MARKET_TIMING_TITLE: Final[str] = "Market timing (convexity × cost × gains)"  # ruff: ignore[ambiguous-unicode-character-string]  # the design note's title
MARKET_TIMING_SCOPE: Final[str] = (
    "This is the market-timing answer only. What the program as a whole "
    "needs is the action queue's, above."
)

# Realized-gains tracking is #70 ("Track hedge historical P&L").
_MONETIZATION_PLACEHOLDER: str = (
    "not tracked — realized-gains history isn't built"
)
_PENDING_NOTE: str = (
    "PENDING: start/end book values are not yet tracked; "
    "before/after-hedge returns cannot be computed."
)
# Shown instead of _PENDING_NOTE when ReturnFramingSection's weekly-carry
# fields are populated (Issue #171): the figures above answer "how much
# carry has this cost", a real and already-computed question, but not
# "what did the hedge program return" (start/end book value) — still
# genuinely untracked, so this stays an honest caveat, not a claim the
# rows above it are a return.
_WEEKLY_CARRY_NOTE: str = (
    "Before/after-hedge total return (start/end book value) is not "
    "tracked; the figures above are carry consumption only, not a return."
)

# ── Section dataclasses ───────────────────────────────────────────────────


@dataclass(frozen=True)
class ReportHeader:
    """Identification block for the report."""

    program_name: str
    instrument: str
    period_label: str
    as_of: datetime.date


@dataclass(frozen=True)
class CostSection:
    """Annual carry-cost summary and budget compliance.

    Attributes:
        total_theta_annual: Net annual theta in dollars (negative = cost).
        book_notional: Protected book notional in dollars.
        carry_pct_of_notional: What the book spends a year, as a percentage
            of notional: zero when net theta is a gain (it spends nothing).
        budget_annual_pct: IPS carry budget in percent of notional.
        within_budget: True when carry_pct_of_notional <=
            budget_annual_pct. ``None`` (unmeasured) while any held lot is
            unpriced, and when there is no notional to set the budget
            against.
        earned_pct_of_notional: What the book earns a year as a percentage
            of notional when its net theta is a gain; otherwise zero.
        long_theta_annual: Annual theta of the long legs (a cost).
        short_theta_annual: Annual theta of the short legs (what they
            earn). The two sum to ``total_theta_annual``.
        unpriced_lots: How many held lots nothing prices. While it is not
            zero the dollar figures leave them out, and
            :func:`build_ips_compliance` reads every row as unmeasured.
        lots: Each priced option lot and its contract count, which a trim of
            every lot names (#662).

    """

    total_theta_annual: float
    book_notional: float
    carry_pct_of_notional: float
    budget_annual_pct: float
    within_budget: bool | None
    unpriced_lots: int
    earned_pct_of_notional: float
    long_theta_annual: float
    short_theta_annual: float
    lots: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True)
class ProtectionSection:
    """Crash payoff and IPS convexity-band compliance.

    Every convexity figure is ``None`` when no ``IpsConvexity`` target was
    supplied to the crash analysis. They are all read off one stored
    :class:`~deltadewa.analysis.convexity_band.ConvexityGrading` (#434), so
    the reading, the band, the depth and the verdict cannot disagree: the
    grade is the referee's, and ``meets_target`` is derived from it.

    Attributes:
        payoff_vs_premium: Gross payoff / premium at the IPS crash point.
            Renamed from ``payoff_ratio`` (4.2, #303) to match the
            handbook's `Ratio Disambiguation
            <https://qwertytam.github.io/deltadewa-handbook/0.1/part-6/ratio-disambiguation/>`_
            name for this figure — "Payoff-vs-Premium Multiple" — which is
            distinct from the handbook's "Crash Payoff Ratio" (this repo's
            ``offset_ratio``).
        convexity: The referee's grading of the crash convexity at the IPS
            shock, from the matching ``CrashScenarioRow``; ``None`` when no
            IPS convexity policy was loaded. Its value is ``None`` when the
            reading could not be taken ("unmeasured, not breaching",
            #433).
        ips_crash_pct: Derived: the signed crash shock used (e.g. -25.0).
        convexity_pct: Derived: crash convexity as % of the protected book
            at the IPS shock (hedge-only; see #432 for the label).
        target_min_pct: Derived: IPS lower bound for convexity_pct.
        target_max_pct: Derived: IPS upper bound for convexity_pct.
        meets_target: Derived from the grade: True/False in band, ``None``
            when unmeasured or when no policy was loaded.
        premium_paid: Total put premium used as the payoff denominator.
        premium_basis: ``"paid"`` or ``"mark (approx)"``.
        excluded_expired_legs: One human-readable label per option lot
            left out of the figures above because it was already
            expired (#375, #635) — see
            ``analysis.crash_payoff.CrashConvexityResult.excluded_expired``
            and ``analysis.crash_repricing.describe_expired_legs``. Empty
            ``()`` when nothing was excluded — the common case, and every
            existing caller's default.

    """

    payoff_vs_premium: float | None
    convexity: ConvexityGrading | None
    premium_paid: float
    premium_basis: str
    excluded_expired_legs: tuple[str, ...] = ()

    @property
    def ips_crash_pct(self) -> float | None:
        """The IPS crash depth the convexity was graded at."""
        return None if self.convexity is None else self.convexity.shock_pct

    @property
    def convexity_pct(self) -> float | None:
        """The raw convexity reading, or ``None`` when unmeasured."""
        return None if self.convexity is None else self.convexity.value_pct

    @property
    def target_min_pct(self) -> float | None:
        """The IPS band floor, or ``None`` when no policy was loaded."""
        return None if self.convexity is None else self.convexity.min_pct

    @property
    def target_max_pct(self) -> float | None:
        """The IPS band ceiling, or ``None`` when no policy was loaded."""
        return None if self.convexity is None else self.convexity.max_pct

    @property
    def meets_target(self) -> bool | None:
        """Derived from the grade; ``None`` when unmeasured or ungraded."""
        return None if self.convexity is None else self.convexity.meets


@dataclass(frozen=True)
class MarketContextSection:
    """Regime, skew, and hedge-cost classification snapshot.

    Attributes:
        vix: Current VIX level in vol points, or ``None``.
        regime_label: Where VIX stands against the IPS band, as the word
            ``say(VixBand)`` prints; ``None`` when data quality is
            UNAVAILABLE.
        skew_percentile: SKEW percentile rank as a 0-1 fraction, or
            ``None``.
        skew_lookback_days: The session window ``skew_percentile`` was
            ranked over (#317) — rendered beside it every time, the
            handbook's condition for quoting a percentile on any window.
            ``None`` when the environment was unavailable.
        hedge_cost_verdict: ``"CHEAP"``, ``"FAIR"``, or ``"EXPENSIVE"``;
            ``None`` when unavailable.
        market_readings_quality: ``ProvenanceLedger.market_data_quality``:
            the grade of the VIX, term-structure and SKEW readings this
            section shows. They do not price the book, so this never raises
            the feed alarm.
        alarm: PRICING FEED DOWN, or ``None``: the one freshness alarm (A3).
        old_quotes: The lots on an old quote or fill while the other prices
            are newer, or ``None``: a warning, never the alarm.
            The digest's headline prefix and caveat, and the mark beside the
            §6 and §7 verdicts, all read it.
        freshness: The freshness header's sentence, verbatim: what the
            book is priced on and how old it is.
        priced_session: The close the book is priced on, or ``None``. Each
            figure section states it beside its heading, so a figure here
            and one on ``/monitor`` can be told apart by day.
        input_lines: What else a reader must not miss about the prices: the
            close priced on, every active override with its age and the
            feed's figure beside it, each lot nothing prices or priced from a
            fill or a last good quote, a fault, and stale market readings.
        override_lines: Each active override's sentence alone: the digest
            says them beside its readings, which they colour, and leaves
            the rest of ``input_lines`` to the full report.

    """

    vix: float | None
    regime_label: str | None
    skew_percentile: float | None
    hedge_cost_verdict: str | None
    market_readings_quality: str
    alarm: FeedAlarm | None
    freshness: str
    skew_lookback_days: int | None = None
    priced_session: datetime.date | None = None
    input_lines: tuple[str, ...] = ()
    override_lines: tuple[str, ...] = ()
    old_quotes: OldQuotes | None = None


class RealizedStatus(StrEnum):
    """How far the position history (#313) has got."""

    NOT_STARTED = "NOT_STARTED"
    ONE_MARK = "ONE_MARK"
    MEASURED = "MEASURED"
    UNREADABLE = "UNREADABLE"


@dataclass(frozen=True)
class RealizedCarrySection:  # pylint: disable=too-many-instance-attributes  # one field per rendered row
    """Realized carry and hedged return, from the position history (#313).

    Attributes:
        status: Whether there is anything to measure yet.
        history_start: The first mark's date. Nothing before it is known.
        opening_value: The hedge book's value at that first mark, the
            value the book held before the history enters at.
        basis: The marks' pricing basis, stated with every figure.
        cost: The cost since inception, from the one function that works
            it out. ``None`` before the history starts or when it cannot
            be read.
        lines: ``cost`` as every surface words it.
        inception_return: Before/after-hedge return over the same span.
        latest: Realized carry between the two most recent marks, when
            that is a shorter span than the one since inception.
        mark_note: Why this week has no new mark, when it has none.
        error: Why the history could not be read, when it could not.
        feed_down_after_sessions: The policy limit, so §4 can say when the
            end mark was priced on prices past it. ``None`` without an IPS.
        lot_findings: The lots the history cannot explain, from the history
            check (9d.3). ``None`` when the check did not run, so §4 never
            says a lot is explained that nothing checked.
        history_whole: ``HistoryHealth.whole``, the one meaning of whole
            (#608). The clean line is said only then.
        history_damaged: A history file is unreadable, lost records or
            holds one twice.
        loss_unchecked: Why lost records could not be looked for (#602).

    """

    status: RealizedStatus
    history_start: datetime.date | None = None
    opening_value: float | None = None
    basis: str | None = None
    cost: ProgramCost | None = None
    lines: CostLines | None = None
    inception_return: HedgedReturn | None = None
    latest: RealizedCarry | None = None
    mark_note: str | None = None
    error: str | None = None
    feed_down_after_sessions: int | None = None
    #: The history's opening mark could not price a lot.
    opening_leaves_out: bool = False
    lot_findings: tuple[str, ...] | None = None
    history_whole: bool = False
    history_damaged: bool = False
    loss_unchecked: str | None = None

    @property
    def inception(self) -> RealizedCarry | None:
        """The span since inception, or ``None`` before it has two ends."""
        return None if self.cost is None else self.cost.carry


def build_realized_carry_section(
    history: PositionHistory,
    *,
    feed_down_after_sessions: int | None,
    mark_note: str | None = None,
    budget_pct: float | None = None,
    health: HistoryHealth | None = None,
) -> RealizedCarrySection:
    """Assemble §4's realized-carry figures from the position history.

    Pure: every number comes from
    :mod:`deltadewa.analysis.realized_carry`; this only chooses which
    spans to show. Since inception, plus the latest period when the two
    differ.

    Args:
        history: Everything recorded.
        feed_down_after_sessions: ``pricing_feed``'s limit, or ``None``
            without an IPS.
        mark_note: The weekly mark step's message when it took no mark.
        budget_pct: ``budget.annual_carry_pct``, or ``None`` without an IPS.
        health: The history check's findings. Its unexplained lots are said,
            and the span is called clean only when it ran and found nothing.

    Returns:
        The section, with ``status`` saying whether anything is measured.

    """
    if not history.marks:
        return RealizedCarrySection(
            status=RealizedStatus.NOT_STARTED,
            mark_note=mark_note,
        )
    first = history.marks[0]
    cost = cost_since_inception(history)
    latest = latest_period(history)
    inception = cost.carry
    spans = inception is not None and (
        latest is None
        or (latest.start, latest.end) != (inception.start, inception.end)
    )
    return RealizedCarrySection(
        status=(
            RealizedStatus.ONE_MARK
            if cost.status is CostStatus.ONE_MARK
            else RealizedStatus.MEASURED
        ),
        history_start=first.mark_date,
        opening_value=first.hedge_value,
        opening_leaves_out=bool(first.unpriced_legs),
        basis=first.basis.value,
        cost=cost,
        lines=cost_lines(
            cost,
            budget_pct=budget_pct,
            limit_sessions=feed_down_after_sessions,
            changes_after_mark=(
                build_book_change_log(history, limit=0).since_last_mark or 0
            ),
            history=history,
        ),
        inception_return=(
            hedged_return(
                inception,
                start=cost.start_mark,
                end=cost.end_mark,
            )
            if inception is not None
            and cost.start_mark is not None
            and cost.end_mark is not None
            else None
        ),
        latest=latest if spans else None,
        mark_note=mark_note,
        feed_down_after_sessions=feed_down_after_sessions,
        lot_findings=(
            None
            if health is None
            else tuple(
                f.detail
                for f in health.findings
                if f.condition is HistoryCondition.UNEXPLAINED
            )
        ),
        history_whole=health is not None and health.whole,
        history_damaged=health is not None and health.damaged,
        loss_unchecked=(
            None
            if health is None
            else next(
                (
                    f.detail
                    for f in health.findings
                    if f.condition is HistoryCondition.LOSS_UNCHECKED
                ),
                None,
            )
        ),
    )


@dataclass(frozen=True)
class ReturnFramingSection:
    """Return-attribution framing.

    The carry drag is computed and available; before/after-hedge *return*
    (start/end book value) is not tracked and is therefore PENDING, unless
    the weekly-carry fields below are populated.

    The weekly-carry fields are ``None`` for a standalone report (Jupyter,
    an ad hoc CLI run) — there is no prior-week baseline to integrate
    over. :func:`~deltadewa.reporting.weekly_report.build_weekly_digest`
    populates them from the same
    :class:`~deltadewa.reporting.weekly_snapshot.WeeklySnapshot` figures
    its own digest lede states in prose (Issue #171: the report must not
    silently disagree with the digest it's embedded in). When populated,
    the renderers show carry consumption in place of the ``PENDING``
    before/after-hedge return rows — a real answer to a related but
    different question, not the return itself.

    Attributes:
        carry_drag_annual_pct: Annual carry cost as % of notional (equal to
            ``CostSection.carry_pct_of_notional``); ``None`` when the book
            holds no underlying to set it against, and zero for a book
            that earns theta.
        weekly_carry_cost: This period's carry (theta) cost in dollars,
            integrated over ``elapsed_days``. ``None`` outside the weekly
            digest.
        elapsed_days: Days ``weekly_carry_cost`` was integrated over.
            ``None`` outside the weekly digest.
        cumulative_carry_cost: Running carry cost consumed since
            ``cumulative_since``. ``None`` outside the weekly digest.
        cumulative_since: The origin of ``cumulative_carry_cost``: the
            first snapshot's date, or that of the first week after one with
            a lot unpriced. ``None`` outside the weekly digest.
        premium_paid_point_in_time: The current book's cost basis (a
            snapshot, not summed across weeks — equal to
            ``ProtectionSection.premium_paid``). ``None`` outside the
            weekly digest.
        cumulative_restarted: ``True`` when the running total starts
            again this week, the week before having had a lot unpriced.
        unpriced_lots: How many held lots nothing prices now. While it is
            not zero, no figure here for the whole book is shown.
        realized: Realized carry and before/after-hedge return from the
            position history (#313). ``None`` when the report was built
            without the history (a standalone report); the renderers then
            keep the theta-only framing above. When present it replaces
            ``PENDING``, and the theta rows are relabelled as theta so the
            two carry measures cannot be read as one.

    """

    carry_drag_annual_pct: float | None
    weekly_carry_cost: float | None = None
    elapsed_days: int | None = None
    cumulative_carry_cost: float | None = None
    cumulative_since: datetime.date | None = None
    premium_paid_point_in_time: float | None = None
    cumulative_restarted: bool = False
    unpriced_lots: int = 0
    realized: RealizedCarrySection | None = None


@dataclass(frozen=True)
class MonetizationSection:
    """Monetization realized summary and advisory sell programme.

    Reported as a separate line item; never netted against carry cost.

    Attributes:
        realized_label: Human-readable realized-gains status.
        schedule_steps: Number of ``IpsMonetizationStep`` entries
            defined in the IPS.
        current_gain_pct: Current hedge gain as a percentage of cost
            basis, or ``None`` when basis is unavailable or no plan
            was supplied.
        recommended_cumulative_sell_pct: RECOMMENDED cumulative sell
            percentage at the current gain (advisory only — not
            realized); ``None`` when no plan was supplied.
        value_to_harvest: RECOMMENDED dollar amount to harvest now
            (advisory only — not realized); ``None`` when no plan
            was supplied.
        unavailable_reason: Why there is no advisory although a plan was
            supplied (a held long put is not priced), or ``None``.

    """

    realized_label: str
    schedule_steps: int
    current_gain_pct: float | None = None
    recommended_cumulative_sell_pct: float | None = None
    value_to_harvest: float | None = None
    unavailable_reason: str | None = None


@dataclass(frozen=True)
class VegaSection:
    """Vega sufficiency and its IPS band (#409).

    The third standing constraint on the book's *shape*, alongside
    :class:`CostSection`'s carry budget and :class:`ProtectionSection`'s
    convexity band — and, until #409, the only one of the three that
    :func:`build_ips_compliance` never asked about. The reading was
    computed and rendered in three places (``/design``'s sizing panel,
    ``/monitor``'s efficiency sentence, ``analysis/health.py``) and graded
    for policy in none of them, so a book could sit below the floor while
    the compliance strip said PASS.

    Attributes:
        sufficiency_pct: Book % value change per +10 vol points, from
            ``PortfolioAnalyzer.calculate_vega_sufficiency_pct``. ``None``
            when the reading could not be taken.
        floor_pct: IPS ``vega.sufficiency_min_pct`` — below it the hedge
            barely responds to a volatility spike.
        ceiling_pct: IPS ``vega.sufficiency_max_pct`` — above it the book
            is vega-dominated rather than convexity-driven.
        meets_target: True when *sufficiency_pct* is inside the band,
            inclusive of both edges. ``None`` alongside a ``None``
            reading — never ``False``, which would grade an unmeasured
            book as a breaching one.

    """

    sufficiency_pct: float | None
    floor_pct: float
    ceiling_pct: float
    meets_target: bool | None

    @property
    def grade(self) -> ConvexityGrade:
        """Where the reading sits against the band; ``UNMEASURED`` if none.

        Derived from the raw reading by the same classifier crash convexity
        uses (:func:`~deltadewa.analysis.convexity_band.classify_band`), and
        the one :func:`build_vega_section` sets ``meets_target`` from, so a
        grade and the flag beside it cannot disagree (#469).
        """
        if self.sufficiency_pct is None:
            return ConvexityGrade.UNMEASURED
        return classify_band(
            self.sufficiency_pct,
            self.floor_pct,
            self.ceiling_pct,
        )

    def display(self, *, of: str | None) -> str:
        """Return the reading as a reader should see it, matching its grade.

        The convexity display rule, by the same implementation
        (:func:`~deltadewa.analysis.convexity_band.display_graded`): grade on
        the unrounded value, one decimal unless that lands the printed figure
        on the other side of a band edge from its grade, then two, then a
        strict-signed edge. A 1.46 reading against a 1.5 floor reads
        "1.46%" beside FAIL, never "1.5%" (#469).
        """
        return display_graded(
            self.sufficiency_pct,
            self.floor_pct,
            self.ceiling_pct,
            self.grade,
            of=of,
        )

    def band_display(self, *, of: str | None, sep: str = "\u2013") -> str:
        """Return the band as text, without rounding an edge away.

        Args:
            of: What the band is a percentage of (:data:`VEGA_BASIS`), or
                ``None``.
            sep: Between the edges. An en dash by default, as the compliance
                table prints it; ``/design``'s vega panel keeps its hyphen.

        """
        return format_pct_band(
            self.floor_pct,
            self.ceiling_pct,
            of=of,
            min_places=1,
            sep=sep,
        )


@dataclass(frozen=True)
class DecisionSection:
    """Part X.2 decision-matrix + entry-timing verdict for this report.

    This is the market-timing answer only (convexity x cost x gains). What
    the program as a whole needs doing, with every IPS row read, is the
    action queue's (9c.4, #483), not this verdict's.

    Attributes:
        verdict: ``DecisionResult.verdict.value`` (BUY/MAINTAIN/AVOID/
            MONETIZE/INSUFFICIENT_DATA).
        rationale: ``DecisionResult.rationale``.
        entry_recommendation: ``EntryTimingResult.recommendation``.
        should_enter: ``EntryTimingResult.should_enter``.
        data_quality_note: Set, verbatim, whenever either
            ``decision_matrix`` or ``entry_timing_tree`` withheld a real
            verdict for data-quality reasons; ``None`` when both returned
            one.

    """

    verdict: str
    rationale: str
    entry_recommendation: str
    should_enter: bool
    data_quality_note: str | None


@dataclass(frozen=True)
class ProgramReport:
    """Assembled Part VII hedge program report.

    All sections are frozen value objects.  Build with
    :func:`build_program_report`; render with :func:`render_markdown` or
    :func:`render_html`.
    """

    header: ReportHeader
    cost: CostSection
    protection: ProtectionSection
    vega: VegaSection
    market_context: MarketContextSection
    return_framing: ReturnFramingSection
    monetization: MonetizationSection
    ips_compliance: IpsComplianceSection
    decision: DecisionSection | None = None
    #: ``(metric, accepted on)`` for each breach accepted today, from the
    #: action queue. Said beside that row's FAIL, never instead of it.
    accepted_breaches: tuple[tuple[str, date], ...] = ()


# ── Builder ───────────────────────────────────────────────────────────────


def build_program_report(  # pylint: disable=too-many-arguments
    *,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    crash_result: CrashConvexityResult,
    carry_metrics: dict[str, Any],
    vega_sufficiency_pct: float | None,
    crash_loss: CrashLossGrading,
    market_env: MarketEnvironment,
    provenance_ledger: ProvenanceLedger,
    period_label: str,
    as_of: datetime.date,
    monetization_plan: MonetizationPlan | None = None,
) -> ProgramReport:
    """Assemble a ProgramReport from already-computed inputs.

    Does not reprice options, recalculate crash payoffs, or re-assess
    the market environment — every figure is consumed as supplied.
    Book notional is derived internally as
    ``abs(portfolio.underlying_quantity) * portfolio.spot_price``.

    Args:
        portfolio: The live hedge portfolio.  Used only to derive
            book notional; no repricing is performed.
        ips_config: Validated IPS policy.
        crash_result: Pre-computed from ``compute_crash_convexity``.
        carry_metrics: Dict from
            ``PortfolioAnalyzer.calculate_carry_metrics``.
        vega_sufficiency_pct: Pre-computed from
            ``PortfolioAnalyzer.calculate_vega_sufficiency_pct`` (#409) —
            passed in rather than read off *portfolio* here, the same way
            *carry_metrics* is, so this builder keeps its standing "does
            not reprice; every figure is consumed as supplied" contract.
            ``None`` when the reading could not be taken; the compliance
            row then reports it as unmeasured rather than as a breach.
        crash_loss: Pre-graded by
            ``analysis.drawdown.grade_crash_loss`` (#547).
        market_env: Pre-assessed from ``assess_market_environment``.
        provenance_ledger: Pre-built from
            ``analysis.provenance.build_provenance_ledger`` over the same
            *market_env*, the saved book and what priced *portfolio*. §3's
            freshness line, the feed alarm and the §6 and §7 stale marks
            are read from it, so they cannot differ from the pages' header.
        period_label: Human-readable period (e.g. ``"Q2 2026"``).
        as_of: Report date.
        monetization_plan: Optional pre-computed
            :class:`~deltadewa.analysis.monetization.MonetizationPlan`.
            When supplied, the ``MonetizationSection`` is enriched with
            the current gain and advisory recommended sell amounts.

    Returns:
        Fully assembled ``ProgramReport``.

    """
    book_notional = abs(portfolio.underlying_quantity) * portfolio.spot_price

    header = ReportHeader(
        program_name=ips_config.program.name,
        instrument=ips_config.program.instrument,
        period_label=period_label,
        as_of=as_of,
    )

    cost = build_cost_section(
        carry_metrics=carry_metrics,
        book_notional=book_notional,
        budget_annual_pct=ips_config.budget.annual_carry_pct,
        unpriced_lots=len(portfolio.unpriced_legs),
        lots=option_lots(portfolio),
    )
    protection = build_protection_section(crash_result)
    vega = build_vega_section(
        sufficiency_pct=vega_sufficiency_pct,
        ips_vega=ips_config.vega,
    )
    market_context = _build_market_context(
        market_env,
        provenance_ledger,
        ips_config.program.timezone,
    )
    ips_compliance = build_ips_compliance(cost, protection, vega, crash_loss)
    decision = _build_decision(
        ips_config=ips_config,
        market_env=market_env,
        protection=protection,
        monetization_plan=monetization_plan,
    )

    return ProgramReport(
        header=header,
        cost=cost,
        protection=protection,
        vega=vega,
        market_context=market_context,
        return_framing=ReturnFramingSection(
            carry_drag_annual_pct=(
                None
                if cost.within_budget is None and not cost.unpriced_lots
                else cost.carry_pct_of_notional
            ),
            unpriced_lots=cost.unpriced_lots,
        ),
        monetization=_monetization_section(
            monetization_plan,
            schedule_steps=len(ips_config.monetization.schedule),
        ),
        ips_compliance=ips_compliance,
        decision=decision,
    )


def decision_result(
    *,
    ips_config: IpsConfig,
    market_env: MarketEnvironment,
    protection: ProtectionSection,
    monetization_plan: MonetizationPlan | None,
) -> DecisionResult | None:
    """Return the market-timing verdict, or ``None`` with no convexity policy.

    The one place ``decision_matrix`` is called for a book: this report's §7
    and the action queue both read it (9c.4), so the verdict a reader sees
    in §7 is the one the queue combined with the compliance rows.

    Reuses ``protection.convexity_pct`` -- the row ``build_protection_section``
    already matched to the IPS crash shock -- as ``decision_matrix``'s
    ``convexity_now_pct``, rather than re-deriving it with a second,
    differently-rounded search (#307).

    Returns:
        The verdict, or ``None`` when no IPS convexity policy is loaded:
        there is nothing to grade adequacy against, and no number is
        fabricated to feed the classifier. (A policy with an *unmeasured*
        reading goes to ``decision_matrix``, which says so itself, #433.)

    """
    if protection.convexity is None:
        return None
    return decision_matrix(
        market_env,
        convexity_now_pct=protection.convexity_pct,
        ips_convexity=ips_config.convexity,
        monetization_plan=monetization_plan,
    )


def _build_decision(
    *,
    ips_config: IpsConfig,
    market_env: MarketEnvironment,
    protection: ProtectionSection,
    monetization_plan: MonetizationPlan | None,
) -> DecisionSection:
    """Compute the decision-matrix + entry-timing verdict for this report.

    The verdict is :func:`decision_result`'s. When there is none (no IPS
    convexity policy), the section says so and carries no verdict.
    """
    me = ips_config.market_environment
    entry = entry_timing_tree(
        market_env,
        vix_very_high=me.vix_very_high,
        vix_caution=me.vix_caution,
        vix_low=me.vix_low,
        skew_high=me.skew_high_pctile / 100.0,
        skew_low=me.skew_low_pctile / 100.0,
    )

    decision = decision_result(
        ips_config=ips_config,
        market_env=market_env,
        protection=protection,
        monetization_plan=monetization_plan,
    )
    if decision is None:
        return DecisionSection(
            verdict=DecisionVerdict.INSUFFICIENT_DATA.value,
            rationale=(
                "No convexity band is loaded from ips.yaml, so hedge "
                "adequacy cannot be assessed."
            ),
            entry_recommendation=entry.recommendation,
            should_enter=entry.should_enter,
            # The market readings are not at fault here, so only what the
            # entry-timing tree itself withheld is reported (#493).
            data_quality_note=entry.data_quality_note,
        )

    return DecisionSection(
        verdict=decision.verdict.value,
        rationale=decision.rationale,
        entry_recommendation=entry.recommendation,
        should_enter=entry.should_enter,
        data_quality_note=decision.data_quality_note or entry.data_quality_note,
    )


def _timing_text(decision: DecisionSection) -> str:
    """Give §7's one answer: whether to buy, and then how (N14)."""
    return timing_answer(
        DecisionVerdict(decision.verdict),
        decision.entry_recommendation,
        should_enter=decision.should_enter,
    )


def build_cost_section(
    *,
    carry_metrics: dict[str, Any],
    book_notional: float,
    budget_annual_pct: float,
    unpriced_lots: int,
    lots: tuple[tuple[str, int], ...] = (),
) -> CostSection:
    """Build the CostSection from carry metrics and notional.

    Public (no leading underscore): reused by ``/monitor``'s IPS
    compliance strip (#298) so the page and the report build the exact
    same ``CostSection`` — never a second packaging of the same fields.
    """
    theta_annual: float = carry_metrics.get("total_theta_annual", 0.0)
    status = carry_vs_budget(
        theta_annual=theta_annual,
        book_notional=book_notional,
        budget_annual_pct=budget_annual_pct,
    )
    return CostSection(
        total_theta_annual=theta_annual,
        book_notional=book_notional,
        carry_pct_of_notional=status.carry_pct_of_notional,
        budget_annual_pct=budget_annual_pct,
        within_budget=None if unpriced_lots else status.within_budget,
        unpriced_lots=unpriced_lots,
        earned_pct_of_notional=status.earned_pct_of_notional,
        long_theta_annual=carry_metrics.get("long_theta_annual", 0.0),
        short_theta_annual=carry_metrics.get("short_theta_annual", 0.0),
        lots=lots,
    )


def option_lots(portfolio: OptionPortfolio) -> tuple[tuple[str, int], ...]:
    """Name each priced option lot and its contract count, long and short.

    What a trim of every option lot reaches (#662), in book order.
    """
    return tuple(
        (
            leg_name(
                p.quantity,
                p.option.option_type,
                p.option.strike_price,
                p.option.maturity_date,
            ),
            abs(p.quantity),
        )
        for p in portfolio.positions
    )


def _monetization_section(
    plan: MonetizationPlan | None,
    *,
    schedule_steps: int,
) -> MonetizationSection:
    """Build section 5: the advisory, or why there is none."""
    section = MonetizationSection(
        realized_label=_MONETIZATION_PLACEHOLDER,
        schedule_steps=schedule_steps,
    )
    if plan is None:
        return section
    if plan.gain_basis in ("unpriced", "no_long_put"):
        return replace(section, unavailable_reason=plan.unevaluated_reason)
    return replace(
        section,
        current_gain_pct=plan.current_gain_pct,
        recommended_cumulative_sell_pct=plan.recommended_cumulative_sell_pct,
        value_to_harvest=plan.value_to_harvest,
    )


def build_protection_section(
    crash_result: CrashConvexityResult,
) -> ProtectionSection:
    """Build the ProtectionSection from a CrashConvexityResult.

    Public (no leading underscore): reused by ``/monitor``'s IPS
    compliance strip (#298) — see ``build_cost_section``. Names
    ``crash_result.excluded_expired`` (#375) — every option lot the
    convexity figure dropped for being already expired, long put or not
    (#635) — on both return branches.
    """
    excluded_expired_legs = describe_expired_legs(crash_result.excluded_expired)
    if crash_result.ips_convexity is None:
        return ProtectionSection(
            payoff_vs_premium=crash_result.payoff_vs_premium,
            convexity=None,
            premium_paid=crash_result.premium_paid,
            premium_basis=crash_result.premium_basis.value,
            excluded_expired_legs=excluded_expired_legs,
        )

    ips_conv = crash_result.ips_convexity
    ips_shock = ips_conv.crash_scenario_pct
    matching = next(
        (
            r
            for r in crash_result.scenario_rows
            if same_crash_depth(r.shock_pct, ips_shock)
        ),
        None,
    )
    # The matching row was graded at the IPS depth by the referee; reuse that
    # grading rather than grading again. No matching row means no reading.
    grading = (
        matching.convexity
        if matching is not None and matching.convexity is not None
        else grade_convexity(None, ips_conv, at_shock_pct=ips_shock)
    )
    return ProtectionSection(
        payoff_vs_premium=crash_result.payoff_vs_premium,
        convexity=grading,
        premium_paid=crash_result.premium_paid,
        premium_basis=crash_result.premium_basis.value,
        excluded_expired_legs=excluded_expired_legs,
    )


def build_vega_section(
    *,
    sufficiency_pct: float | None,
    ips_vega: IpsVega,
) -> VegaSection:
    """Build the VegaSection from an already-computed reading (#409).

    Public (no leading underscore), and takes the reading rather than a
    portfolio: reused by ``/monitor``'s IPS compliance strip and by
    ``/design``'s sizing panel — see ``build_cost_section`` — so the one
    band comparison lives here instead of being re-typed at each surface.
    Taking a float keeps this module's standing contract that it never
    reprices ("every figure is drawn from the arguments supplied by the
    caller"); both callers get the number from the single
    ``PortfolioAnalyzer.calculate_vega_sufficiency_pct``.

    Args:
        sufficiency_pct: Book % value change per +10 vol points, or
            ``None`` when it could not be measured.
        ips_vega: The IPS ``vega:`` policy section.

    Returns:
        The reading, the band it was measured against, and whether it sits
        inside — ``meets_target=None`` for a ``None`` reading, so an
        unmeasured book is never graded as a breaching one.

    """
    return VegaSection(
        sufficiency_pct=sufficiency_pct,
        floor_pct=ips_vega.sufficiency_min_pct,
        ceiling_pct=ips_vega.sufficiency_max_pct,
        meets_target=(
            None
            if sufficiency_pct is None
            else (
                classify_band(
                    sufficiency_pct,
                    ips_vega.sufficiency_min_pct,
                    ips_vega.sufficiency_max_pct,
                )
                is ConvexityGrade.WITHIN
            )
        ),
    )


def _build_market_context(
    market_env: MarketEnvironment,
    provenance_ledger: ProvenanceLedger,
    zone: datetime.tzinfo,
) -> MarketContextSection:
    """Build the MarketContextSection from a MarketEnvironment.

    The readings come from *market_env*; how old the book's prices are, and
    everything said about them, from *provenance_ledger*, the same ledger
    the pages' header reads.
    """
    return MarketContextSection(
        vix=market_env.vix,
        regime_label=(
            say(market_env.regime_label)
            if market_env.regime_label is not None
            else None
        ),
        skew_percentile=market_env.skew_percentile,
        hedge_cost_verdict=(
            say(market_env.hedge_cost_verdict)
            if market_env.hedge_cost_verdict is not None
            else None
        ),
        market_readings_quality=say(provenance_ledger.market_data_quality),
        alarm=provenance_ledger.alarm,
        old_quotes=provenance_ledger.old_quotes,
        freshness=provenance_ledger.freshness_sentence,
        priced_session=provenance_ledger.priced_session,
        skew_lookback_days=market_env.skew_lookback_days,
        input_lines=_input_lines(provenance_ledger, zone),
        override_lines=tuple(
            note.sentence() for note in provenance_ledger.overrides
        ),
    )


def _priced_close_line(
    session: datetime.date,
    priced_at: datetime.datetime,
    zone: datetime.tzinfo,
) -> str:
    """Name the close the book was priced on, and why it is not a later one.

    The digest runs on a Monday (RUNBOOK 9). On an ordinary one that is
    Friday's close. On a Monday holiday Friday's close is not released until
    Tuesday, so the newest there is is Thursday's: a reader expecting
    Friday's is told so. A close the source has already moved past (a late
    or failed refresh) is said to be behind, which is a different thing.

    Args:
        session: The session of the close priced on.
        priced_at: When the process read the feed (aware).
        zone: The program's timezone: the day the run is on, and so whether
            it is a weekend day or a market holiday, is its day.

    Returns:
        One or two sentences.

    """
    plain = f"Priced on the {format_day(session)} close from the pricing feed."
    behind = chain_sessions_behind(session, now=priced_at)
    if behind:
        return (
            f"{plain} That close is {format_sessions(behind, old=True)}, "
            "behind the newest close the source had released: check the "
            "refresh log."
        )
    run_day = priced_at.astimezone(zone).date()
    last_session = previous_trading_day(run_day)
    if is_trading_day(run_day) or session >= last_session:
        return plain
    kind = (
        "a weekend day"
        if run_day.weekday() >= _SATURDAY
        else ("a market holiday")
    )
    return (
        f"{format_day(run_day)} is {kind}, so "
        f"{format_day(last_session)}'s close is not yet released. Priced on "
        f"the {format_day(session)} close from the pricing feed, the newest "
        "released."
    )


def _input_lines(
    ledger: ProvenanceLedger,
    zone: datetime.tzinfo,
) -> tuple[str, ...]:
    """Say what else a reader must know about what priced the book.

    The digest is its own fresh process, so "priced on the <close>" is
    always the latest cached session (:func:`_priced_close_line` says when
    that is not the last trading day's, and why). Overrides are listed
    every time (they last until cleared, so each is a number that can be
    forgotten), with the feed's own figure beside it.
    """
    lines: list[str] = []
    if ledger.priced_at is not None and ledger.priced_session is not None:
        lines.append(
            _priced_close_line(
                ledger.priced_session,
                ledger.priced_at,
                zone,
            ),
        )
    lines.extend(note.sentence() for note in ledger.overrides)
    lines.extend(ledger.unmeasured)
    lines.extend(ledger.faults)
    lines.extend(ledger.notes)
    if ledger.market_readings_note is not None:
        lines.append(ledger.market_readings_note)
    return tuple(lines)


def build_ips_compliance(
    cost: CostSection,
    protection: ProtectionSection,
    vega: VegaSection,
    crash_loss: CrashLossGrading,
) -> IpsComplianceSection:
    """Build the IPS compliance table: carry, convexity, vega and drawdown.

    Public (no leading underscore): this is the program's single
    definition of "compliant" (Batch 3b). ``/monitor``'s compliance strip
    (#298) calls this directly, on the sections it builds via
    ``build_cost_section``/``build_protection_section``/
    ``build_vega_section`` — never a second pass/fail comparison of its
    own. Two graders that agree today would silently diverge the first
    time an IPS band moves; routing every surface through this one
    function is what keeps that from happening.

    **What belongs here (#409).** A row is a standing constraint on the
    book's *shape* — one a reader can only answer by resizing or
    restructuring. Carry (the budget ceiling), crash convexity (the target
    band), vega sufficiency (the sufficiency band) and the drawdown
    tolerance on the net crash loss (#547) are the four the IPS states that
    way. The IPS's other numbers are *triggers* (the four rally
    bands, delta-ratio deviation, expiry days, theta cost, gamma drift, the
    convexity cliff), which say "an event occurred, act" and are surfaced
    by ``analysis/hedge_triggers.py`` and ``analysis/roll_status.py``; or
    *interpretation* bands (the hedge-efficiency ratio, the
    market-environment regimes), which label a reading without a pass/fail
    — and the efficiency ratio in particular is derived from carry and
    convexity, so grading it here would double-count two rows that are
    already present. ``tests/test_reporting/test_ips_band_registry.py``
    pins that classification over every band the IPS defines, so a new one
    cannot be added without someone deciding which kind it is.

    **An unpriced lot leaves every row unmeasured** (9c.3). All four
    readings are of the whole book, so while ``cost.unpriced_lots`` is not
    zero none of them can be taken, and the section reads INCOMPLETE rather
    than grading the part that is priced.

    Vega sufficiency was missing until #409, which is exactly the failure
    that classification is meant to prevent: the metric was computed and
    rendered on three surfaces and graded for policy on none of them, so a
    book below the floor read PASS.
    """
    budget = format_pct(cost.budget_annual_pct, of="notional", places=2)
    trim = (
        carry_trim(
            theta_annual=cost.total_theta_annual,
            book_notional=cost.book_notional,
            budget_annual_pct=cost.budget_annual_pct,
            lots=cost.lots,
        )
        if cost.within_budget is False
        else None
    )
    remedy = None if trim is None else trim.sentence()
    unmeasured_here = cost.within_budget is None and not cost.unpriced_lots
    if unmeasured_here:
        carry_actual = NOT_MEASURED
        carry_action: str | None = (
            f"Annual carry cost: {NO_NOTIONAL}. A budget written as a share "
            "of notional has nothing to be a share of."
        )
    elif cost.within_budget is True:
        carry_action = None
        earned = format_pct(
            cost.earned_pct_of_notional,
            of=CARRY_BASIS,
            places=2,
        )
        carry_actual = (
            f"earns {earned}, spends nothing"
            if cost.earned_pct_of_notional > 0
            else display_carry(
                cost.carry_pct_of_notional,
                cost.budget_annual_pct,
                of=None,
            )
        )
    else:
        carry_actual = display_carry(
            cost.carry_pct_of_notional,
            cost.budget_annual_pct,
            of=None,
        )
        carry_action = (
            None
            if cost.within_budget is None
            else (
                "Carry is above the IPS budget of "
                f"{budget} {PER_YEAR} — trim position"
                " size, or roll to a less expensive structure, to"
                " bring theta back within budget."
            )
        )
    rows: list[IpsComplianceRow] = [
        IpsComplianceRow(
            metric="Annual carry cost",
            target=f"≤ {budget} {PER_YEAR}",
            actual=carry_actual,
            passes=cost.within_budget,
            action=carry_action,
            remedy=remedy,
            direction=(
                HedgeDirection.REDUCE if cost.within_budget is False else None
            ),
            reading=(
                None
                if cost.within_budget is None
                else float(cost.carry_pct_of_notional)
            ),
            ceiling=float(cost.budget_annual_pct),
            band_key="budget.annual_carry_pct",
        ),
    ]

    p = protection
    grading = p.convexity
    if grading is not None:
        target_str = _band_text(grading, of=CONVEXITY_BASIS)
        # The referee's display rule: one decimal, more only when rounding
        # would put the figure on the wrong side of the band from its grade.
        actual_str = grading.display(of=None)
        passes = grading.meets
        action: str | None = None
        direction: HedgeDirection | None = None
        if passes is not True:
            if grading.grade is ConvexityGrade.UNMEASURED:
                action = (
                    f"Crash convexity {COULD_NOT_BE_MEASURED} at the IPS"
                    " shock — check that the book has an underlying"
                    " position and that the crash scenario has a matching"
                    f" repriced row. {UNMEASURED_NOT_BREACHING}"
                )
            elif grading.grade is ConvexityGrade.BELOW:
                direction = HedgeDirection.ADD
                action = (
                    "Convexity is below target — the book is"
                    " under-hedged; increase hedge size, or roll to a"
                    " cheaper/deeper structure, to raise convexity."
                )
            else:
                direction = HedgeDirection.REDUCE
                action = (
                    "Convexity is above target — the book is"
                    " over-hedged; reduce hedge size, or monetize if gains"
                    " are available, to bring convexity back within band."
                )
        rows.append(
            IpsComplianceRow(
                metric=(
                    f"Crash convexity ({format_depth(grading.shock_pct)} shock)"
                ),
                target=target_str,
                actual=actual_str,
                passes=passes,
                action=action,
                direction=direction,
                reading=(
                    None
                    if passes is None or grading.value_pct is None
                    else float(grading.value_pct)
                ),
                floor=float(grading.min_pct),
                ceiling=float(grading.max_pct),
                band_key=(
                    "convexity.target_max_pct"
                    if direction is HedgeDirection.REDUCE
                    else "convexity.target_min_pct"
                ),
            ),
        )
    else:
        rows.append(
            IpsComplianceRow(
                metric="Crash convexity",
                target="—",
                actual="—",
                passes=False,
                action=(
                    "No IPS convexity policy is loaded — load one to"
                    " enable crash-convexity compliance monitoring."
                ),
            ),
        )

    rows.append(_vega_compliance_row(vega))
    rows.append(_crash_loss_row(crash_loss))
    if cost.unpriced_lots:
        rows = [_unpriced_row(row, cost.unpriced_lots) for row in rows]

    return IpsComplianceSection(
        rows=tuple(rows),
        all_pass=all(r.passes is True for r in rows),
    )


def _crash_loss_row(grading: CrashLossGrading) -> IpsComplianceRow:
    """One compliance row for the drawdown tolerance (#547).

    The grade is :func:`~deltadewa.analysis.drawdown.grade_crash_loss`'s. A
    breach is a loss *over* a ceiling that asks the hedge to *add*, so the
    row says its edge itself (``beyond``).
    """
    metric = f"Net loss ({format_depth(grading.shock_pct)} shock)"
    ceiling = format_pct(
        grading.tolerance_pct,
        of=CRASH_LOSS_BASIS,
        places=None,
    )
    target = f"≤ {ceiling}"
    if not math.isclose(grading.portfolio_beta, 1.0):
        beta = format_band_edge(grading.portfolio_beta)
        target += f" (underlying at beta {beta} to SPX)"
    passes = grading.meets
    action: str | None = None
    if passes is None:
        action = (
            f"Net loss {COULD_NOT_BE_MEASURED} — check that the book has an"
            f" underlying position. {UNMEASURED_NOT_BREACHING}"
        )
    elif not passes:
        action = (
            "The book would lose more in the IPS crash than the drawdown"
            " tolerance — add hedge size, or roll to strikes that gain more"
            " in a crash."
        )
    breached = passes is False
    return IpsComplianceRow(
        metric=metric,
        target=target,
        actual=grading.display(of=None),
        passes=passes,
        action=action,
        direction=HedgeDirection.ADD if breached else None,
        beyond=BreachDirection.ABOVE if breached else None,
        reading=grading.loss_pct,
        ceiling=float(grading.tolerance_pct),
        band_key="drawdown.max_tolerance_pct",
    )


def _unpriced_row(row: IpsComplianceRow, count: int) -> IpsComplianceRow:
    """Read *row* as unmeasured because *count* held lots are unpriced."""
    return replace(
        row,
        actual="—",
        passes=None,
        direction=None,
        action=(
            f"{row.metric} {COULD_NOT_BE_MEASURED}: {lots_not_priced(count)}."
            f" See Market data. {UNMEASURED_NOT_BREACHING}"
        ),
    )


def _vega_compliance_row(vega: VegaSection) -> IpsComplianceRow:
    """One compliance row for vega sufficiency (#409).

    Same shape as the carry and convexity rows above: target, actual,
    pass/fail, and an ``action`` set exactly when the row fails. The action
    branches on *which side* of the band the reading fell — below the floor
    the hedge barely responds to a vol spike (buy more vega), above the
    ceiling the book is vega-dominated rather than convexity-driven (a
    different problem with the opposite remedy), and an unmeasured reading
    is neither.
    """
    # The en dash matches the convexity row's own target string above,
    # built the same way and read on the same table, and an edge is never
    # rounded away: a 1.45 floor is "1.45%", not "1.4%" or "1.5%" (#469).
    target = vega.band_display(of=VEGA_BASIS)
    if vega.sufficiency_pct is None:
        return IpsComplianceRow(
            metric="Vega sufficiency",
            target=target,
            actual="—",
            passes=None,
            action=(
                f"Vega sufficiency {COULD_NOT_BE_MEASURED} — check that the"
                " book has a value to measure the vol shock against."
                f" {UNMEASURED_NOT_BREACHING}"
            ),
        )

    passes = vega.meets_target
    action: str | None = None
    direction: HedgeDirection | None = None
    if passes is not True:
        if vega.grade is ConvexityGrade.BELOW:
            direction = HedgeDirection.ADD
            action = (
                "Vega sufficiency is below the IPS floor — the book will"
                " barely respond to a volatility spike; increase hedge"
                " size, or roll to longer-dated or nearer-the-money"
                " strikes, to raise vega."
            )
        else:
            direction = HedgeDirection.REDUCE
            action = (
                "Vega sufficiency is above the IPS ceiling — the book is"
                " vega-dominated rather than convexity-driven; trim vega"
                " or shift toward deeper, more convex strikes."
            )
    return IpsComplianceRow(
        metric="Vega sufficiency",
        target=target,
        # The referee's display rule, as the convexity row beside it uses:
        # the printed figure never contradicts the grade (#469).
        actual=vega.display(of=None),
        passes=passes,
        action=action,
        direction=direction,
        reading=(
            None
            if passes is None or vega.sufficiency_pct is None
            else float(vega.sufficiency_pct)
        ),
        floor=float(vega.floor_pct),
        ceiling=float(vega.ceiling_pct),
        band_key=(
            "vega.sufficiency_max_pct"
            if direction is HedgeDirection.REDUCE
            else "vega.sufficiency_min_pct"
        ),
    )


# ── Formatting helpers (module-private) ───────────────────────────────────


def _band_text(grading: ConvexityGrading, *, of: str | None) -> str:
    """Return the band as the reports print it, edges never rounded away."""
    return format_pct_band(
        grading.min_pct,
        grading.max_pct,
        of=of,
        min_places=1,
    )


def _convexity_text(protection: ProtectionSection) -> str:
    """Return the convexity reading as the referee says to print it (#434).

    Never rounds a figure onto the wrong side of the band from the PASS/FAIL
    beside it; an em dash when there is no reading.
    """
    if protection.convexity is None:
        return "—"
    return protection.convexity.display(of=None)


def _carry_text(cost: CostSection) -> str:
    """Section 1's carry, printed as the budget test judges it (#493)."""
    if cost.within_budget is None and not cost.unpriced_lots:
        return NOT_MEASURED
    return display_carry(
        cost.carry_pct_of_notional,
        cost.budget_annual_pct,
        of=None,
    )


def _budget_text(cost: CostSection) -> str:
    """Section 1's budget, never rounded away."""
    return format_pct(
        cost.budget_annual_pct,
        of=None,
        places=edge_places(cost.budget_annual_pct, min_places=2),
    )


_REALIZED_VS_THETA_NOTE: Final = (
    "Realized carry is measured from recorded fills and marks; theta "
    "carry is a forward model estimate of the current book. They answer "
    "different questions and will not agree."
)
_REALIZED_SIGN_NOTE: Final = (
    "A positive realized carry is a cost; a negative one means the hedge paid."
)


def _realized_vs_theta_note(latest: RealizedCarry | None) -> str:
    """Say how realized carry and theta carry relate, for this period.

    Over a period whose two marks were priced on one close with nothing
    traded, only time moved, so the two figures are the same quantity said
    two ways and should agree (#672). The note says so, not "will not agree".
    """
    if latest is None or latest.shared_close is None:
        return f"{_REALIZED_VS_THETA_NOTE} {_REALIZED_SIGN_NOTE}"
    return (
        "Realized carry is measured from recorded fills and marks; theta "
        "carry is a forward model estimate of the current book. They "
        f"should agree for {format_date(latest.start)} to "
        f"{format_date(latest.end)}: both marks are priced on the "
        f"{format_date(latest.shared_close)} close and nothing was traded, "
        f"so only time moved. {_REALIZED_SIGN_NOTE}"
    )


def _figure_cell(figure: str, annualised: str | None) -> str:
    return figure if annualised is None else f"{figure} ({annualised})"


def _return_cell(result: HedgedReturn | None, *, after: bool) -> str:
    if result is None:
        return "—"
    value = result.after_hedge_pct if after else result.before_hedge_pct
    return (
        "unavailable"
        if value is None
        else format_pct(value, of=None, places=2, signed=True)
    )


def _theta_rows(rf: ReturnFramingSection) -> list[tuple[str, str]]:
    rows = [
        (
            "Theta carry drag (annual, model)",
            _drag_text(rf),
        ),
    ]
    if (
        rf.weekly_carry_cost is not None
        and rf.elapsed_days is not None
        and rf.cumulative_carry_cost is not None
        and rf.cumulative_since is not None
    ):
        rows += [
            (
                "Theta carry this period (model)",
                (
                    f"{format_money(rf.weekly_carry_cost)} over "
                    f"{format_days(rf.elapsed_days)}"
                ),
            ),
            (
                f"Theta carry since {format_date(rf.cumulative_since)} (model)",
                format_money(rf.cumulative_carry_cost),
            ),
        ]
    if rf.premium_paid_point_in_time is not None:
        rows.append(
            (
                "Point-in-time premium invested",
                format_money(rf.premium_paid_point_in_time),
            ),
        )
    return [
        (label, _whole_book(value, rf.unpriced_lots)) for label, value in rows
    ]


def _reason_notes(
    breaks: tuple[Break, ...],
    *,
    lead: str,
    noun: str = "reason",
) -> list[str]:
    """List every reason, grouped by kind: none is counted away."""
    notes = [f"{lead} ({format_count(len(breaks), noun)}):"]
    for heading, texts in grouped_reasons(breaks):
        notes.append(f"{heading[0].upper()}{heading[1:]} ({len(texts)}):")
        notes.extend(f"- {text}" for text in texts)
    return notes


def _break_notes(carry: RealizedCarry) -> list[str]:
    if carry.reconcilable:
        return []
    return _reason_notes(
        carry.breaks,
        lead=(
            f"Since {format_date(carry.start)}, realized carry cannot be "
            "reconciled "
            "against statements"
        ),
    )


def _period_break_notes(
    cost: ProgramCost,
    inception: RealizedCarry,
) -> list[str]:
    """Name the reasons a period inside the span has that the span lacks.

    The span can be exact while one of its periods is not: a trade dated in
    one period but recorded after that period's mark breaks that period's
    lot rule only (``_late_fill_breaks``), and its lot and its cash both fall
    inside the span's two ends. Without this the period would read clean
    beside a ``history_cli status`` that says otherwise. Reasons the span's
    own notes already list are not repeated.
    """
    notes: list[str] = []
    for period in cost.periods:
        new = tuple(b for b in period.breaks if b not in inception.breaks)
        if new:
            notes += _reason_notes(
                new,
                lead=(
                    f"From {format_date(period.start)} to "
                    f"{format_date(period.end)}, realized carry cannot be "
                    "reconciled against statements"
                ),
                noun="further reason",
            )
    return notes


def _repricing_notes(lines: CostLines) -> list[str]:
    """Name every change of pricing source in the span (#566)."""
    if not lines.repricings:
        return []
    return [
        repricing_lead(len(lines.repricings)),
        *(f"- {line}" for line in lines.repricings),
    ]


def _inside_notes(lines: CostLines) -> list[str]:
    """Say what is unmeasured between the span's ends, when anything is."""
    if lines.inside is None:
        return []
    return [f"{lines.inside[0].upper()}{lines.inside[1:]}."]


def _basis_notes(section: RealizedCarrySection) -> list[str]:
    """Say when the figures start again because the marks changed basis."""
    if section.cost is None or section.cost.basis_since is None:
        return []
    return [
        (
            f"The marks changed basis on "
            f"{format_date(section.cost.basis_since)}, so the figures above "
            "start there."
        ),
    ]


def _lot_notes(section: RealizedCarrySection) -> list[str]:
    """Say what the history check found about the lots held."""
    if section.lot_findings is None:
        return ["The lots held were not checked against the history."]
    damage = (
        [
            (
                "The history check found damage to the history files; the "
                "action queue says what."
            ),
        ]
        if section.history_damaged
        else []
    )
    if section.loss_unchecked is not None:
        why = section.loss_unchecked
        damage.append(f"{why[0].upper()}{why[1:]}.")
    if not section.lot_findings:
        return damage
    return [
        *damage,
        "The history does not explain these lots against the saved book:",
        *(f"- {finding}" for finding in section.lot_findings),
    ]


def _clean_notes(section: RealizedCarrySection) -> list[str]:
    """Say so, once, when everything checked ties."""
    carry = section.inception
    cost = section.cost
    if carry is None or cost is None:
        return []
    span_ties = (
        cost.status is CostStatus.MEASURED
        and carry.reconcilable
        and all(period.reconcilable for period in cost.periods)
    )
    lots_tie = section.lot_findings == () and section.history_whole
    return [CLEAN_SPAN] if span_ties and lots_tie else []


def _measured_rows(
    section: RealizedCarrySection,
) -> tuple[list[tuple[str, str]], list[str]]:
    inception = section.inception
    lines = section.lines
    if inception is None or lines is None:  # pragma: no cover - MEASURED
        return [], []
    start = format_date(inception.start)
    rows = [
        (
            f"Realized carry since {start}, gross",
            _figure_cell(lines.figure, lines.annualised),
        ),
        (
            f"Realized carry since {start}, net of monetization",
            _figure_cell(
                lines.net_figure or NOT_MEASURED, lines.net_annualised
            ),
        ),
    ]
    if section.latest is not None:
        rows.append(
            (
                (
                    f"Realized carry {format_date(section.latest.start)} to "
                    f"{format_date(section.latest.end)}, gross"
                ),
                NOT_MEASURED
                if section.latest.leaves_out_lots
                else format_money(section.latest.gross)
                + (
                    ""
                    if section.latest.gross_annual_pct is None
                    else " ("
                    + format_pct(
                        section.latest.gross_annual_pct,
                        of=CARRY_BASIS,
                        places=2,
                        signed=True,
                    )
                    + ")"
                ),
            ),
        )
    rows += [
        (
            f"Before-hedge return since {start} (the index's price alone)",
            _return_cell(section.inception_return, after=False),
        ),
        (
            f"After-hedge return since {start} (of starting portfolio value)",
            # It subtracts net carry; the before-hedge return is spot alone.
            NOT_MEASURED
            if inception.leaves_out_lots
            else _return_cell(section.inception_return, after=True),
        ),
    ]
    notes = [
        _realized_vs_theta_note(section.latest or inception),
        *([lines.budget] if lines.budget else []),
        *_basis_notes(section),
        # The ends of every period shown, the latest one's start included.
        *mark_ages(
            [p for p in (inception, section.latest) if p is not None],
            limit_sessions=section.feed_down_after_sessions,
        ),
        *lines.rolls,
        *_repricing_notes(lines),
        *_inside_notes(lines),
        *_break_notes(inception),
        *(
            _period_break_notes(section.cost, inception)
            if section.cost is not None
            else []
        ),
        *_lot_notes(section),
        *_clean_notes(section),
    ]
    reason = (
        section.inception_return.unavailable_reason
        if section.inception_return is not None
        else None
    )
    if reason:
        notes.append(f"Before/after-hedge return unavailable: {reason}.")
    return rows, notes


def realized_framing_rows(
    rf: ReturnFramingSection,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Build §4's rows and notes once, for both renderers.

    Only called when ``rf.realized`` is set. One builder rather than one
    per format, so the markdown and HTML digests cannot disagree about
    what §4 says.

    Returns:
        ``(rows, notes)``: label/value pairs for the table, then the
        sentences under it, in order.

    """
    section = rf.realized
    rows = _theta_rows(rf)
    notes: list[str] = []
    if section is None:  # pragma: no cover - callers check first
        return rows, notes
    if section.status is RealizedStatus.UNREADABLE:
        rows.append(("Realized carry", NOT_MEASURED))
        notes.append(f"The position history could not be read: {section.error}")
    elif section.status is RealizedStatus.NOT_STARTED:
        rows.append(("Realized carry", "not started"))
        notes.append(
            "The position history has not started. Run `python -m "
            "deltadewa.history_cli init`.",
        )
    else:
        carried_in = (
            f"mark, which left a lot out, so its value is {NOT_MEASURED}"
            if section.opening_leaves_out
            else f"mark of {format_money(section.opening_value or 0.0)}"
        )
        notes.append(
            f"No position history before "
            f"{format_date(section.history_start)}. The book "
            f"held then is carried in at its {str(section.basis).lower()} "
            f"{carried_in}.",
        )
        if section.status is RealizedStatus.ONE_MARK:
            rows.append(
                (
                    "Realized carry",
                    (
                        "not yet measurable (one mark, "
                        f"{format_date(section.history_start)})"
                    ),
                ),
            )
        else:
            measured_rows, measured_notes = _measured_rows(section)
            rows += measured_rows
            notes += measured_notes
    if section.mark_note:
        notes.append(f"This week: {section.mark_note}.")
    return rows, notes


def _realized_framing_html(rf: ReturnFramingSection) -> str:
    """Render §4's realized-carry table and notes as HTML."""
    rows, notes = realized_framing_rows(rf)
    row_html = "\n".join(
        f"<tr><td>{escape(label)}</td><td>{escape(value)}</td></tr>"
        for label, value in rows
    )
    note_html = "\n".join(
        f'<p class="note">{escape(note)}</p>' for note in notes
    )
    return (
        "<table>\n<tr><th></th><th>Value</th></tr>\n"
        f"{row_html}\n</table>\n{note_html}"
    )


def _input_lines_markdown(lines: tuple[str, ...]) -> list[str]:
    """Render the pricing-input lines as bullets, or nothing if none."""
    if not lines:
        return []
    return [*(f"- {line}" for line in lines), ""]


def _input_lines_html(lines: tuple[str, ...]) -> str:
    """Render the pricing-input lines as a list; nothing when there are none."""
    if not lines:
        return ""
    return (
        "<ul>" + "".join(f"<li>{escape(line)}</li>" for line in lines) + "</ul>"
    )


def _stale_suffix(mc: MarketContextSection) -> str:
    """Return the mark beside a verdict computed on old prices, or ""."""
    mark = stale_verdict_mark(mc.alarm, mc.old_quotes)
    return "" if mark is None else f" ({mark})"


def _whole_book(text: str, unpriced: int) -> str:
    """Return *text*, a figure for the whole book, or that it is unmeasured.

    With a lot unpriced the digest prints no whole-book figure (decided
    2026-12-01): one over the other lots can err either way, and its reader
    acts on it.
    """
    return NOT_MEASURED if unpriced else text


def _section_unmeasured_note(count: int) -> str:
    """Say why a section shows no figure for the whole book."""
    return (
        f"{lots_not_priced(count)}: no figure for the whole book is shown here."
    )


_RESTARTED_TOTAL: Final[str] = (
    "The running carry total starts again this week: the week before had a "
    "lot not priced, so it could not be carried on."
)


def _return_framing_notes(report: ProgramReport) -> list[str]:
    """List what §4 must say about figures a lot left unmeasured."""
    if report.cost.unpriced_lots:
        return [_section_unmeasured_note(report.cost.unpriced_lots)]
    if report.return_framing.cumulative_restarted:
        return [_RESTARTED_TOTAL]
    return []


def _notes_html(notes: list[str]) -> str:
    """Render section notes as paragraphs, or nothing."""
    return "".join(f'<p class="note">{escape(note)}</p>' for note in notes)


#: The figure counts long put premium only, and says so (9c.5, B4).
_PREMIUM_LABEL: Final = "Put premium paid (long legs)"


def _premium_text(p: ProtectionSection) -> str:
    return f"{format_money(p.premium_paid)} ({p.premium_basis})"


def _unpriced_cost_note(count: int) -> str:
    """Say why §1 shows no cost figure and grades none."""
    return (
        f"{lots_not_priced(count)}: no figure for the whole book is shown, "
        "and carry is not checked against its budget."
    )


def _carry_notes(cost: CostSection) -> list[str]:
    """Say how §1's net carry came about, and what it spends (#588, #607).

    The budget is graded on net carry, so a reader is shown the split behind
    it, and a book that earns theta is told it spends nothing. With no
    notional there is no share to take, which is said and not shown as 0%.
    """
    if cost.unpriced_lots:
        return []
    if cost.within_budget is None:
        return [f"Carry against the budget: {NO_NOTIONAL}."]
    split = carry_split(cost.long_theta_annual, cost.short_theta_annual)
    notes = [f"Net carry is the whole structure's theta: {split}."]
    if cost.earned_pct_of_notional > 0:
        earned = format_pct(cost.earned_pct_of_notional, of=None, places=2)
        notes.append(
            f"The book earns {earned} of {CARRY_BASIS}; nothing is spent "
            "against the budget."
        )
    return notes


def _pass_fail_md(value: bool | None) -> str:
    """Markdown pass/fail indicator (✓ PASS / ✗ FAIL / —)."""
    if value is None:
        return "—"
    if value:
        return f"✓ {say(ComplianceStanding.PASS)}"
    return f"✗ {say(ComplianceStanding.FAIL)}"


def _accepted_words(metric: str, accepted: Mapping[str, date]) -> str:
    """Say beside a row that its breach is accepted, or nothing."""
    day = accepted.get(metric)
    if day is None:
        return ""
    return f" ({say(BreachState.ACCEPTED)} {format_date(day)})"


def _action_lead(row: IpsComplianceRow, accepted: Mapping[str, date]) -> str:
    """Head a row's note by what it holds (#637).

    A row that could not be measured says what is missing, not an action: its
    note is the reason, and a reader looking for something to do finds the
    word "action" over a sentence that asks for none. An accepted breach
    recommends no action either.
    """
    if row.passes is None:
        return f"{NOT_MEASURED.capitalize()} — {row.metric}"
    if row.metric in accepted:
        return f"{say(BreachState.ACCEPTED).capitalize()} — {row.metric}"
    return f"Recommended action — {row.metric}"


def _action_text(
    row: IpsComplianceRow,
    accepted: Mapping[str, date],
) -> str:
    """Return a row's note: what to do, or that it was accepted."""
    day = accepted.get(row.metric)
    if day is None:
        return row.action or ""
    return (
        f"You accepted this on {format_date(day)}. It is still outside its "
        "band and is looked at again at the quarterly review."
    )


def _standing_md(ic: IpsComplianceSection) -> str:
    """Markdown overall verdict: PASS, FAIL, or INCOMPLETE naming the gap."""
    standing = ic.standing
    if standing is ComplianceStanding.INCOMPLETE:
        missing = ", ".join(ic.unmeasured_metrics)
        word = say(ComplianceStanding.INCOMPLETE)
        return f"— {word} ({NOT_MEASURED}: {missing})"
    return _pass_fail_md(standing is ComplianceStanding.PASS)


def _standing_html(ic: IpsComplianceSection) -> str:
    """HTML overall verdict: PASS, FAIL, or INCOMPLETE naming the gap."""
    standing = ic.standing
    if standing is ComplianceStanding.INCOMPLETE:
        missing = escape(", ".join(ic.unmeasured_metrics))
        word = say(ComplianceStanding.INCOMPLETE)
        return f"<span>&#8212; {word} ({NOT_MEASURED}: {missing})</span>"
    return _pass_fail_html(standing is ComplianceStanding.PASS)


def _pass_fail_html(value: bool | None) -> str:
    """HTML pass/fail indicator with colour class."""
    if value is None:
        return "<span>—</span>"
    if value:
        word = say(ComplianceStanding.PASS)
        return f'<span class="pass">✓ {word}</span>'
    return f'<span class="fail">✗ {say(ComplianceStanding.FAIL)}</span>'


_MAX_NAMED_EXPIRED_LEGS: Final[int] = 3


def expired_legs_caveat(legs: tuple[str, ...]) -> str | None:
    """Build the #375 plain-text caveat naming excluded expired legs.

    Public (no leading underscore): reused by ``/monitor``'s compliance
    strip, which renders the same sentence — never a second wording of
    its own — as a ``plain-language`` paragraph.

    Args:
        legs: ``ProtectionSection.excluded_expired_legs``. Each entry is
            one leg label from
            ``analysis.crash_repricing.describe_expired_legs``.

    Returns:
        ``None`` when *legs* is empty (the common case — nothing to
        caveat). Otherwise one sentence, singular/plural as appropriate,
        naming up to :data:`_MAX_NAMED_EXPIRED_LEGS` legs and summarising
        the rest as ``"...and N more."``.

    """
    if not legs:
        return None
    shown = legs[:_MAX_NAMED_EXPIRED_LEGS]
    remainder = len(legs) - len(shown)
    named = ", ".join(shown)
    if remainder > 0:
        named += f", …and {remainder} more"
    excluded = format_count(len(legs), "expired leg")
    return f"Convexity excludes {excluded}: {named}."


def _expired_caveat_html(legs: tuple[str, ...]) -> str:
    """HTML ``<div class="caveat">`` for :func:`expired_legs_caveat`.

    ``""`` when *legs* is empty — matching the empty-string convention the
    data-quality caveat already uses in :func:`render_html_body`, so an
    unconditional f-string insertion renders nothing rather than a blank
    ``<div>``.
    """
    caveat = expired_legs_caveat(legs)
    if caveat is None:
        return ""
    return f'<div class="caveat">{escape(caveat)}</div>'


def _priced_on(mc: MarketContextSection) -> str:
    """Say the close a figure section is priced on, beside its heading."""
    if mc.priced_session is None:
        return "No close prices this section."
    return f"Priced on the {format_date(mc.priced_session)} close."


def _market_context_markdown(mc: MarketContextSection) -> list[str]:
    """Render §3: the feed alarm if up, the readings, what priced the book."""
    lines = ["## 3. Market Context", ""]
    if mc.alarm is not None:
        lines += [f"> ⚠ **{mc.alarm.headline}**", ""]
    vix_str = (
        format_number(mc.vix, places=1) if mc.vix is not None else NOT_MEASURED
    )
    skew_str = (
        describe_skew_percentile(mc.skew_percentile, mc.skew_lookback_days)
        if mc.skew_percentile is not None
        else NOT_MEASURED
    )
    lines += [
        "| Metric | Value |",
        "|--------|-------|",
        f"| VIX | {vix_str} |",
        f"| VIX regime | {mc.regime_label or NOT_MEASURED} |",
        f"| SKEW percentile | {skew_str} |",
        (
            "| Price of protection now | "
            f"{mc.hedge_cost_verdict or NOT_MEASURED} |"
        ),
        f"| Prices | {mc.freshness} |",
        (
            "| Market readings (VIX, term structure, SKEW) | "
            f"{mc.market_readings_quality} |"
        ),
        "",
    ]
    if mc.old_quotes is not None:
        lines += [f"> ⚠ {mc.old_quotes.sentence}", ""]
    return lines + _input_lines_markdown(mc.input_lines)


def _market_context_html(mc: MarketContextSection) -> str:
    """Render §3 as HTML: the same content as the markdown."""
    caveat_html = ""
    if mc.alarm is not None:
        caveat_html = (
            '<div class="caveat">&#9888;&#160;'
            f"<strong>{escape(mc.alarm.headline)}</strong></div>"
        )
    vix_str = (
        format_number(mc.vix, places=1) if mc.vix is not None else NOT_MEASURED
    )
    skew_str = (
        escape(
            describe_skew_percentile(
                mc.skew_percentile,
                mc.skew_lookback_days,
            ),
        )
        if mc.skew_percentile is not None
        else NOT_MEASURED
    )
    old_quotes_html = (
        ""
        if mc.old_quotes is None
        else '<div class="caveat">&#9888;&#160;'
        f"{escape(mc.old_quotes.sentence)}</div>"
    )
    return f"""<h2>3. Market Context</h2>
{caveat_html}
<table>
<tr><th>Metric</th><th>Value</th></tr>
<tr><td>VIX</td><td>{vix_str}</td></tr>
<tr><td>VIX regime</td><td>{escape(mc.regime_label or NOT_MEASURED)}</td></tr>
<tr><td>SKEW percentile</td><td>{skew_str}</td></tr>
<tr><td>Price of protection now</td>\
<td>{escape(mc.hedge_cost_verdict or NOT_MEASURED)}</td></tr>
<tr><td>Prices</td><td>{escape(mc.freshness)}</td></tr>
<tr><td>Market readings (VIX, term structure, SKEW)</td>\
<td>{escape(mc.market_readings_quality)}</td></tr>
</table>
{old_quotes_html}
{_input_lines_html(mc.input_lines)}"""


def _weekly_rows_if_known(
    rf: ReturnFramingSection,
) -> list[tuple[str, str]] | None:
    """Build §4's theta-only rows once, for both renderers, or ``None``.

    ``None`` for a standalone report, which has no week to integrate over.
    """
    if (
        rf.weekly_carry_cost is None
        or rf.elapsed_days is None
        or rf.cumulative_carry_cost is None
        or rf.cumulative_since is None
        or rf.premium_paid_point_in_time is None
    ):
        return None
    rows = [
        ("Annual carry drag", _drag_text(rf)),
        (
            "Carry cost this period",
            (
                f"{format_money(rf.weekly_carry_cost)} over "
                f"{format_days(rf.elapsed_days)}"
            ),
        ),
        (
            f"Cumulative carry cost since {format_date(rf.cumulative_since)}",
            format_money(rf.cumulative_carry_cost),
        ),
        (
            "Point-in-time premium invested",
            format_money(rf.premium_paid_point_in_time),
        ),
    ]
    return [
        (label, _whole_book(value, rf.unpriced_lots)) for label, value in rows
    ]


def _drag_text(rf: ReturnFramingSection) -> str:
    if rf.carry_drag_annual_pct is None:
        return NOT_MEASURED
    drag = format_pct(
        rf.carry_drag_annual_pct,
        of="notional",
        places=2,
    )
    if rf.carry_drag_annual_pct == 0:
        return f"{drag} {PER_YEAR}"
    return f"\u2212{drag} {PER_YEAR}"


def _return_framing_markdown(report: ProgramReport) -> list[str]:
    """Render §4: realized carry, else the week's theta, else pending."""
    rf = report.return_framing
    lines = [
        "## 4. Return Framing",
        "",
        f"_{_priced_on(report.market_context)}_",
        "",
    ]
    weekly = _weekly_rows_if_known(rf)
    if rf.realized is not None:
        rows, notes = realized_framing_rows(rf)
        lines += ["| | Value |", "|---|-------|"]
        lines += [f"| {label} | {value} |" for label, value in rows]
        lines.append("")
        for note in notes:
            lines += [note if note.startswith("- ") else f"> {note}", ""]
    elif weekly is not None:
        lines += ["| | Value |", "|---|-------|"]
        lines += [f"| {label} | {value} |" for label, value in weekly]
        lines += ["", f"> {_WEEKLY_CARRY_NOTE}", ""]
    else:
        lines += [
            "| | Value |",
            "|---|-------|",
            "| Before-hedge return | PENDING |",
            (
                "| Annual carry drag | "
                f"{_whole_book(_drag_text(rf), rf.unpriced_lots)} |"
            ),
            "| After-hedge return | PENDING |",
            "",
            f"> {_PENDING_NOTE}",
            "",
        ]
    for note in _return_framing_notes(report):
        lines += [f"> {note}", ""]
    return lines


def _return_framing_html(rf: ReturnFramingSection) -> str:
    """Render §4's table as HTML: the same content as the markdown."""
    if rf.realized is not None:
        return _realized_framing_html(rf)
    weekly = _weekly_rows_if_known(rf)
    if weekly is not None:
        body = "".join(
            f"<tr><td>{escape(label)}</td><td>{escape(value)}</td></tr>\n"
            for label, value in weekly
        )
        return f"""<table>
<tr><th></th><th>Value</th></tr>
{body}</table>
<p class="note">{escape(_WEEKLY_CARRY_NOTE)}</p>"""
    drag = escape(_whole_book(_drag_text(rf), rf.unpriced_lots))
    return f"""<table>
<tr><th></th><th>Value</th></tr>
<tr><td>Before-hedge return</td>\
<td class="pending">PENDING</td></tr>
<tr><td>Annual carry drag</td>\
<td>{drag}</td></tr>
<tr><td>After-hedge return</td>\
<td class="pending">PENDING</td></tr>
</table>
<p class="note">{escape(_PENDING_NOTE)}</p>"""


# ── Markdown renderer ─────────────────────────────────────────────────────


def render_markdown(report: ProgramReport) -> str:
    """Render a ProgramReport as a Markdown string.

    Sections follow the `Part VII
    <https://qwertytam.github.io/deltadewa-handbook/part-7/>`_
    handbook format, separated by horizontal rules.  The IPS compliance
    block is a Markdown pipe table, followed by a recommended-action line
    for each failing row.  Pass/fail uses ✓/✗ symbols.  A blockquote
    caveat is injected in the market-context section when data quality is
    STATIC or UNAVAILABLE.  §7 Market timing renders whenever
    ``report.decision`` is set (#307).

    Args:
        report: Assembled report to render.

    Returns:
        Multi-line Markdown string suitable for display or export.

    """
    lines: list[str] = []

    # ── Header ──────────────────────────────────────────────────────────
    h = report.header
    lines += [
        "# Part VII: Hedge Program Report",
        "",
        f"**Program:** {h.program_name} ({h.instrument})  ",
        f"**Period:** {h.period_label}  ",
        f"**As of:** {format_date(h.as_of)}",
        "",
        "---",
        "",
    ]

    # ── 1. Cost ─────────────────────────────────────────────────────────
    c = report.cost
    theta = format_carry_cost(c.total_theta_annual)
    lines += [
        "## 1. Cost",
        "",
        f"_{_priced_on(report.market_context)}_",
        "",
        "| Metric | Value |",
        "|--------|-------|",
        (
            "| Annual carry (net theta) | "
            f"{_whole_book(theta, c.unpriced_lots)}"
            " |"
        ),
        (
            "| Carry cost as % of notional a year | "
            f"{_whole_book(_carry_text(c), c.unpriced_lots)}"
            " |"
        ),
        f"| IPS budget | ≤ {_budget_text(c)} |",
        f"| Status | {_pass_fail_md(c.within_budget)} |",
        "",
    ]
    if c.unpriced_lots:
        lines += [f"> {_unpriced_cost_note(c.unpriced_lots)}", ""]
    lines += [f"> {note}" for note in _carry_notes(c)]
    if _carry_notes(c):
        lines.append("")

    # ── 2. Protection ───────────────────────────────────────────────────
    p = report.protection
    ratio_str = (
        format_multiple(p.payoff_vs_premium)
        if p.payoff_vs_premium is not None
        else "—"
    )
    crash_label = (
        f"{format_depth(p.ips_crash_pct)} shock"
        if p.ips_crash_pct is not None
        else f"{NO_WORD} (no IPS scenario)"
    )
    target_band = (
        _band_text(p.convexity, of=CONVEXITY_BASIS)
        if p.convexity is not None
        else "—"
    )
    lines += [
        "## 2. Protection",
        "",
        f"_{_priced_on(report.market_context)}_",
        "",
        "| Metric | Value |",
        "|--------|-------|",
        (
            f"| {_PREMIUM_LABEL} | "
            f"{_whole_book(_premium_text(p), c.unpriced_lots)} |"
        ),
        f"| IPS crash scenario | {crash_label} |",
        (
            "| Payoff-vs-premium multiple at crash (long puts only) | "
            f"{_whole_book(ratio_str, c.unpriced_lots)} |"
        ),
        f"| {CONVEXITY_ROW_LABEL} | {_convexity_text(p)} |",
        f"| IPS convexity target | {target_band} |",
        f"| Status | {_pass_fail_md(p.meets_target)} |",
        "",
        (
            "> The payoff-vs-premium multiple is crash payoff per dollar "
            "of premium paid. It is not the offset ratio (payoff per dollar "
            "of underlying loss offset) shown on `/monitor`. See the "
            "handbook's [Ratio Disambiguation]"
            "(https://qwertytam.github.io/deltadewa-handbook/0.1/"
            "part-6/ratio-disambiguation/) page."
        ),
        "",
    ]
    expired_caveat = expired_legs_caveat(p.excluded_expired_legs)
    if expired_caveat is not None:
        lines += [f"> {expired_caveat}", ""]
    if c.unpriced_lots:
        lines += [f"> {_section_unmeasured_note(c.unpriced_lots)}", ""]

    # ── 3. Market Context ───────────────────────────────────────────
    lines += _market_context_markdown(report.market_context)

    # ── 4. Return Framing ──────────────────────────────────────
    lines += _return_framing_markdown(report)

    # ── 5. Monetization Realized ─────────────────────────────────────────
    m = report.monetization
    lines += [
        "## 5. Monetization Realized",
        "",
        f"_{_priced_on(report.market_context)}_",
        "",
        f"Realized gains: **{m.realized_label}**",
        "",
    ]
    if m.unavailable_reason is not None:
        lines += [f"Recommended advisory: {m.unavailable_reason}", ""]
    if m.recommended_cumulative_sell_pct is not None:
        gain_str = (
            format_pct(m.current_gain_pct, of="premium paid", signed=True)
            if m.current_gain_pct is not None
            else "unknown (cost basis unavailable)"
        )
        harvest_str = (
            format_money(m.value_to_harvest)
            if m.value_to_harvest is not None
            else "—"
        )
        sell_str = format_pct(
            m.recommended_cumulative_sell_pct,
            of="the long puts",
        )
        lines += [
            "Recommended advisory (not realized):",
            "",
            "| Metric | Value |",
            "|--------|-------|",
            f"| Current hedge gain (long puts only) | {gain_str} |",
            f"| Recommended cumulative sell | {sell_str} |",
            f"| Estimated value to harvest | {harvest_str} |",
            "",
        ]
    lines += [
        (
            "_Monetization is reported separately and never netted"
            " against carry cost._  "
        ),
        f"IPS schedule: {format_count(m.schedule_steps, 'step')} defined.",
        "",
    ]

    # ── 6. IPS Compliance ────────────────────────────────────────────────
    ic = report.ips_compliance
    stale = _stale_suffix(report.market_context)
    lines += [
        f"## 6. IPS Compliance{stale}",
        "",
        f"_{_priced_on(report.market_context)}_",
        "",
        "| Metric | Target | Actual | Status |",
        "|--------|--------|--------|--------|",
    ]
    accepted = dict(report.accepted_breaches)
    for row in ic.rows:
        lines.append(
            f"| {row.metric} | {row.target}"
            f" | {row.actual} | {_pass_fail_md(row.passes)}"
            f"{_accepted_words(row.metric, accepted)} |",
        )
    lines += [
        "",
        f"**Overall: {_standing_md(ic)}**",
        "",
    ]
    action_rows = [row for row in ic.rows if row.action is not None]
    if action_rows:
        lines += [
            f"**{_action_lead(row, accepted)}:** {_action_text(row, accepted)}"
            for row in action_rows
        ]
        lines.append("")

    # ── 7. Market timing ───────────────────────────────────────────────
    d = report.decision
    if d is not None:
        lines += [
            f"## 7. {MARKET_TIMING_TITLE}{stale}",
            "",
            f"**Verdict:** {say(DecisionVerdict(d.verdict))}  ",
            f"**Rationale:** {d.rationale}",
            "",
            f"> {MARKET_TIMING_SCOPE}",
            "",
        ]
        lines += [f"**Whether and how to buy:** {_timing_text(d)}", ""]
        if d.data_quality_note is not None:
            lines += [
                f"> withheld: market readings — {d.data_quality_note}",
                "",
            ]

    return "\n".join(lines)


# ── HTML renderer ─────────────────────────────────────────────────────────


# Public (no leading underscore): the M2.6 weekly digest reuses this verbatim
# so its own document shell matches this one visually, rather than embedding
# a second, drifting copy of the same CSS.
HTML_STYLE = """\
body {
  font-family: system-ui, -apple-system, sans-serif;
  max-width: 820px; margin: 2rem auto; padding: 0 1rem;
  color: #1a1a1a; line-height: 1.5;
}
h1 {
  font-size: 1.4rem; border-bottom: 2px solid #333;
  padding-bottom: .4rem; margin-bottom: .5rem;
}
h2 {
  font-size: 1.05rem; border-bottom: 1px solid #ccc;
  margin-top: 2rem; margin-bottom: .5rem;
}
table {
  border-collapse: collapse; width: 100%;
  margin: .5rem 0; font-size: .9rem;
}
th, td { border: 1px solid #ccc; padding: .35rem .7rem; text-align: left; }
th { background: #f5f5f5; font-weight: 600; }
.pass { color: #2a7a2a; font-weight: 600; }
.fail { color: #cc2222; font-weight: 600; }
.caveat {
  background: #fff8e1; border-left: 4px solid #f9a825;
  padding: .5rem 1rem; margin: .5rem 0; font-size: .9rem;
}
.pending { color: #888; font-style: italic; }
p.note { font-size: .85rem; color: #555; margin-top: .3rem; }"""


def render_html(report: ProgramReport) -> str:
    """Render a ProgramReport as a self-contained HTML document.

    The returned string is a complete ``<!DOCTYPE html>`` page with an
    inline ``<style>`` block — no external dependencies.  Suitable for
    saving to a file or displaying in a Jupyter ``IFrame``.

    All user-controlled string values (program name, period label, etc.)
    are HTML-escaped before insertion.

    Args:
        report: Assembled report to render.

    Returns:
        Self-contained HTML string.

    """
    h = report.header
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>Hedge Program Report &mdash; {escape(h.program_name)}</title>
<style>
{HTML_STYLE}
</style>
</head>
<body>

{render_html_body(report)}

</body>
</html>"""


def render_html_body(report: ProgramReport) -> str:
    """Render a ProgramReport's HTML markup, without the document shell.

    Everything ``render_html`` puts inside ``<body>`` — no ``<!DOCTYPE>``,
    ``<html>``, ``<head>``, or ``<style>``. Exists so a caller embedding the
    report inside a larger page (the M2.6 weekly digest, which prepends its
    own lede ahead of this content) can reuse the section markup without a
    second, nested HTML document. ``render_html`` is unchanged behaviour —
    it now just wraps this function's output in the same shell as before.

    Args:
        report: Assembled report to render.

    Returns:
        HTML markup for the report body only.

    """
    h = report.header
    c = report.cost
    p = report.protection
    mc = report.market_context
    m = report.monetization
    ic = report.ips_compliance

    # ── Pre-compute per-section fragments ──────────────────────────────
    expired_caveat_html = _expired_caveat_html(p.excluded_expired_legs)
    unpriced_cost_html = (
        f'<p class="note">{escape(_unpriced_cost_note(c.unpriced_lots))}</p>'
        if c.unpriced_lots
        else ""
    ) + _notes_html(_carry_notes(c))
    protection_left_out_html = (
        _notes_html([_section_unmeasured_note(c.unpriced_lots)])
        if c.unpriced_lots
        else ""
    )
    return_notes_html = _notes_html(_return_framing_notes(report))

    ratio_str = (
        escape(format_multiple(p.payoff_vs_premium))
        if p.payoff_vs_premium is not None
        else "&mdash;"
    )
    crash_label_html = (
        f"{format_depth(p.ips_crash_pct)} shock"
        if p.ips_crash_pct is not None
        else f"{NO_WORD} (no IPS scenario)"
    )
    target_band_html = (
        _band_text(p.convexity, of=CONVEXITY_BASIS).replace(
            chr(0x2013), "&ndash;"
        )
        if p.convexity is not None
        else "&mdash;"
    )
    accepted = dict(report.accepted_breaches)
    compliance_rows_html = "\n".join(
        f"<tr>"
        f"<td>{escape(r.metric)}</td>"
        f"<td>{escape(r.target)}</td>"
        f"<td>{escape(r.actual)}</td>"
        f"<td>{_pass_fail_html(r.passes)}"
        f"{escape(_accepted_words(r.metric, accepted))}</td>"
        f"</tr>"
        for r in ic.rows
    )
    action_html = "".join(
        f"<p><strong>"
        f"{escape(_action_lead(r, accepted)).replace('—', '&mdash;')}"
        f":</strong>"
        f" {escape(_action_text(r, accepted))}</p>"
        for r in ic.rows
        if r.action is not None
    )

    decision_html = ""
    if report.decision is not None:
        d = report.decision
        note_html = (
            f'<p class="note">withheld: market readings &mdash; '
            f"{escape(d.data_quality_note)}</p>"
            if d.data_quality_note is not None
            else ""
        )
        decision_html = f"""<h2>7. {escape(MARKET_TIMING_TITLE)}\
{escape(_stale_suffix(mc))}</h2>
<p><strong>Verdict:</strong> {escape(say(DecisionVerdict(d.verdict)))}</p>
<p><strong>Rationale:</strong> {escape(d.rationale)}</p>
<p class="note">{escape(MARKET_TIMING_SCOPE)}</p>
<p><strong>Whether and how to buy:</strong> {escape(_timing_text(d))}</p>
{note_html}"""

    return_framing_html = _return_framing_html(report.return_framing)

    mon_advisory_html = (
        ""
        if m.unavailable_reason is None
        else f"<p>Recommended advisory: {escape(m.unavailable_reason)}</p>"
    )
    if m.recommended_cumulative_sell_pct is not None:
        gain_str_h = (
            escape(
                format_pct(m.current_gain_pct, of="premium paid", signed=True)
            )
            if m.current_gain_pct is not None
            else "unknown (cost basis unavailable)"
        )
        harvest_str_h = (
            escape(format_money(m.value_to_harvest))
            if m.value_to_harvest is not None
            else "&mdash;"
        )
        sell_pct_h = escape(
            format_pct(m.recommended_cumulative_sell_pct, of="the long puts"),
        )
        mon_advisory_html = (
            "<p>Recommended advisory (not realized):</p>\n"
            "<table>\n"
            "<tr><th>Metric</th><th>Value</th></tr>\n"
            f"<tr><td>Current hedge gain (long puts only)</td>"
            f"<td>{gain_str_h}</td></tr>\n"
            f"<tr><td>Recommended cumulative sell</td>"
            f"<td>{sell_pct_h}</td></tr>\n"
            f"<tr><td>Estimated value to harvest</td>"
            f"<td>{harvest_str_h}</td></tr>\n"
            "</table>"
        )

    return f"""<h1>Part VII: Hedge Program Report</h1>
<p>
  <strong>Program:</strong> {escape(h.program_name)}\
 ({escape(h.instrument)})<br>
  <strong>Period:</strong> {escape(h.period_label)}<br>
  <strong>As of:</strong> {format_date(h.as_of)}
</p>

<h2>1. Cost</h2>
<p class="note">{escape(_priced_on(mc))}</p>
<table>
<tr><th>Metric</th><th>Value</th></tr>
<tr><td>Annual carry (net theta)</td>\
<td>{
        escape(
            _whole_book(
                format_carry_cost(c.total_theta_annual), c.unpriced_lots
            )
        )
    }</td></tr>
<tr><td>Carry cost as % of notional a year</td>\
<td>{escape(_whole_book(_carry_text(c), c.unpriced_lots))}</td></tr>
<tr><td>IPS budget</td>\
<td>&le;&#160;{escape(_budget_text(c))}</td></tr>
<tr><td>Status</td><td>{_pass_fail_html(c.within_budget)}</td></tr>
</table>
{unpriced_cost_html}

<h2>2. Protection</h2>
<p class="note">{escape(_priced_on(mc))}</p>
<table>
<tr><th>Metric</th><th>Value</th></tr>
<tr><td>{_PREMIUM_LABEL}</td>\
<td>{escape(_whole_book(_premium_text(p), c.unpriced_lots))}</td></tr>
<tr><td>IPS crash scenario</td><td>{escape(crash_label_html)}</td></tr>
<tr><td>Payoff-vs-premium multiple at crash (long puts only)</td>\
<td>{_whole_book(ratio_str, c.unpriced_lots)}</td></tr>
<tr><td>{escape(CONVEXITY_ROW_LABEL)}</td>\
<td>{escape(_convexity_text(p))}</td></tr>
<tr><td>IPS convexity target</td><td>{target_band_html}</td></tr>
<tr><td>Status</td><td>{_pass_fail_html(p.meets_target)}</td></tr>
</table>
<p class="note">The payoff-vs-premium multiple is crash payoff per dollar \
of premium paid. It is not the offset ratio (payoff per dollar of underlying \
loss offset) shown on <code>/monitor</code>. See the handbook's \
<a href="{_RATIO_DISAMBIGUATION_URL}">Ratio Disambiguation</a> page.</p>
{expired_caveat_html}
{protection_left_out_html}

{_market_context_html(mc)}

<h2>4. Return Framing</h2>
<p class="note">{escape(_priced_on(mc))}</p>
{return_framing_html}
{return_notes_html}

<h2>5. Monetization Realized</h2>
<p class="note">{escape(_priced_on(mc))}</p>
<p>Realized gains: <strong>{escape(m.realized_label)}</strong></p>
{mon_advisory_html}
<p class="note">
  Monetization is reported separately and never netted against carry\
 cost.<br>
  IPS schedule: {format_count(m.schedule_steps, "step")} defined.
</p>

<h2>6. IPS Compliance{escape(_stale_suffix(mc))}</h2>
<p class="note">{escape(_priced_on(mc))}</p>
<table>
<tr><th>Metric</th><th>Target</th><th>Actual</th><th>Status</th></tr>
{compliance_rows_html}
</table>
<p><strong>Overall: {_standing_html(ic)}</strong></p>
{action_html}
{decision_html}"""
