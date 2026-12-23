"""Where each breached compliance row stands (9c.6, B6).

A breach starts as a breach. Standing ``decision_needed_after_weeks`` weekly
snapshots, it asks for a decision: act, amend the band, or accept it. A
recorded decision quiets it until one of the re-arm rules says otherwise:

1. **Review missed:** the decision's ``review_by`` has passed.
2. **Band changed:** the row's band is not the one decided against. This is
   also how an AMEND decision closes.
3. **Other side:** the row now breaks the other edge, which was never
   accepted.
4. **Materially worse:** the reading has moved further outside the band than
   at the decision by more than ``rearm_worsening_pct_of_edge`` percent of
   that edge.

An ACT decision also comes back once its ``act_by`` date has passed.

Rules 3 and 4 read the **weekly snapshots** only, so a mid-week wobble
re-arms nothing. The digest hands in this week's reading as a snapshot, the
one it is about to write, so a page read afterwards says what it said. A row
that is on the other side *today*, with no snapshot saying so yet, is shown
as an ordinary breach: it is never called accepted.

The week count is :func:`~deltadewa.analysis.runs.breach_runs`'s, the one the
queue and the headline use. Nothing here compares a reading to a band to say
whether a row passes: that was decided where the row was made.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.runs import breach_key
from deltadewa.portfolio.decisions import BreachChoice, BreachDirection

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from datetime import date

    from deltadewa.analysis.compliance import IpsComplianceRow
    from deltadewa.analysis.runs import Run, SnapshotRecord
    from deltadewa.ips_config import IpsBreachEscalation
    from deltadewa.portfolio.decisions import BreachDecision, ReviewLog

__all__ = [
    "ACCEPTED_WORD",
    "OUTSIDE_POLICY_WORD",
    "BreachStanding",
    "BreachState",
    "Lapse",
    "breach_standings",
]

#: What a surface says of a breach the operator accepted. The registry
#: (:mod:`deltadewa.analysis.vocabulary`) prints it for
#: ``BreachState.ACCEPTED``; it is defined here because the registry imports
#: the modules that word a breach, so they cannot import it back.
ACCEPTED_WORD: Final = "accepted"

#: What a row that has breached is called, wherever a breach is named: the
#: one word for a reading outside its band (#658). Defined here for the same
#: reason as :data:`ACCEPTED_WORD`.
OUTSIDE_POLICY_WORD: Final = "outside policy"


class BreachState(StrEnum):
    """What one breached row asks of the operator."""

    BREACH = "BREACH"
    DECISION_NEEDED = "DECISION_NEEDED"
    ACCEPTED = "ACCEPTED"
    ACTING = "ACTING"
    ACT_OVERDUE = "ACT_OVERDUE"
    AMENDING = "AMENDING"


class Lapse(StrEnum):
    """Why a recorded decision no longer holds."""

    REVIEW_MISSED = "REVIEW_MISSED"
    BAND_CHANGED = "BAND_CHANGED"
    OTHER_SIDE = "OTHER_SIDE"
    WORSE = "WORSE"


@dataclass(frozen=True)
class BreachStanding:
    """One breached row's place on the ladder.

    Attributes:
        metric: The compliance row's name.
        state: What it asks.
        decision: The newest decision about the metric, whether it holds or
            not; ``None`` when none was ever recorded.
        lapse: Why that decision no longer holds, or ``None`` when it does
            (or there is none).

    """

    metric: str
    state: BreachState
    decision: BreachDecision | None = None
    lapse: Lapse | None = None

    @property
    def needs_decision(self) -> bool:
        """Whether the operator is asked to record a choice."""
        return self.state in {
            BreachState.DECISION_NEEDED,
            BreachState.ACT_OVERDUE,
        }

    @property
    def held(self) -> bool:
        """Whether a recorded decision is what the row now follows."""
        return self.state in {
            BreachState.ACCEPTED,
            BreachState.ACTING,
            BreachState.AMENDING,
        }


_HELD_STATE = {
    BreachChoice.ACCEPT: BreachState.ACCEPTED,
    BreachChoice.ACT: BreachState.ACTING,
    BreachChoice.AMEND: BreachState.AMENDING,
}


def _observed(
    metric: str,
    history: Sequence[SnapshotRecord],
    since: date,
) -> Iterator[tuple[BreachDirection, float]]:
    """Yield the side and reading each snapshot after *since* recorded.

    Strictly after: a snapshot of the decision's own day may have been taken
    before it, and holds what was known when the choice was made.
    """
    for snapshot in history:
        if snapshot.as_of <= since:
            continue
        for name, side, reading in snapshot.breach_readings:
            if name == metric:
                yield BreachDirection(side), reading


def _is_worse(
    decision: BreachDecision,
    reading: float,
    pct_of_edge: float,
) -> bool:
    """Whether *reading* is materially further outside than at the decision."""
    floor, ceiling = decision.band_at_decision
    below = decision.direction is BreachDirection.BELOW
    edge = floor if below else ceiling
    if edge is None:
        return False
    further = (
        decision.reading_at_decision - reading
        if below
        else reading - decision.reading_at_decision
    )
    return further > abs(edge) * pct_of_edge / 100.0


def _lapse(
    row: IpsComplianceRow,
    decision: BreachDecision,
    *,
    observed: Sequence[tuple[BreachDirection, float]],
    policy: IpsBreachEscalation,
    as_of: date,
) -> Lapse | None:
    """Return why *decision* no longer holds, or ``None``."""
    # An AMEND decision is loud until the band moves, so only that ends it.
    amend = decision.choice is BreachChoice.AMEND
    if not amend and as_of > decision.review_by:
        return Lapse.REVIEW_MISSED
    if decision.band_at_decision != (row.floor, row.ceiling):
        return Lapse.BAND_CHANGED
    if amend:
        return None
    if any(side is not decision.direction for side, _ in observed):
        return Lapse.OTHER_SIDE
    pct = policy.rearm_worsening_pct_of_edge
    if any(_is_worse(decision, reading, pct) for _, reading in observed):
        return Lapse.WORSE
    return None


def _standing(
    row: IpsComplianceRow,
    *,
    weeks: int,
    log: ReviewLog,
    history: Sequence[SnapshotRecord],
    policy: IpsBreachEscalation,
    as_of: date,
) -> BreachStanding:
    """Place one breached row with a side to name."""
    decision = log.standing_decision(row.metric)
    if decision is None:
        state = (
            BreachState.DECISION_NEEDED
            if weeks >= policy.decision_needed_after_weeks
            else BreachState.BREACH
        )
        return BreachStanding(row.metric, state)
    observed = list(
        _observed(row.metric, history, decision.decided_at.date()),
    )
    lapse = _lapse(
        row,
        decision,
        observed=observed,
        policy=policy,
        as_of=as_of,
    )
    if lapse is not None:
        return BreachStanding(
            row.metric,
            BreachState.DECISION_NEEDED,
            decision,
            lapse,
        )
    if row.side is not decision.direction:
        # Not yet in a snapshot, so nothing re-arms, and not what was
        # decided, so nothing is accepted: an ordinary breach.
        return BreachStanding(
            row.metric,
            BreachState.BREACH,
            decision,
            Lapse.OTHER_SIDE,
        )
    if decision.act_by is not None and as_of > decision.act_by:
        return BreachStanding(row.metric, BreachState.ACT_OVERDUE, decision)
    return BreachStanding(row.metric, _HELD_STATE[decision.choice], decision)


def breach_standings(
    rows: Sequence[IpsComplianceRow],
    *,
    runs: Mapping[str, Run],
    log: ReviewLog,
    history: Sequence[SnapshotRecord],
    policy: IpsBreachEscalation,
    as_of: date,
) -> dict[str, BreachStanding]:
    """Place every breached row that has a side, by metric name.

    Args:
        rows: The IPS compliance rows.
        runs: Each breached row's run, by ``breach:<metric>``.
        log: The recorded reviews and decisions.
        history: Every weekly snapshot written so far.
        policy: The IPS ``breach_escalation`` section.
        as_of: The program's day.

    Returns:
        One standing per breached row with a side; a passing or unmeasured
        row has none.

    """
    standings: dict[str, BreachStanding] = {}
    for row in rows:
        if row.passes is not False or row.side is None:
            continue
        run = runs.get(breach_key(row.metric))
        standings[row.metric] = _standing(
            row,
            weeks=1 if run is None else run.weeks,
            log=log,
            history=history,
            policy=policy,
            as_of=as_of,
        )
    _ask_where_rows_conflict(rows, standings)
    return standings


def _ask_where_rows_conflict(
    rows: Sequence[IpsComplianceRow],
    standings: dict[str, BreachStanding],
) -> None:
    """Move rows pulling opposite ways straight to a decision (B2, step 5).

    No wait applies to them: one change to the hedge cannot satisfy both.
    A row that already follows a decision is not part of the pull.
    """
    undecided = [
        row
        for row in rows
        if row.metric in standings and not standings[row.metric].held
    ]
    if len({row.direction for row in undecided}) < 2:
        return
    for row in undecided:
        standing = standings[row.metric]
        if standing.state is BreachState.BREACH:
            standings[row.metric] = replace(
                standing,
                state=BreachState.DECISION_NEEDED,
            )
