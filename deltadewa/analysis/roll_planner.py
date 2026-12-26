"""Per-position roll recommendations derived from roll-status verdicts.

Converts the HOLD/MONITOR/REVIEW/ROLL verdict produced by
:func:`~deltadewa.analysis.roll_status.evaluate_roll_status` into a
concrete :class:`RollAction` (ROLL_NOW, ROLL_BY, DELAY, ON_BREACH, CHECKED,
or HOLD) for each long protective put.

A leg's action is **the most urgent of what each of its three triggers
resolves to** (:func:`leg_action`), and the rationale names the trigger that
produced it, never one that merely shares the leg's verdict (#461). Before
that, a buffer-zone time REVIEW, with a rally REVIEW beside it, was handed to
the rally trigger's "no roll" sentence beside a ROLL NOW, because the two
REVIEWs compared equal.

**The convexity trigger asks for no roll of its own** (#564, #567). Crash
convexity is one reading of the whole book, so a shortfall copied onto every
leg read as several things to do, and a ROLL NOW from it hid the date a leg's
own time trigger gave. It resolves to :attr:`RollAction.ON_BREACH`: the one
thing to decide is the compliance breach. Its reading stays ``ROLL``.

Two things can stop a fired trigger from becoming a roll now, and they are
different judgements:

- :func:`gamma_theta_delay` — the `handbook
  <https://github.com/qwertytam/deltadewa-handbook>`_'s gamma/theta nuance.
  Defer a mechanical roll only when the position is outside the mandatory
  roll window, has moved nearer the money since entry, and crash convexity
  is still within the IPS target band. See that function for why the middle
  condition is load-bearing. The roll *is* warranted; it is being deferred.
- :func:`rally_review_cleared` — the handbook's Rule 2 REVIEW band is the
  one band whose action is stated as a conditional ("roll strikes up **if**
  the convexity target is no longer met"). When that condition is false, no
  roll is warranted at all. Before #408 this planner completed the
  conditional in the wrong direction and escalated every rally REVIEW
  straight to ROLL_NOW, on a condition it never evaluated, while the
  roll-status table beside it still read REVIEW.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Literal, Protocol, TypeVar

from deltadewa import constants as const
from deltadewa.analysis.breach_text import CONVEXITY_FLOOR_KEY
from deltadewa.analysis.convexity_band import (
    CONVEXITY_BASIS,
    COULD_NOT_BE_MEASURED,
    ConvexityGrade,
    matching_places,
)
from deltadewa.analysis.roll_status import (
    TRIGGER_PRECEDENCE,
    RollStatusRecord,
    RollTriggerName,
    RollVerdict,
    TriggerReason,
    driving_trigger,
    estimate_roll_up_cost,
    evaluate_roll_status,
    expired_reason,
    new_strike_for_entry_otm,
    roll_cost_gap,
    roll_target_vol,
    roll_window_opens,
    trigger_reading,
    verdict_reason,
)
from deltadewa.analysis.roll_target import (
    NO_EXPIRY_IN_RANGE,
    price_roll_target,
    roll_out_expiry,
    unmeasured_target,
)
from deltadewa.analysis.runs import roll_key
from deltadewa.analysis.strike_ladder import strike_for_delta
from deltadewa.clock import months_between
from deltadewa.constants import OptionType
from deltadewa.formatters.values import (
    edge_places,
    format_count,
    format_date,
    format_index,
    format_months,
    format_pct,
    format_pp,
    plural_phrase,
)
from deltadewa.marketdata.chain import first_trading_day, is_trading_day
from deltadewa.marketdata.releases import previous_trading_day
from deltadewa.portfolio.position import OptionPosition
from deltadewa.portfolio.vol_quote import (
    NoSurfaceError,
    UnmeasuredVolError,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date

    from deltadewa.analysis.convexity_band import ConvexityGrading
    from deltadewa.analysis.roll_target import RollTarget
    from deltadewa.ips_config import IpsConfig, IpsTriggers
    from deltadewa.portfolio.book_record import LegRecord
    from deltadewa.portfolio.core import OptionPortfolio


_logger = logging.getLogger(__name__)


class RollAction(StrEnum):
    """Recommended action for a long put position.

    Actions in increasing order of urgency are HOLD, CHECKED, ON_BREACH,
    DELAY, ROLL_BY, ROLL_NOW. :data:`_ACTION_URGENCY` is the one place that
    order is written, because a leg's action is the most urgent of what each
    of its triggers resolves to (:func:`leg_action`).

    This scale is reduced once, per leg, there. The digest picks its worst
    leg by :class:`~deltadewa.analysis.roll_status.RollVerdict` and never
    sees an action as a rank, so a ROLL_BY leg beside a ROLL leg names the
    ROLL leg (#461); it then *prints* that leg's action (9e.6).
    """

    ROLL_NOW = "ROLL_NOW"
    """A trigger has fired and immediate action is warranted."""

    ROLL_BY = "ROLL_BY"
    """A roll is due, but not yet: the leg is in Rule 1's review buffer.

    The roll window is not open (it opens at ``roll_at_months_remaining``),
    so nothing is overdue; the action is to roll **before** that date, which
    it carries (:attr:`RollPlanRecord.window_opens`) and every surface
    prints as ``ROLL BY <date>``. It replaces the ``ROLL_NOW`` this leg got
    before #461, which told an operator to act today on a leg that had
    months left and no trigger at ROLL.

    Named ``ROLL_BY``, not ``ROLL_DUE``, on purpose: ``position_aging`` already
    labels a leg *inside* the window ``ROLL DUE``, so a second ``ROLL DUE``
    for a leg outside it would put two meanings on one page.
    """

    DELAY = "DELAY"
    """A trigger fired but the gamma/theta nuance says defer the roll.

    Only reachable when the put is gaining gamma — never on a rally.
    """

    CHECKED = "CHECKED"
    """A trigger fired, its own stated condition was evaluated, and it does
    not call for a roll (#408).

    Distinct from ``HOLD``, which means nothing fired at all, and from
    ``DELAY``, which defers a roll that *is* warranted. Reached only by the
    handbook's `Rule 2 REVIEW band
    <https://qwertytam.github.io/deltadewa-handbook/0.1/part-7/rolling-rules/#rule-2-market-rally-rebalance-trigger>`_,
    the one band whose action is conditional ("roll strikes up **if** the
    convexity target is no longer met") — see :func:`rally_review_cleared`.
    """

    ON_BREACH = "ON_BREACH"
    """Only the book's convexity shortfall asks for this leg (#564, #567).

    No roll of its own: the shortfall is one decision, on the compliance
    breach, and the roll plan's target is what acting on it by rolling would
    look like. Any time or rally trigger that asks for something outranks it.
    """

    HOLD = "HOLD"
    """No trigger is active; no action needed."""


_ACTION_URGENCY: Final[dict[RollAction, int]] = {
    RollAction.HOLD: 0,
    RollAction.CHECKED: 1,
    RollAction.ON_BREACH: 2,
    RollAction.DELAY: 3,
    RollAction.ROLL_BY: 4,
    RollAction.ROLL_NOW: 5,
}


def roll_by_day(window_opens: date) -> date:
    """Return the last day a roll can be placed before the window opens.

    The window opening on a weekend or an exchange holiday names a day nothing
    trades on, so the deadline is the session before it (#522).
    """
    if is_trading_day(window_opens):
        return window_opens
    return previous_trading_day(window_opens)


@dataclass(frozen=True)
class NextRoll:
    """The roll the plan points at next: one reading, taken once.

    The headline's "days to the next roll date" and a decision's "at the next
    roll" both read this, so they cannot name two different rolls.

    Attributes:
        legs: The legs that roll together: every one whose window opens
            first (or that is due now), and any others sharing their
            structure tag.
        opens: The first day its roll window is open, or ``None`` when the
            roll is due now.
        by: The last session to roll by (:func:`roll_by_day`), or ``None``
            when the roll is due now.
        due_now: Whether a lot has expired unsettled, or a leg is at ROLL NOW.
        why: What makes it due now, or ``""``.

    """

    legs: tuple[OptionPosition, ...]
    opens: date | None
    by: date | None
    due_now: bool = False
    why: str = ""


def _rolls_with(
    record: RollStatusRecord,
    records: Sequence[RollStatusRecord],
) -> tuple[OptionPosition, ...]:
    """Return the live legs that roll as one trade with *record*'s leg."""
    key = roll_key(record.position.structure_id, record.position.position_id)
    return tuple(
        other.position
        for other in records
        if other.verdict is not RollVerdict.EXPIRED
        and roll_key(other.position.structure_id, other.position.position_id)
        == key
    )


#: The actions that carry a roll window the plan can date: ROLL BY at the day
#: the window opens, HOLD at the window it will next open. DELAY, CHECKED and
#: ROLL IF ADDING carry no date on the Roll plan, so none is read from them.
_DATED_ACTIONS: Final = frozenset({RollAction.ROLL_BY, RollAction.HOLD})


def _together(
    due: Sequence[RollStatusRecord],
    records: Sequence[RollStatusRecord],
) -> tuple[OptionPosition, ...]:
    """Return every leg that rolls with any of *due*, once each, in order."""
    legs: dict[str, OptionPosition] = {}
    for record in due:
        for leg in _rolls_with(record, records):
            legs.setdefault(leg.position_id, leg)
    return tuple(legs.values())


def find_next_roll(
    records: Sequence[RollStatusRecord],
    *,
    ips_triggers: IpsTriggers,
) -> NextRoll | None:
    """Return the next roll among the legs the plan acts on.

    One reading, which every surface that says "the next roll" shares:

    - A lot that has expired and is not settled is due now, and is named
      before a leg at ROLL NOW; each is due now.
    - Otherwise it is the day a roll window opens first, among the legs whose
      action carries a window (ROLL BY and HOLD). A leg at DELAY, CHECKED or
      ROLL IF ADDING has no date on the Roll plan, so it has none here.
    - **A tie names every leg.** All the legs whose window opens that day are
      the answer, with the legs that roll with them (a structure's tag), not
      the first one listed.

    Args:
        records: Every leg's roll status.
        ips_triggers: The IPS roll triggers.

    Returns:
        The next roll, or ``None`` when no leg has a roll date.

    """
    expired: list[RollStatusRecord] = []
    at_roll_now: list[RollStatusRecord] = []
    windows: list[tuple[date, RollStatusRecord]] = []
    for record in records:
        if record.verdict is RollVerdict.EXPIRED:
            expired.append(record)
            continue
        decided = leg_action(record, ips_triggers=ips_triggers)
        if decided is None:
            continue
        if decided.action is RollAction.ROLL_NOW:
            at_roll_now.append(record)
        elif decided.action in _DATED_ACTIONS:
            windows.append((roll_window_opens(record), record))
    if expired:
        return NextRoll(
            legs=tuple(record.position for record in expired),
            opens=None,
            by=None,
            due_now=True,
            why="a lot has expired and is not settled",
        )
    if at_roll_now:
        return NextRoll(
            legs=_together(at_roll_now, records),
            opens=None,
            by=None,
            due_now=True,
            why="a leg is at ROLL NOW",
        )
    if not windows:
        return None
    first_opens = min(opens for opens, _ in windows)
    return NextRoll(
        legs=_together(
            [record for opens, record in windows if opens == first_opens],
            records,
        ),
        opens=first_opens,
        by=roll_by_day(first_opens),
    )


#: What ``ON_BREACH`` reads as: the roll waits on a decision to add crash
#: convexity, and the word says so (#592).
ROLL_IF_ADDING: Final = "ROLL IF ADDING"


def action_label(action: RollAction, window_opens: date | None = None) -> str:
    """Return the words every surface prints for an action (#461).

    ``ROLL BY 2026-10-23`` for a dated action, :data:`ROLL_IF_ADDING` for
    ``ON_BREACH``, the plain upper-case name otherwise. The date is
    :func:`roll_by_day`, the one the action queue is due by, so a plan and
    its queue item never name two days to roll by. When the window opens on a
    day the market is closed, the label says that too (#522). One function,
    so the roll plan, ``/monitor``, the roll status table and the digest
    cannot word the same action, or its date, differently.
    """
    if action is RollAction.ROLL_BY and window_opens is not None:
        due = roll_by_day(window_opens)
        if due == window_opens:
            return f"ROLL BY {format_date(due)}"
        return (
            f"ROLL BY {format_date(due)}; the window opens "
            f"{format_date(window_opens)}, a closed day"
        )
    if action is RollAction.ON_BREACH:
        return ROLL_IF_ADDING
    return action.value.replace("_", " ")


def action_lines(label: str) -> str:
    """Return a roll action's *label* as a badge shows it.

    The words are the plan's own and unchanged. The one two-part form, for a
    roll window that opens on a closed day (#522), is put on two lines: the
    action styles keep line breaks and add none, so a date is never split.

    Args:
        label: From :func:`action_label`.

    Returns:
        *label*, with a line break between its two parts when it has two.

    """
    return label.replace("; ", ";\n")


def window_dates(window_opens: date) -> str:
    """Return when the roll window opens, as a reader can act on it.

    The date alone on a trading day. Otherwise ``window opens <date>; first
    trading day <date>``. The time trigger's own edge does not move (#470):
    the first date is when it reads ROLL, the second the first day the open
    window can be traded.

    Args:
        window_opens: The date the time trigger first reads ROLL.

    Returns:
        The words, with no trailing full stop.

    """
    if is_trading_day(window_opens):
        return f"window opens {format_date(window_opens)}"
    return (
        f"window opens {format_date(window_opens)}; first trading day "
        f"{format_date(first_trading_day(window_opens))}"
    )


ROLL_NOW_LABEL: Final[str] = action_label(RollAction.ROLL_NOW)
"""The words a leg at ROLL NOW prints, and the string a snapshot stores (#472).

Named once so the digest's headline and its week counter compare against the
label the plan prints rather than a second hand-typed copy of it.
"""


@dataclass(frozen=True)
class LegAction:
    """One leg's decided action (#461), before a target strike or cost.

    Pure in the leg's roll status and the IPS triggers, so a surface that
    shows a leg's verdict (``/monitor``, the roll status table, the digest)
    can show the plan's action and date by asking here, not by building the
    whole roll plan, and cannot word them differently.

    Attributes:
        action: What to do.
        rationale: Why, naming the trigger that decided it.
        driver: That trigger, or ``None`` for ``HOLD``.
        window_opens: For ``ROLL_BY`` only: the date to roll before.
        forecast_by: For ``HOLD`` only: the day the roll would be due by
            when its window opens, the date the headline's countdown, the
            queue's "at the next roll" and the digest already say (#656).

    """

    action: RollAction
    rationale: str
    driver: RollTriggerName | None
    window_opens: date | None
    forecast_by: date | None = None

    @property
    def label(self) -> str:
        """The action as every surface prints it."""
        return action_label(self.action, self.window_opens)


@dataclass(frozen=True)
class RollPlanRecord:
    """Roll plan for one long protective put position.

    Attributes:
        position: The OptionPosition being evaluated.
        verdict: Raw HOLD/MONITOR/REVIEW/ROLL from
            :func:`~deltadewa.analysis.roll_status.evaluate_roll_status`.
        action: Recommended action after applying the gamma/theta delay
            nuance, or ``None`` for a leg this planner declines to make a
            recommendation for (#333). ``None`` rather than a fifth
            ``RollAction`` member: inventing one would imply a
            recommendation this function is explicitly not making.
        excluded_reason: Why there is no recommendation, when ``action`` is
            ``None`` — a short leg that rolls with its structure, a
            non-put, an expired leg. Never silent: before #333 these legs
            were dropped from the plan entirely, so an operator reading
            ``/design``'s roll plan saw only the long puts with nothing
            saying the rest had been considered and skipped.
        structure_id: The structure this leg belongs to, or ``None`` for a
            standalone leg. Legs sharing a value roll as one unit and share
            a netted ``roll_up_cost``.
        target_basis: Strike-selection method used —
            ``"entry_otm"`` or ``"delta"``.
        target_strike: Proposed new strike for the rolled position.
            ``None`` when ``entry_spot`` is unknown (entry_otm basis)
            or when the delta solve falls outside the solvable range.
        roll_up_cost: Cash cost to roll in dollars (positive = debit).
            For a multi-leg structure this is the **netted** cost of moving
            every leg, repeated on each of its rows — rolling the long leg
            alone is not a trade anyone would place, and pricing it that
            way understated the cost by omitting the short leg's re-sale
            credit (#333). ``None`` when *target_strike* is ``None``.
        convexity_now_pct: Portfolio crash convexity at the IPS crash
            scenario: the hedge's gain alone as % of book notional (#432).
            It excludes the underlying's loss, so it is not a "net" figure.
        convexity: The referee's grading of *convexity_now_pct* against the
            IPS target band (#434) — the one grade the roll status table, the
            compliance strip and this plan all read.
        meets_convexity_target: Derived from *convexity*: ``True`` when the
            reading lies within the band, ``None`` when it was unmeasured.
        gamma: Per-contract gamma of the current position
            (option gamma x contract_size).
        theta: Per-contract theta of the current position in $/day
            (negative for a long put).
        rationale: One-sentence summary of the recommendation.
        driver: The trigger that produced *action* (#461), or ``None`` for
            HOLD and for a leg with no recommendation.
        window_opens: For ``ROLL_BY`` only: the date the roll window opens,
            which is the date to roll before.
        roll_cost_gap: Why a roll cost that was wanted is unmeasured, else
            ``None``.
        leg_target_strike: The strike this leg itself would move to, keeping
            its structure's geometry (:func:`structure_target_strikes`), for
            every leg of a structure whose long put is planned; ``None``
            otherwise. The anchor's equals :attr:`target_strike`.
        forecast_by: For ``HOLD`` only, when to roll by once its window
            opens: a forecast, not an instruction (#656).
        own_trigger_fired: Whether the leg's time or rally trigger reads
            REVIEW or ROLL (:func:`own_trigger`).
        time_target: What the structure rolls to when its time trigger reads
            REVIEW or ROLL: a later expiry (#585), the same on every one of
            its legs. :attr:`target_strike` and :attr:`leg_target_strike` are
            then its strikes and :attr:`roll_up_cost` is ``None``, since a
            re-strike at the held expiry would not answer the trigger.
            ``None`` when the roll keeps its expiry.
        structure_note: What the structure's figures leave out (#570): an
            expired leg, which has to be settled first.

    """

    position: OptionPosition
    verdict: RollVerdict
    action: RollAction | None
    excluded_reason: str | None
    structure_id: str | None
    target_basis: str
    target_strike: float | None
    roll_up_cost: float | None
    convexity_now_pct: float | None
    convexity: ConvexityGrading
    gamma: float
    theta: float
    rationale: str
    structure_legs: int
    driver: RollTriggerName | None = None
    window_opens: date | None = None
    forecast_by: date | None = None
    roll_cost_gap: str | None = None
    leg_target_strike: float | None = None
    own_trigger_fired: bool = False
    time_target: RollTarget | None = None
    structure_note: str | None = None

    @property
    def meets_convexity_target(self) -> bool | None:
        """Derived from the grading; ``None`` when unmeasured."""
        return self.convexity.meets

    @property
    def action_label(self) -> str | None:
        """The action as every surface prints it; ``None`` if excluded."""
        if self.action is None:
            return None
        return action_label(self.action, self.window_opens)


def gamma_theta_delay(
    *,
    months_to_maturity: float,
    convexity: ConvexityGrading,
    drift_pct: float | None,
    ips_triggers: IpsTriggers,
) -> bool:
    """Return True when the gamma/theta nuance says to defer the roll.

    The handbook (`"Rule 1 — Time-Based Roll"
    <https://qwertytam.github.io/deltadewa-handbook/0.1/part-7/rolling-rules/#rule-1-time-based-roll>`_,
    the gamma/theta trade-off note) sanctions deferring a roll on three
    conditions, all required:

    1. the time trigger is not yet urgent — the position has not
       entered the mandatory roll window
       (``months_to_maturity > roll_at_months_remaining``);
    2. **the put has moved meaningfully nearer to the money**
       (``drift_pct < 0``) — this is the whole basis for the deferral,
       because a put drifting toward the strike is accumulating
       favourable gamma that a mechanical roll would throw away;
    3. the key check — crash convexity at current spot still meets the
       IPS target band (the referee's ``WITHIN``, inclusive at both edges;
       an unmeasured reading is not "still met").

    Condition 2 is not optional garnish. Without it the deferral also
    catches the *opposite* case: a put pushed further OTM by a market
    rally, whose delta has collapsed and which is accumulating no gamma
    at all. That is the handbook's `"Rule 2 — Market Rally Rebalance
    Trigger"
    <https://qwertytam.github.io/deltadewa-handbook/0.1/part-7/rolling-rules/#rule-2-market-rally-rebalance-trigger>`_,
    where the sanctioned action is to roll up, not to wait.
    Deferring there would recommend inaction on a live rally trigger
    while citing a gamma position that does not exist.

    Both rule links above are pinned to handbook version 0.1. The three
    conditions and the deferral they sanction are read off those two rules as
    written — including which action each one calls for — so the citations
    have to keep resolving to the text this logic was derived from rather than
    to whatever the rules say later. Drop the ``/0.1/`` segment for the
    current rules.

    This is the same three-part test
    :func:`~deltadewa.analysis.roll_status.evaluate_roll_status` applies
    when it suppresses a drift-only ROLL to MONITOR; the two layers
    state one policy, deliberately.

    Args:
        months_to_maturity: Calendar months remaining to expiry.
        convexity: The referee's grading of the book's crash convexity
            (:func:`~deltadewa.analysis.convexity_band.grade_convexity`).
        drift_pct: Signed change in %OTM since entry (see
            :class:`~deltadewa.analysis.roll_status.MoneynessDrift`) —
            negative means the option has moved nearer the money.
            ``None`` when the position has no recorded ``entry_spot``,
            which cannot support a deferral: the gamma story is
            unverifiable, so the roll stands.
        ips_triggers: IPS trigger thresholds (supplies
            ``roll_at_months_remaining``).

    Returns:
        ``True`` only when all three conditions hold and the roll should
        be deferred; ``False`` when the roll window has been breached,
        convexity is outside the target band, or the option has not
        moved nearer the money.

    """
    not_in_roll_window = (
        months_to_maturity > ips_triggers.roll_at_months_remaining
    )
    in_target_band = convexity.grade is ConvexityGrade.WITHIN
    nearer_the_money = drift_pct is not None and drift_pct < 0
    return not_in_roll_window and in_target_band and nearer_the_money


def rally_review_cleared(record: RollStatusRecord) -> bool:
    """Return True when a rally REVIEW's own condition says "no roll" (#408).

    The handbook's `Rule 2 — Market Rally Rebalance Trigger
    <https://qwertytam.github.io/deltadewa-handbook/0.1/part-7/rolling-rules/#rule-2-market-rally-rebalance-trigger>`_
    states four bands, and only the REVIEW band's action is *conditional*:
    "Review trigger — roll strikes up **if** the convexity target is no
    longer met." Every other band prescribes outright.

    Until this function existed the planner completed that conditional in
    the wrong direction. ``build_roll_plan`` treated REVIEW and ROLL alike
    as "actionable", and :func:`gamma_theta_delay` — the only
    verdict-softening path — requires the put to have moved *nearer* the
    money, which a rally can never satisfy. So a rally REVIEW had no route
    to anything but ``ROLL_NOW``: the plan said act today, on a condition
    it never evaluated, while the roll-status table beside it still said
    REVIEW.

    Both conditions are about the **rally trigger**, and only it:

    1. the rally trigger is at REVIEW — ACTION and URGENT both grade ROLL,
       are unconditional in every band that produces them, and keep
       escalating;
    2. ``record.convexity`` is ``WITHIN`` — the condition itself, read off
       the one grading the referee
       (:func:`~deltadewa.analysis.convexity_band.grade_convexity`) resolved
       for the whole book, never recomputed here.

    It used to carry two more: that the leg's *verdict* was REVIEW, and that
    the **time** trigger was not also at REVIEW. Both existed because a leg's
    action was decided from its single worst verdict, so one trigger's
    answer could swallow another's. Since #461 each trigger resolves on its
    own and :func:`leg_action` takes the most urgent, so a time REVIEW is
    answered by Rule 1 (``ROLL_BY``) and cannot be hidden behind this
    function, nor does it need to hold this one off.

    Args:
        record: One leg's roll status, from
            :func:`~deltadewa.analysis.roll_status.evaluate_roll_status`.

    Returns:
        ``True`` when the rally trigger is at REVIEW and the convexity
        target is still met, so Rule 2 asks for no roll —
        :attr:`RollAction.CHECKED` for that trigger. ``False`` otherwise,
        including every case where the rally is at or past the ACTION band
        and every case where convexity is not in band or was not measured.

    """
    return (
        record.rally_trigger.verdict is RollVerdict.REVIEW
        and record.convexity.grade is ConvexityGrade.WITHIN
    )


def rally_review_unchecked(record: RollStatusRecord) -> bool:
    """Return True when a rally REVIEW's condition could not be checked (#471).

    The REVIEW band says "roll strikes up if the convexity target is no
    longer met". With crash convexity **unmeasured** the condition has no
    answer: it cannot be shown met (so it is not CHECKED, which asserts it
    was checked and holds) and it cannot be shown failed (so it is not ROLL
    NOW). The decided reading (#471) is "unmeasured, not breaching" applied
    consistently: **no roll action from this trigger**, and the leg's other
    triggers still decide.

    This is only reachable on a book with no underlying: crash convexity is
    ``None`` exactly when the protected book is zero, and roll status grades
    at the IPS depth, so the referee's other UNMEASURED cause (a row at a
    different depth, #431) cannot reach this path.
    """
    return (
        record.rally_trigger.verdict is RollVerdict.REVIEW
        and record.convexity.grade is ConvexityGrade.UNMEASURED
    )


def rally_review_over(record: RollStatusRecord) -> bool:
    """Return True when a rally REVIEW meets a book over its convexity band.

    The REVIEW band says "roll strikes up if the convexity target is no
    longer met". Over the ceiling the target is not short, so the condition
    is false and Rule 2 asks for no roll (5.0.0). Being over is a compliance
    breach, which the action queue asks about on its own. This is not
    :func:`rally_review_cleared`, whose CHECKED says the target is met within
    its band, and not :func:`rally_review_unchecked`, whose words say the
    reading could not be taken.
    """
    return (
        record.rally_trigger.verdict is RollVerdict.REVIEW
        and record.convexity.grade is ConvexityGrade.ABOVE
    )


def _unchecked_rationale(record: RollStatusRecord) -> str:
    """Say a fired trigger gave no action because it could not be checked.

    Quotes the rally trigger's own reason, like :func:`_checked_rationale`,
    so the sentence is worded once (``roll_status._convexity_recheck``) and
    the roll plan, the status table, ``/monitor`` and the digest read the
    same words.
    """
    return f"Rally trigger: {_sentence(record.rally_trigger.reason)}"


def _unchecked_note(record: RollStatusRecord) -> str:
    """Return the sentence for a leg whose other trigger decided its action."""
    if rally_review_over(record):
        return (
            "The rally trigger also asks for a review; crash convexity is above"
            " its band, which asks no roll up, so it adds no roll action."
        )
    return (
        "The rally trigger also asks for a review; its condition could not be"
        f" checked because crash convexity {COULD_NOT_BE_MEASURED}, so it"
        " adds no roll action."
    )


def _checked_rationale(record: RollStatusRecord) -> str:
    """State the recomputation that turned a fired trigger into no action.

    ``CHECKED`` is a recommendation to *not* act on a live trigger, so —
    exactly like :func:`_delay_rationale` — it has to arrive with its
    justification attached or it reads as the tool losing the signal. The
    rally trigger's own reason already carries the resolved conditional
    (``roll_status._convexity_recheck``), so this quotes it rather than
    wording the recomputation a second time and risking the two drifting.
    """
    return (
        "Checked: no roll needed. A rally triggered a check; the protection"
        " target is still met."
        f" Rally trigger: {record.rally_trigger.reason}"
        " Revisit if convexity leaves the band or the rally reaches the"
        " action band."
    )


def _delay_rationale(
    record: RollStatusRecord,
    *,
    months_to_maturity: float,
    ips_triggers: IpsTriggers,
) -> str:
    """Spell out all three conditions that earned a DELAY.

    A bare "DELAY" on a fired trigger reads as the tool ignoring a live
    signal, so name each leg of :func:`gamma_theta_delay`'s test against
    the IPS value it was measured on. Every threshold quoted here comes
    from *ips_triggers* and the record's convexity grading — none is a
    literal.
    """
    drift = record.moneyness.drift_pct
    nearer_pct = abs(drift) if drift is not None else 0.0
    nearer = format_pp(
        nearer_pct,
        of="OTM",
        places=matching_places(nearer_pct, lambda value: value > 0.0),
        signed=False,
    )
    window = ips_triggers.roll_at_months_remaining
    months = format_months(
        round(
            months_to_maturity,
            matching_places(months_to_maturity, lambda value: value > window),
        ),
    )
    return (
        f"Roll warranted ({record.time_trigger.verdict.value}) but deferring:"
        f" the put has moved {nearer} nearer the money"
        " since entry, so it is gaining gamma;"
        f" {months} to expiry is still outside the"
        f" roll window of {format_months(window)};"
        " and crash convexity"
        f" {record.convexity.display(of=CONVEXITY_BASIS)} is inside the"
        f" {record.convexity.band_display(of=None, sep='-')} IPS target band."
        " Revisit when any of the three stops holding."
    )


@dataclass(frozen=True)
class RollStructure:
    """The legs that roll together, and what moving them costs (#333).

    A spread is one trade. Rolling the long leg while leaving the short leg
    behind is not a trade anyone would actually do, and pricing it that way
    understated the cost — in the *conservative* direction, since the credit
    from re-selling the short leg was simply missing.

    An outright long put is a structure of one, so the single-leg case is
    unchanged by construction rather than by a special case.

    Attributes:
        structure_id: The tag these legs share, or ``None`` for a leg that
            stands alone.
        legs: The member positions, in portfolio order.
        unpriced: Held lots of this structure nothing prices. They are not
            in the priced book, so a sum over :attr:`legs` is not the whole
            structure's (#570).

    """

    structure_id: str | None
    legs: tuple[OptionPosition, ...]
    unpriced: tuple[LegRecord, ...] = ()

    @property
    def is_spread(self) -> bool:
        """Whether this structure holds more than one leg."""
        return len(self.legs) > 1

    @property
    def anchor(self) -> OptionPosition | None:
        """The long put the roll is planned around, if there is one.

        The structure's geometry is restated relative to this leg: it is
        the protective leg, the one whose moneyness the roll targets. A
        structure with no long put (a naked short call, say) has no anchor
        and yields no recommendation.
        """
        for leg in self.legs:
            if _is_long_put(leg):
                return leg
        return None


class _Tagged(Protocol):
    """Anything that carries a structure tag: a priced leg or a saved lot."""

    @property
    def structure_id(self) -> str | None: ...


_T = TypeVar("_T", bound=_Tagged)


def group_by_structure(lots: Sequence[_T]) -> list[list[_T]]:
    """Group *lots* by their structure tag, in first-appearance order.

    Lots sharing a ``structure_id`` group together; a lot with
    ``structure_id=None`` is a group of its own. Grouping is by the explicit
    tag only — never inferred from maturity/type/sign, which mispairs a book
    that legs in separately or holds overlapping spreads on one expiry.
    """
    # Keyed by the tag for a grouped lot, and by a per-lot sentinel for a
    # standalone one, so insertion order alone gives first-appearance order
    # without a second bookkeeping pass.
    grouped: dict[object, list[_T]] = {}
    for lot in lots:
        tag = lot.structure_id
        key: object = tag if tag is not None else object()
        grouped.setdefault(key, []).append(lot)
    return list(grouped.values())


def group_into_structures(
    positions: Sequence[OptionPosition],
) -> tuple[RollStructure, ...]:
    """Group *positions* into the structures they trade as (#333).

    The grouping rule is :func:`group_by_structure`'s.

    Args:
        positions: The book's legs, in portfolio order.

    Returns:
        One :class:`RollStructure` per structure, in first-appearance
        order, with each structure's legs in portfolio order.

    """
    return tuple(
        RollStructure(
            structure_id=legs[0].structure_id,
            legs=tuple(legs),
        )
        for legs in group_by_structure(positions)
    )


def leg_name(
    quantity: float,
    option_type: OptionType,
    strike: float,
    expiry: date,
) -> str:
    """Name a leg as the plan and the queue do: side, type, strike, expiry."""
    side = "short" if quantity < 0 else "long"
    return (
        f"{side} {option_type.value} {format_index(strike)} "
        f"{format_date(expiry)}"
    )


def _named(lots: Sequence[OptionPosition] | Sequence[LegRecord]) -> str:
    return ", ".join(
        leg_name(
            lot.quantity,
            lot.option.option_type,
            lot.option.strike_price,
            lot.option.maturity_date,
        )
        if isinstance(lot, OptionPosition)
        else leg_name(
            lot.quantity,
            lot.option_type,
            lot.strike_price,
            lot.maturity_date,
        )
        for lot in lots
    )


def _not_priced(lots: Sequence[LegRecord]) -> str:
    """Say which lots of a structure nothing prices."""
    verb = plural_phrase(len(lots), "is", "are")
    return f"the {_named(lots)} of this structure {verb} not priced"


def _settle_first(lots: Sequence[OptionPosition]) -> str:
    """Say which expired lots no figure of the roll includes."""
    verb = plural_phrase(len(lots), "is", "are")
    them = plural_phrase(len(lots), "it", "them")
    return (
        f"The expired {_named(lots)} {verb} not in these figures: settle "
        f"{them} first."
    )


def structure_target_strikes(
    structure: RollStructure,
    anchor_target_strike: float,
) -> dict[str, float]:
    """Target strike per leg, preserving the structure's geometry (#333).

    Every leg moves by the same *ratio* the anchor moves by, so a spread
    that was 5% wide stays 5% wide at the new anchor. Constant percentage
    width, not constant points: a points-width spread narrows in relative
    terms as spot rises, which is the opposite of what a re-struck tail
    hedge is for.

    Args:
        structure: The structure being rolled.
        anchor_target_strike: The new strike for
            :attr:`RollStructure.anchor`.

    Returns:
        ``{position_id: target_strike}`` for every leg. Empty when the
        structure has no anchor.

    """
    anchor = structure.anchor
    if anchor is None or anchor.option.strike_price == 0:
        return {}
    ratio = anchor_target_strike / anchor.option.strike_price
    return {
        leg.position_id: leg.option.strike_price * ratio
        for leg in structure.legs
    }


def net_structure_roll_cost(
    structure: RollStructure,
    target_strikes: dict[str, float],
    *,
    portfolio: OptionPortfolio,
) -> float | None:
    """Net cash cost of rolling every leg of *structure* together (#333).

    A straight sum over the legs, with **no sign special-casing**:
    :func:`~deltadewa.analysis.roll_status.estimate_roll_up_cost` multiplies
    by ``quantity * contract_size``, and quantity is negative on a short
    leg, so the credit from re-selling it arrives with the right sign
    already. A test pins ``structure_cost == long_cost + short_cost`` with
    the short term negative, because "sum the legs" is only obviously
    correct once someone has checked it.

    Args:
        structure: The structure being rolled.
        target_strikes: Per-leg targets from
            :func:`structure_target_strikes`.
        portfolio: The book, whose candidate surface prices each new
            strike (9b, D3).

    Returns:
        Net dollar cost (positive = debit), or ``None`` when any leg has no
        target — a partially-priced roll is not a number worth showing.

    Raises:
        UnmeasuredVolError: The chain cannot price one leg's new strike, so
            the net cost is unmeasured.

    """
    total = 0.0
    for leg in structure.legs:
        target = target_strikes.get(leg.position_id)
        if target is None:
            return None
        vol = roll_target_vol(portfolio, leg, target)
        total += estimate_roll_up_cost(leg, target, vol)
    return total


def build_roll_plan(
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    *,
    target_basis: Literal["entry_otm", "delta"] = "entry_otm",
    target_delta: float | None = None,
) -> list[RollPlanRecord]:
    """Build a roll recommendation for every position in the book.

    Calls
    :func:`~deltadewa.analysis.roll_status.evaluate_roll_status` once
    to obtain verdicts, groups the book into the structures its legs
    actually trade as (:func:`group_into_structures`), then for each
    structure with a long protective put:

    1. Selects a target strike via *target_basis*.
    2. Prices the roll via
       :func:`~deltadewa.analysis.roll_status.estimate_roll_up_cost`.
    3. Decides the leg's :class:`RollAction` with :func:`leg_action`: each
       trigger resolves on its own (Rule 2's REVIEW band through
       :func:`rally_review_cleared`, Rule 1's buffer through
       :func:`gamma_theta_delay`) and the most urgent wins, named in the
       rationale. A buffer-zone REVIEW is ``ROLL_BY`` its window-open date.

    A spread rolls as a unit: the anchor long put's target sets the
    structure's new geometry, every leg moves by the same ratio so a 5%-wide
    spread stays 5% wide, and ``roll_up_cost`` nets all of them (#333).

    Legs that get no recommendation — short legs, non-puts, expired legs —
    are still **returned**, with ``action=None`` and an ``excluded_reason``.
    Before #333 they were silently dropped, so ``/design``'s roll plan
    showed only long puts with nothing saying the rest had been considered.

    Positions with no ``entry_spot`` recorded yield
    ``target_strike=None`` and ``roll_up_cost=None`` when
    *target_basis* is ``"entry_otm"``; no exception is raised.

    Args:
        portfolio: Live portfolio to evaluate.
        ips_config: Hedge program policy (triggers, convexity targets).
        target_basis: How to select the target strike.
            ``"entry_otm"`` restores entry OTM% at current spot.
            ``"delta"`` uses *target_delta*.
        target_delta: Required when *target_basis* is ``"delta"`` —
            desired put-delta magnitude (e.g. ``0.10`` for a 10-delta
            put).  Ignored for ``"entry_otm"``.

    Returns:
        One :class:`RollPlanRecord` per position in
        ``portfolio.positions`` order — never a subset. Empty only for an
        empty book.

    """
    status_records = evaluate_roll_status(portfolio, ips_config)
    by_position = {r.position.position_id: r for r in status_records}
    structures = [
        replace(
            structure,
            unpriced=tuple(
                lot
                for lot in portfolio.unpriced_legs
                if structure.structure_id is not None
                and lot.structure_id == structure.structure_id
            ),
        )
        for structure in group_into_structures(portfolio.positions)
    ]

    plans: dict[str, RollPlanRecord] = {}
    for structure in structures:
        plans.update(
            _plan_structure(
                structure,
                by_position=by_position,
                portfolio=portfolio,
                ips_config=ips_config,
                target_basis=target_basis,
                target_delta=target_delta,
            ),
        )

    # Portfolio order, not structure order: the plan is read beside the roll
    # status table, which is in portfolio order.
    return [
        plans[position.position_id]
        for position in portfolio.positions
        if position.position_id in plans
    ]


def time_targets(
    records: Sequence[RollPlanRecord],
) -> dict[str, RollTarget]:
    """Return each time roll's target, keyed as the action queue keys it.

    Read off a built plan, so the queue and the digest say the Roll plan's
    own figures and work none out again.
    """
    return {
        roll_key(
            record.structure_id,
            record.position.position_id,
        ): record.time_target
        for record in records
        if record.time_target is not None
    }


def rolling_leg_count(live: RollStructure) -> int:
    """Count the legs of a structure that roll together (#635).

    Live legs the chain prices and live legs it does not: an unpriced leg
    still rolls with its tag, though it has no row of its own on the plan.
    Expired legs are not here (they settle). The one count the plan's
    reasoning and its group header both read.
    """
    return len(live.legs) + len(live.unpriced)


def _excluded(
    record: RollStatusRecord,
    structure: RollStructure,
    reason: str,
    *,
    rolling_legs: int,
) -> RollPlanRecord:
    """Build a record for a leg this planner declines to recommend on.

    ``convexity`` is still read off the record rather than hardcoded
    "not met" (#408). It is a **book**-level fact, like the
    ``convexity_now_pct`` beside it — a leg getting no roll recommendation
    does not make the book's convexity target unmet, and a field saying
    otherwise is a wrong number waiting for its first reader.
    """
    return RollPlanRecord(
        position=record.position,
        verdict=record.verdict,
        action=None,
        excluded_reason=reason,
        structure_id=structure.structure_id,
        target_basis="",
        target_strike=None,
        roll_up_cost=None,
        convexity_now_pct=record.crash_convexity_pct,
        convexity=record.convexity,
        gamma=record.position.option.gamma() * record.position.contract_size,
        theta=record.position.option.theta() * record.position.contract_size,
        rationale=reason,
        structure_legs=rolling_legs,
        own_trigger_fired=own_trigger(record) is not None,
    )


def own_trigger(record: RollStatusRecord) -> TriggerReason | None:
    """Return the leg's own trigger that asks something, ROLL before REVIEW.

    Its time and rally triggers. The convexity trigger is the book's one
    reading, copied onto every leg, and is queued once, as the breach (#564).
    """
    own = (record.time_trigger, record.rally_trigger)
    for verdict in (RollVerdict.ROLL, RollVerdict.REVIEW):
        for reading in own:
            if reading.verdict is verdict:
                return reading
    return None


def _without_expired(
    structure: RollStructure,
    by_position: Mapping[str, RollStatusRecord],
) -> tuple[RollStructure, tuple[OptionPosition, ...]]:
    """Split a structure into what is left to roll and what has expired."""
    expired = tuple(
        leg
        for leg in structure.legs
        if by_position[leg.position_id].verdict is RollVerdict.EXPIRED
    )
    gone = {leg.position_id for leg in expired}
    live = replace(
        structure,
        legs=tuple(
            leg for leg in structure.legs if leg.position_id not in gone
        ),
    )
    return live, expired


def _exclusion_reason(
    position: OptionPosition,
    record: RollStatusRecord,
    structure: RollStructure,
    *,
    expired: Sequence[OptionPosition],
) -> str | None:
    """Why *position* gets no recommendation, or ``None`` if it does.

    Ordered most-specific first: an expired short call is reported as
    expired, not as a short leg, because expiry is the fact that actually
    settles what to do with it. *structure* is what is left of the tag once
    its *expired* legs are out (:func:`_without_expired`).
    """
    if record.verdict is RollVerdict.EXPIRED:
        return expired_reason(position, record.days_to_maturity)
    if structure.anchor is None and any(
        lot.option_type == OptionType.PUT and lot.quantity > 0
        for lot in structure.unpriced
    ):
        return f"no roll recommendation: {_not_priced(structure.unpriced)}"
    if structure.anchor is None and any(
        leg.option.option_type == OptionType.PUT and leg.quantity > 0
        for leg in expired
    ):
        return (
            "no roll recommendation: the long put of this structure has "
            "expired and is not settled"
        )
    # Only a long put anchors a structure: without one nothing is netted.
    anchored = structure.is_spread and structure.anchor is not None
    if position.option.option_type != OptionType.PUT:
        return (
            "not a protective put — rolls with its structure"
            if anchored
            else "not a protective put; no roll recommendation"
        )
    if position.quantity <= 0:
        if anchored:
            if structure.unpriced:
                return (
                    "short leg — rolls with its structure; no netted cost, "
                    f"{_not_priced(structure.unpriced)}"
                )
            return (
                "short leg — rolls with its structure, priced in the "
                "structure's netted cost"
            )
        return (
            "its structure has no long put; no roll recommendation or cost"
            if structure.is_spread
            else "short put — no standalone roll recommendation"
        )
    return None


#: The verdicts a reader takes as "do something with this leg".
_READS_AS_AN_INSTRUCTION: Final = (RollVerdict.REVIEW, RollVerdict.ROLL)


def unplanned_note(
    record: RollStatusRecord,
    records: Sequence[RollStatusRecord],
) -> str | None:
    """Why the plan has nothing for a leg graded ROLL or REVIEW (#495).

    A short put, or a call, can be graded by its triggers and still get no
    recommendation (#333). Beside such a badge every surface prints this, the
    plan's own excluded reason, so the verdict is not read as an instruction.

    Args:
        record: The leg.
        records: Every leg's status, which says what structure it is in.

    Returns:
        The plan's words, or ``None`` for a leg the plan does recommend on, a
        verdict that asks nothing, or an expired leg (which says so itself).

    """
    if record.verdict not in _READS_AS_AN_INSTRUCTION:
        return None
    (structure,) = [
        s
        for s in group_into_structures([r.position for r in records])
        if any(leg is record.position for leg in s.legs)
    ]
    live, expired = _without_expired(
        structure,
        {r.position.position_id: r for r in records},
    )
    reason = _exclusion_reason(
        record.position,
        record,
        live,
        expired=expired,
    )
    return None if reason is None else f"Roll plan: {reason}."


def leg_reason(
    record: RollStatusRecord,
    *,
    ips_triggers: IpsTriggers,
) -> str:
    """Return the reason to print beside a leg's verdict and its action.

    Normally the verdict's own reason (:func:`verdict_reason`). The verdict
    and the action each name a trigger, and they can differ: a leg whose time
    trigger and rally trigger are both at REVIEW is graded REVIEW on the time
    trigger (first in precedence), but with convexity above the band the
    rally trigger's own condition fails and the action is ROLL NOW, decided by
    the rally. Printing the time trigger's reason beside ROLL NOW would answer
    "why is it ROLL NOW?" with a sentence about the review buffer, so where
    the two differ the action's trigger is the one quoted (#461). The roll
    status table still shows all three readings.
    """
    decided = leg_action(record, ips_triggers=ips_triggers)
    if decided is not None and decided.action is RollAction.ON_BREACH:
        return (
            f"{_sentence(trigger_reading(record, 'convexity').reason)} No roll"
            " of its own: decided once, on the compliance breach"
        )
    if (
        decided is not None
        and decided.driver is not None
        and decided.driver != driving_trigger(record)
    ):
        return trigger_reading(record, decided.driver).reason
    return verdict_reason(record)


def leg_action_rank(
    record: RollStatusRecord,
    *,
    ips_triggers: IpsTriggers,
) -> int:
    """Return how urgent a leg's action is on the action scale, ``-1`` if none.

    For a caller that has to choose among legs already tied at one verdict
    (the digest's worst leg), so it can prefer the leg whose action is most
    urgent without owning a copy of the scale (#461).
    """
    decided = leg_action(record, ips_triggers=ips_triggers)
    return -1 if decided is None else _ACTION_URGENCY[decided.action]


def leg_action_label(
    record: RollStatusRecord,
    *,
    ips_triggers: IpsTriggers,
) -> str | None:
    """Return the action to print beside a leg's verdict, or ``None`` (#461).

    What ``/monitor``, the roll status table and the digest call, so each
    shows the plan's own words and date for a leg without building the plan.
    ``None`` for a leg the planner makes no recommendation for, and for
    ``HOLD``: a leg with no active trigger already reads HOLD or MONITOR in
    its verdict, and "HOLD" beside it would say the same thing twice.
    """
    decided = leg_action(record, ips_triggers=ips_triggers)
    if decided is None or decided.action is RollAction.HOLD:
        return None
    return decided.label


def _is_long_put(position: OptionPosition) -> bool:
    """Whether the planner makes a recommendation for this leg at all."""
    return (
        position.option.option_type == OptionType.PUT and position.quantity > 0
    )


def _sentence(reason: str) -> str:
    """End *reason* with a full stop unless it already has one."""
    return reason if reason.endswith(".") else f"{reason}."


def _capitalised(text: str) -> str:
    """Return *text* with its first letter upper-cased, the rest as is."""
    return text[:1].upper() + text[1:]


def _roll_by_rationale(record: RollStatusRecord) -> str:
    """State the rule and the date for a leg in Rule 1's review buffer."""
    opens = roll_window_opens(record)
    by = (
        f"Roll by {format_date(opens)}, when the window opens."
        if is_trading_day(opens)
        else f"{_capitalised(window_dates(opens))}."
    )
    return f"Time trigger: {_sentence(record.time_trigger.reason)} {by}"


def _before_first_trading_day(record: RollStatusRecord) -> bool:
    """Whether the roll window is open but has not yet had a trading day.

    The record's own day: its maturity less its day count, which
    :func:`~deltadewa.clock.days_between` counted in calendar dates.
    """
    maturity = record.position.option.maturity_date.date()
    today = maturity - timedelta(days=record.days_to_maturity)
    return today < first_trading_day(roll_window_opens(record))


# One resolution per trigger: the action that trigger asks for, and why.
_Resolution = tuple[RollAction, str]


def _resolve_time(
    record: RollStatusRecord,
    ips_triggers: IpsTriggers,
) -> _Resolution | None:
    """Rule 1: inside the window is ROLL_NOW; in the buffer it is a date.

    A buffer-zone REVIEW is a roll that is *due*, not *overdue*: ROLL_BY with
    the date the window opens, unless :func:`gamma_theta_delay` defers it.
    """
    verdict = record.time_trigger.verdict
    if verdict is RollVerdict.ROLL:
        if _before_first_trading_day(record):
            # The window opened on a day nothing trades on: still a date,
            # not "now", until it can be acted on (#567).
            return RollAction.ROLL_BY, _roll_by_rationale(record)
        return (
            RollAction.ROLL_NOW,
            f"Time trigger: {_sentence(record.time_trigger.reason)}",
        )
    if verdict is not RollVerdict.REVIEW:
        return None
    expiry = record.position.option.maturity_date.date()
    months_to_maturity = months_between(
        expiry - timedelta(days=record.days_to_maturity),
        expiry,
    )
    if gamma_theta_delay(
        months_to_maturity=months_to_maturity,
        convexity=record.convexity,
        drift_pct=record.moneyness.drift_pct,
        ips_triggers=ips_triggers,
    ):
        return RollAction.DELAY, _delay_rationale(
            record,
            months_to_maturity=months_to_maturity,
            ips_triggers=ips_triggers,
        )
    return RollAction.ROLL_BY, _roll_by_rationale(record)


def _resolve_convexity(record: RollStatusRecord) -> _Resolution | None:
    """Below the band is ON_BREACH, never a roll of this leg (#564, #567).

    The trigger grades ``ROLL`` or nothing; the reading is the whole book's,
    so what it asks for is the one decision on the compliance breach.
    """
    if record.convexity_trigger.verdict is not RollVerdict.ROLL:
        return None
    rationale = (
        "No roll of its own: roll it only if you decide to add crash"
        f" convexity. {_shortfall(record)} ({CONVEXITY_FLOOR_KEY}), which is"
        " one decision, on that breach in the action queue."
        f" {_if_acting(record)}"
    )
    return RollAction.ON_BREACH, rationale


def _shortfall(record: RollStatusRecord) -> str:
    """Say the book's convexity reading is under its floor."""
    floor = format_pct(
        record.convexity_target_min_pct,
        of=None,
        places=edge_places(record.convexity_target_min_pct, min_places=1),
    )
    return (
        f"Convexity {record.convexity.display(of=CONVEXITY_BASIS)} below "
        f"target minimum {floor}"
    )


def _if_acting(record: RollStatusRecord) -> str:
    """Say what re-striking this leg at its entry distance would do.

    The plan's target restores the %OTM at entry, so it is above the held
    strike only when the put is now further out of the money than it was.
    """
    drift = record.moneyness.drift_pct
    if drift is None:
        return "No entry spot is recorded, so it has no target strike."
    if drift > 0:
        return (
            "If you act on it by rolling, the target strike, at this leg's"
            " entry distance, is above the one held."
        )
    return "Re-striking it at its entry distance would not move its strike up."


def _resolve_rally(record: RollStatusRecord) -> _Resolution | None:
    """Rule 2: ACTION/URGENT roll; REVIEW rolls only if convexity fell short.

    Four outcomes for a REVIEW, one per answer to "is the convexity target
    still met?": inside the band is CHECKED, below its floor is ROLL NOW,
    over its ceiling is no action from this trigger (the target is not short;
    the excess is the queue's breach, 5.0.0), and **no answer** (crash
    convexity unmeasured) is no action from this trigger too (#471).

    The trigger's own reason already carries the resolved conditional
    (``roll_status._convexity_recheck``), so it is quoted, not reworded.
    """
    verdict = record.rally_trigger.verdict
    if verdict not in (RollVerdict.ROLL, RollVerdict.REVIEW):
        return None
    if rally_review_cleared(record):
        return RollAction.CHECKED, _checked_rationale(record)
    if rally_review_unchecked(record) or rally_review_over(record):
        # No answer to "if the convexity target is no longer met" (#471), or
        # the answer is that it is not short (over the band, 5.0.0): no roll
        # action from this trigger, neither CHECKED nor ROLL NOW. The leg's
        # other triggers still decide; see :func:`leg_action`.
        return None
    rationale = f"Rally trigger: {_sentence(record.rally_trigger.reason)}"
    return RollAction.ROLL_NOW, rationale


def _resolve(
    name: RollTriggerName,
    record: RollStatusRecord,
    ips_triggers: IpsTriggers,
) -> _Resolution | None:
    """Resolve one named trigger to the action it asks for, if it fired.

    Only the time trigger reads the IPS (for the deferral); the other two
    read the record, which already carries the band and the rally bands.
    """
    if name == "time":
        return _resolve_time(record, ips_triggers)
    if name == "convexity":
        return _resolve_convexity(record)
    return _resolve_rally(record)


_TRIGGER_TITLE: Final[dict[RollTriggerName, str]] = {
    "time": "Time",
    "convexity": "Convexity",
    "rally": "Rally",
}


def _also_note(
    record: RollStatusRecord,
    name: RollTriggerName,
    action: RollAction,
) -> str:
    """One sentence for a trigger that fired but did not decide the action.

    Said so the reader is not left wondering whether the second trigger was
    seen. None of these says "no roll" beside the action that won: a trigger
    that adds nothing is described as adding nothing, in its own words.
    """
    if action is RollAction.CHECKED:
        return (
            "The rally trigger also asks for a review; convexity is in band,"
            " so it is not a reason to roll sooner."
        )
    if (
        name == "time"
        and action is RollAction.ROLL_BY
        # A window that opened on a closed day is also dated, but is ROLL.
        and record.time_trigger.verdict is RollVerdict.REVIEW
    ):
        opens = roll_window_opens(record)
        return (
            "The time trigger is also in its review band; the"
            f" {window_dates(opens)}."
        )
    if name == "time" and action is RollAction.DELAY:
        return (
            "The time trigger is also in its review band, where a roll would"
            " be deferred."
        )
    if name == "convexity" and action is RollAction.ON_BREACH:
        return (
            f"{_shortfall(record)} as well: that breach is one decision of its"
            " own."
        )
    verdict = record.time_trigger.verdict if name == "time" else None
    if verdict is None:
        verdict = (
            record.convexity_trigger.verdict
            if name == "convexity"
            else record.rally_trigger.verdict
        )
    return f"{_TRIGGER_TITLE[name]} trigger also at {verdict.value}."


def leg_action(
    record: RollStatusRecord,
    *,
    ips_triggers: IpsTriggers,
) -> LegAction | None:
    """Decide one leg's action from what each trigger asks for, and say why.

    Each of the three triggers resolves on its own (:func:`_resolve_time`,
    :func:`_resolve_convexity`, :func:`_resolve_rally`), and the leg's action
    is the most urgent of them (:data:`_ACTION_URGENCY`). Ties go to the
    earlier trigger in
    :data:`~deltadewa.analysis.roll_status.TRIGGER_PRECEDENCE`, the order
    ``verdict_reason`` uses. The rationale is the winning trigger's own, so
    it names the trigger that produced the action; a trigger that fired but
    lost is added as one sentence.

    That replaces #408's ``_decide_action``, which mapped the leg's single
    worst *verdict* to an action. Two triggers at REVIEW compared equal there
    and the rationale quoted whichever was tested first: a buffer-zone time
    REVIEW was shown as ``ROLL_NOW`` beside the rally trigger's "no roll"
    sentence (#461). CHECKED and DELAY stay mutually exclusive by
    construction: a rally moves a put *further* OTM, so a rally REVIEW has
    ``drift_pct > 0`` and can never satisfy
    :func:`gamma_theta_delay`'s nearer-the-money condition. A test pins
    that rather than leaving it resting on this ordering.

    Args:
        record: One leg's roll status.
        ips_triggers: IPS trigger policy (the roll window).

    Returns:
        The action, its rationale, the trigger behind it and, for
        ``ROLL_BY``, the date the window opens. ``None`` for a leg the
        planner makes no recommendation for: expired, not a put, or short.
        Every rationale states its grounds: a recommendation to *not* act
        on a live trigger reads as the tool losing the signal unless it
        arrives with its justification.

    """
    if record.verdict is RollVerdict.EXPIRED or not _is_long_put(
        record.position,
    ):
        return None

    fired: list[tuple[RollTriggerName, RollAction, str]] = []
    for name in TRIGGER_PRECEDENCE:
        resolution = _resolve(name, record, ips_triggers)
        if resolution is not None:
            fired.append((name, *resolution))
    unchecked = rally_review_unchecked(record) or rally_review_over(record)
    if not fired:
        # HOLD, but not "no trigger active" if the rally REVIEW fired and its
        # condition could not be checked: that leg needs the sentence saying
        # why it has a verdict and no action (#471).
        return LegAction(
            action=RollAction.HOLD,
            rationale=(
                _unchecked_rationale(record)
                if unchecked
                else "No trigger active; holding."
            ),
            driver=None,
            window_opens=None,
            forecast_by=roll_by_day(roll_window_opens(record)),
        )

    # ``max`` keeps the first of equals, and ``fired`` is in precedence order.
    winner = max(fired, key=lambda item: _ACTION_URGENCY[item[1]])
    driver, action, rationale = winner
    notes = [
        _also_note(record, name, other_action)
        for name, other_action, _ in fired
        if name != driver
    ]
    if unchecked:
        notes.append(_unchecked_note(record))
    return LegAction(
        action=action,
        rationale=" ".join([rationale, *notes]),
        driver=driver,
        window_opens=(
            roll_window_opens(record) if action is RollAction.ROLL_BY else None
        ),
    )


def _delta_target(
    portfolio: OptionPortfolio,
    *,
    target_delta: float,
    days_to_maturity: int,
) -> float | None:
    """Solve a roll's target strike at the held leg's remaining maturity.

    ``None`` where the chain cannot price the search (no chain, past its last
    listed expiry, or a gap in its strikes): there is no stand-in volatility
    to solve it at.
    """
    try:
        return strike_for_delta(
            portfolio,
            target_delta=target_delta,
            maturity_years=days_to_maturity / const.DAYS_PER_YEAR,
        )
    except UnmeasuredVolError:
        return None


def _needs_later_expiry(
    structure: RollStructure,
    by_position: dict[str, RollStatusRecord],
) -> bool:
    """Whether a live long put's time trigger reads REVIEW or ROLL.

    Whatever trigger decides the action: a rally roll of a leg already in the
    review band goes up and out in one trade, and a deferred roll is a time
    roll for later.
    """
    return any(
        (record := by_position.get(leg.position_id)) is not None
        and record.time_trigger.verdict in _READS_AS_AN_INSTRUCTION
        for leg in structure.legs
        if _is_long_put(leg)
    )


def _later_expiry_target(  # pylint: disable=too-many-arguments
    structure: RollStructure,
    *,
    anchor: OptionPosition,
    anchor_record: RollStatusRecord,
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    target_basis: Literal["entry_otm", "delta"],
    target_delta: float | None,
) -> RollTarget:
    """Build the target of a structure that has to move out (#585).

    Never raises: the queue and the digest read it.
    """
    strikes: dict[str, float] = {}
    try:
        as_of = portfolio.valuation_date.date()
        # The entry-distance rule needs no expiry, so its strikes are known
        # even where no expiry can be chosen. A delta solve needs one.
        if target_basis == "entry_otm":
            strikes = _strikes_at(
                structure,
                portfolio,
                anchor_record,
                target_basis=target_basis,
                target_delta=target_delta,
                days_to_maturity=anchor_record.days_to_maturity,
            )
        held = structure.legs
        if len({leg.option.maturity_date.date() for leg in held}) > 1:
            return unmeasured_target(
                "its legs expire on different dates, so no one later expiry "
                "is chosen",
                held=held,
                strikes=strikes,
            )
        try:
            listed = portfolio.standard_expiries()
        except NoSurfaceError as exc:
            return unmeasured_target(
                roll_cost_gap(exc),
                held=held,
                strikes=strikes,
            )
        expiry = roll_out_expiry(
            listed,
            as_of=as_of,
            selection=ips_config.maturity_selection,
            triggers=ips_config.triggers,
        )
        if expiry is None:
            return unmeasured_target(
                NO_EXPIRY_IN_RANGE,
                held=held,
                strikes=strikes,
            )
        if target_basis != "entry_otm":
            strikes = _strikes_at(
                structure,
                portfolio,
                anchor_record,
                target_basis=target_basis,
                target_delta=target_delta,
                days_to_maturity=(expiry - as_of).days,
            )
        if structure.unpriced:
            return unmeasured_target(
                _not_priced(structure.unpriced),
                expiry=expiry,
                held=held,
                strikes=strikes,
            )
        if not strikes:
            return unmeasured_target(
                "no entry spot is recorded, so there is no target strike"
                if target_basis == "entry_otm"
                else "the chain cannot solve the target delta",
                expiry=expiry,
            )
        return price_roll_target(
            portfolio,
            ips_config,
            held=held,
            anchor=anchor,
            strikes=strikes,
            expiry=expiry,
        )
    except Exception:  # pylint: disable=broad-exception-caught  # contained: said as unmeasured
        _logger.exception("choosing a time roll's later expiry failed")
        return unmeasured_target(
            "it could not be worked out; see the log",
            held=structure.legs,
            strikes=strikes,
        )


def _strikes_at(  # pylint: disable=too-many-arguments
    structure: RollStructure,
    portfolio: OptionPortfolio,
    anchor_record: RollStatusRecord,
    *,
    target_basis: Literal["entry_otm", "delta"],
    target_delta: float | None,
    days_to_maturity: int,
) -> dict[str, float]:
    """Return every leg's new strike, or none when the anchor has no target."""
    strike = _target_strike(
        portfolio,
        anchor_record,
        target_basis=target_basis,
        target_delta=target_delta,
        days_to_maturity=days_to_maturity,
    )
    return {} if strike is None else structure_target_strikes(structure, strike)


def _target_strike(
    portfolio: OptionPortfolio,
    anchor_record: RollStatusRecord,
    *,
    target_basis: Literal["entry_otm", "delta"],
    target_delta: float | None,
    days_to_maturity: int,
) -> float | None:
    """Return the anchor's new strike for a roll to *days_to_maturity* out."""
    if target_basis == "entry_otm":
        if anchor_record.moneyness.entry_otm_pct is None:
            return None
        return new_strike_for_entry_otm(
            anchor_record.position.option.option_type,
            portfolio.spot_price,
            anchor_record.moneyness.entry_otm_pct,
        )
    if target_delta is None:
        return None
    return _delta_target(
        portfolio,
        target_delta=target_delta,
        days_to_maturity=days_to_maturity,
    )


def _plan_structure(  # pylint: disable=too-many-arguments,too-many-locals  # one structure's full roll context; every argument is a distinct input
    structure: RollStructure,
    *,
    by_position: dict[str, RollStatusRecord],
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    target_basis: Literal["entry_otm", "delta"],
    target_delta: float | None,
) -> dict[str, RollPlanRecord]:
    """Plan one structure, returning a record for every one of its legs.

    An expired leg is neither the anchor nor part of any figure (#570): it is
    settled, not rolled. With a leg nothing prices, nothing is netted.
    """
    out: dict[str, RollPlanRecord] = {}
    live, expired = _without_expired(structure, by_position)
    unpriced = _not_priced(structure.unpriced) if structure.unpriced else None
    note = _settle_first(expired) if expired and structure.is_spread else None
    anchor = live.anchor
    anchor_record = (
        by_position.get(anchor.position_id) if anchor is not None else None
    )

    # ── A later expiry, when the time trigger asks ───────────────────────
    time_target = (
        _later_expiry_target(
            live,
            anchor=anchor,
            anchor_record=anchor_record,
            portfolio=portfolio,
            ips_config=ips_config,
            target_basis=target_basis,
            target_delta=target_delta,
        )
        if anchor is not None
        and anchor_record is not None
        and _needs_later_expiry(live, by_position)
        else None
    )
    if time_target is not None:
        time_target = replace(time_target, note=note)

    # ── Anchor target strike ─────────────────────────────────────────────
    anchor_target: float | None = None
    new_strikes: dict[str, float] = {}
    roll_up_cost: float | None = None
    cost_gap: str | None = None
    if time_target is not None:
        new_strikes = {leg.position_id: leg.strike for leg in time_target.legs}
        if anchor is not None:
            anchor_target = new_strikes.get(anchor.position_id)
    elif anchor is not None and anchor_record is not None:
        anchor_target = _target_strike(
            portfolio,
            anchor_record,
            target_basis=target_basis,
            target_delta=target_delta,
            days_to_maturity=anchor_record.days_to_maturity,
        )
        if anchor_target is not None:
            # ── Netted cost across every live leg, at the held expiry ────
            new_strikes = structure_target_strikes(live, anchor_target)
            try:
                roll_up_cost = net_structure_roll_cost(
                    live,
                    new_strikes,
                    portfolio=portfolio,
                )
            except UnmeasuredVolError as exc:
                cost_gap = roll_cost_gap(exc)
            if unpriced is not None:
                roll_up_cost, cost_gap = None, unpriced

    leg_targets = (
        new_strikes
        if anchor is not None
        and anchor_record is not None
        and _exclusion_reason(anchor, anchor_record, live, expired=expired)
        is None
        else {}
    )

    for leg in structure.legs:
        record = by_position.get(leg.position_id)
        if record is None:  # pragma: no cover - every leg has a record
            continue
        leg_target = leg_targets.get(leg.position_id)
        reason = _exclusion_reason(leg, record, live, expired=expired)
        decision = (
            leg_action(record, ips_triggers=ips_config.triggers)
            if reason is None
            else None
        )
        if (
            reason is not None
            or decision is None
            or anchor is None
            or anchor_record is None
        ):
            out[leg.position_id] = replace(
                _excluded(
                    record,
                    structure,
                    reason or "no long put in this structure to roll around",
                    rolling_legs=rolling_leg_count(live),
                ),
                leg_target_strike=leg_target,
                time_target=time_target,
                structure_note=note,
            )
            continue

        convexity_now_pct = record.crash_convexity_pct
        # Read off the record, not recomputed (#408): the roll-status
        # table's convexity trigger, the rally REVIEW band's condition and
        # this plan now read one grading, so they cannot disagree about
        # whether the target is met for a book they are both describing.
        rationale = decision.rationale
        others = rolling_leg_count(live) - 1
        if others:
            netted = "" if unpriced else "; cost is netted"
            rationale = (
                f"{rationale} Rolls as one structure with "
                f"{format_count(others, 'other leg')}{netted}."
            )

        out[leg.position_id] = RollPlanRecord(
            position=leg,
            verdict=record.verdict,
            action=decision.action,
            excluded_reason=None,
            structure_id=structure.structure_id,
            target_basis=target_basis,
            target_strike=anchor_target,
            roll_up_cost=roll_up_cost,
            convexity_now_pct=convexity_now_pct,
            convexity=record.convexity,
            gamma=leg.option.gamma() * leg.contract_size,
            theta=leg.option.theta() * leg.contract_size,
            rationale=rationale,
            structure_legs=rolling_leg_count(live),
            driver=decision.driver,
            window_opens=decision.window_opens,
            forecast_by=decision.forecast_by,
            roll_cost_gap=cost_gap,
            leg_target_strike=leg_target,
            own_trigger_fired=own_trigger(record) is not None,
            time_target=time_target,
            structure_note=note,
        )

    return out
