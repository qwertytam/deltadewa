"""Build the action queue for one book: the one route all three surfaces take.

``/monitor``, ``/design`` and the weekly digest each show the queue, and each
calls :func:`assemble_queue` to get it. They pass what they already hold (the
loaded state, the market environment, the day and the instant) and this
module reads everything else the queue needs the same way for all three, so
the three cannot read different things (9c.4; the referee test is
``tests/test_queue_surfaces_agree.py``).

**A raise degrades, it does not propagate.** The queue is built inside a
guard: if anything in it raises, the caller gets a
:class:`~deltadewa.analysis.queue_items.QueueUnavailable` naming the cause,
which every surface renders as a named line. A page is never blanked, the
digest is still built, written and sent, and its heartbeat still pings,
because nothing the queue does is allowed to stand between the operator and
the thing that would tell them it broke. The feed alarm is read *outside*
the guard, so it still stands when the queue does not.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from deltadewa.analysis.action_queue import build_action_queue
from deltadewa.analysis.base import PortfolioAnalyzer
from deltadewa.analysis.hedge_triggers import (
    HedgeTriggerThresholds,
    evaluate_hedge_trigger_set,
)
from deltadewa.analysis.monetization import build_monetization_plan
from deltadewa.analysis.pricing_resolution import feed_alarm
from deltadewa.analysis.provenance import build_provenance_ledger
from deltadewa.analysis.queue_items import QueueInputs, QueueUnavailable
from deltadewa.analysis.queue_sources import snapshot_roll_keys
from deltadewa.analysis.roll_planner import build_roll_plan, time_targets
from deltadewa.analysis.roll_status import evaluate_roll_status
from deltadewa.analysis.runs import describe_skipped
from deltadewa.history_store import HistoryCorruptError
from deltadewa.portfolio.history import EditKind
from deltadewa.reporting.compliance_sections import (
    compliance_sections_at_ips_anchor,
)
from deltadewa.reporting.history_check import (
    assess_program_history,
    unchecked_loss_note,
)
from deltadewa.reporting.program_report import (
    build_ips_compliance,
    decision_result,
)
from deltadewa.reporting.weekly_snapshot import breach_readings

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import date, datetime

    from deltadewa.analysis.market_environment import MarketEnvironment
    from deltadewa.analysis.pricing_resolution import FeedAlarm
    from deltadewa.analysis.queue_items import QueueOutcome
    from deltadewa.analysis.roll_target import RollTarget
    from deltadewa.analysis.runs import SkippedSnapshot, SnapshotRecord
    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.portfolio.decisions import ReviewLog
    from deltadewa.state import ProgramState

__all__ = ["assemble_queue"]

_logger = logging.getLogger(__name__)


def _reviews(state: ProgramState) -> tuple[ReviewLog | None, str | None]:
    """Read the recorded reviews and decisions, or why they cannot be read.

    ``(None, None)`` when this program keeps no history at all. A record that
    cannot be read is not an empty one: nothing is then shown as decided,
    and the queue says why.
    """
    if state.history is None:
        return None, None
    try:
        return state.history.load_reviews(), None
    except HistoryCorruptError as exc:
        _logger.exception("action queue: reading the reviews FAILED")
        return None, f"{exc}."


def _roll_targets(
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
) -> Mapping[str, RollTarget] | None:
    """Read the Roll plan's later-expiry targets, or ``None`` if it fails.

    Guarded apart from the queue: a fault here costs the figures, not the
    list of what to do.
    """
    try:
        return time_targets(build_roll_plan(portfolio, ips_config))
    except Exception:  # pylint: disable=broad-exception-caught  # contained: the items say so
        _logger.exception("action queue: building the roll plan FAILED")
        return None


def _regrouped(state: ProgramState) -> dict[str, date]:
    """Read the latest day each lot was tagged or untagged. Never raises.

    Only the caveat on a week count rests on it, and a history that cannot be
    read is queued by its own check.
    """
    if state.history is None:
        return {}
    try:
        edits = state.history.load().edits
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception("action queue: reading the regroupings FAILED")
        return {}
    days: dict[str, date] = {}
    for edit in edits:
        if edit.kind is EditKind.GROUP and edit.position_id is not None:
            last = days.get(edit.position_id, edit.effective_date)
            days[edit.position_id] = max(last, edit.effective_date)
    return days


def _inputs(
    state: ProgramState,
    ips_config: IpsConfig,
    *,
    market_env: MarketEnvironment,
    as_of: date,
    now: datetime,
    history: Sequence[SnapshotRecord],
    skipped_snapshots: Sequence[SkippedSnapshot],
) -> QueueInputs:
    """Read everything the queue needs from one loaded state."""
    ledger = build_provenance_ledger(
        market_env,
        state.record,
        ips_config.review,
        resolution=state.resolution,
        as_of=as_of,
        now=now,
    )
    log, log_error = _reviews(state)
    health = assess_program_history(
        state,
        ips_config,
        today=as_of,
        snapshots=history,
        skipped_snapshots=skipped_snapshots,
    )
    if not state.priced:
        return QueueInputs(
            ledger=ledger,
            history=history,
            review_log=log,
            review_log_error=log_error,
            history_health=health,
        )
    portfolio = state.portfolio
    cost, protection, vega, crash_loss = compliance_sections_at_ips_anchor(
        portfolio,
        ips_config,
    )
    plan = build_monetization_plan(
        portfolio,
        ips_config,
        market_env=market_env,
    )
    return QueueInputs(
        ledger=ledger,
        compliance=build_ips_compliance(cost, protection, vega, crash_loss),
        decision=decision_result(
            ips_config=ips_config,
            market_env=market_env,
            protection=protection,
            monetization_plan=plan,
        ),
        roll_records=evaluate_roll_status(portfolio, ips_config),
        roll_targets=_roll_targets(portfolio, ips_config),
        regrouped=_regrouped(state),
        candidates_priced=portfolio.vol_source is not None,
        triggers=evaluate_hedge_trigger_set(
            portfolio,
            HedgeTriggerThresholds.from_ips(ips_config.triggers),
        ),
        monetization=plan,
        cliff=PortfolioAnalyzer(portfolio).calculate_convexity_cliff(
            ips_config.convexity.cliff_threshold_days,
            as_of=as_of,
        ),
        history=history,
        review_log=log,
        review_log_error=log_error,
        history_health=health,
    )


@dataclass(frozen=True)
class _ThisWeek:
    """The week's reading, as the snapshot about to be written records it."""

    as_of: date
    ips_compliance_rows: tuple[tuple[str, bool | None], ...]
    breach_readings: tuple[tuple[str, str, float], ...]
    roll_now_keys: tuple[str, ...]
    worst_roll_verdict: str
    unpriced_lots: int


def _with_this_week(
    inputs: QueueInputs,
    ips_config: IpsConfig,
    as_of: date,
) -> QueueInputs:
    """Put this week's reading in the history, as a page will find it.

    The digest builds its queue before it writes its snapshot. Counting
    weeks and re-arming decisions over the history *with* that snapshot is
    what a page does once it is written, so the two cannot differ.
    """
    if inputs.compliance is None:
        return inputs
    rows = inputs.compliance.rows
    reading = _ThisWeek(
        as_of=as_of,
        ips_compliance_rows=tuple((r.metric, r.passes) for r in rows),
        breach_readings=breach_readings(rows),
        roll_now_keys=snapshot_roll_keys(
            inputs.roll_records,
            ips_config.triggers,
            as_of,
        ),
        # Read only for a snapshot that recorded no roll keys; this one does.
        worst_roll_verdict="",
        unpriced_lots=len(inputs.ledger.unmeasured),
    )
    return replace(inputs, history=(*inputs.history, reading))


def _alarm(state: ProgramState, now: datetime) -> FeedAlarm | None:
    """Read the feed alarm without letting it raise.

    It is read apart from the queue so that it still stands when the queue
    does not; that only holds if reading it cannot take the caller down.
    """
    try:
        return feed_alarm(state.resolution, now=now)
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception("action queue: reading the feed alarm FAILED")
        return None


def assemble_queue(
    state: ProgramState,
    ips_config: IpsConfig,
    *,
    market_env: Callable[[], MarketEnvironment],
    as_of: date,
    now: datetime,
    history: Sequence[SnapshotRecord],
    skipped_snapshots: Sequence[SkippedSnapshot] = (),
    this_week: bool = False,
) -> QueueOutcome:
    """Return the action queue for *state*, or why there is none.

    With nothing priced the queue is the feed item, the overrides and the
    dividend; with a priced book it reads every IPS row, the market verdict,
    each leg's roll, the triggers, the monetization plan and the cliff.

    Args:
        state: The loaded program state, priced or not.
        ips_config: The program's policy.
        market_env: Gives the market-environment assessment. A callable, so
            that a fetch that raises is inside this function's guard, and a
            surface that has already assessed it can hand the same one back.
        as_of: The program's day.
        now: The instant the feed's age is graded at.
        history: Every weekly snapshot written so far.
        skipped_snapshots: The snapshot files that could not be read. Each
            week one covers is counted as not recorded, and the queue says
            so beside its items on every surface (9d.3, #548).
        this_week: ``True`` for the digest, whose live reading is the one
            this week's snapshot is about to record.

    Returns:
        The ranked queue, or a
        :class:`~deltadewa.analysis.queue_items.QueueUnavailable` when
        building it raised. The latter still carries the feed alarm.

    """
    alarm = _alarm(state, now)
    # Plain words from plain records: said whether or not the queue builds.
    unchecked = None if state.history is None else unchecked_loss_note(history)
    notes = tuple(
        said
        for said in (describe_skipped(skipped_snapshots), unchecked)
        if said
    )
    try:
        inputs = _inputs(
            state,
            ips_config,
            market_env=market_env(),
            as_of=as_of,
            now=now,
            history=history,
            skipped_snapshots=skipped_snapshots,
        )
        if this_week:
            inputs = _with_this_week(inputs, ips_config, as_of)
        built = build_action_queue(
            inputs,
            policy=ips_config,
            as_of=as_of,
        )
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _logger.exception("action queue: building the queue FAILED")
        return QueueUnavailable(
            reason=type(exc).__name__,
            feed_alarm=alarm,
            notes=notes,
        )
    return replace(built, notes=notes)
