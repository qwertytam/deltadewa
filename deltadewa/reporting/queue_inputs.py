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
from deltadewa.analysis.roll_status import evaluate_roll_status
from deltadewa.reporting.compliance_sections import (
    compliance_sections_at_ips_anchor,
)
from deltadewa.reporting.program_report import (
    build_ips_compliance,
    decision_result,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import date, datetime

    from deltadewa.analysis.market_environment import MarketEnvironment
    from deltadewa.analysis.pricing_resolution import FeedAlarm
    from deltadewa.analysis.queue_items import QueueOutcome
    from deltadewa.analysis.runs import SnapshotRecord
    from deltadewa.ips_config import IpsConfig
    from deltadewa.state import ProgramState

__all__ = ["assemble_queue"]

_logger = logging.getLogger(__name__)


def _inputs(
    state: ProgramState,
    ips_config: IpsConfig,
    *,
    market_env: MarketEnvironment,
    as_of: date,
    now: datetime,
    history: Sequence[SnapshotRecord],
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
    if not state.priced:
        return QueueInputs(ledger=ledger, history=history)
    portfolio = state.portfolio
    cost, protection, vega = compliance_sections_at_ips_anchor(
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
        compliance=build_ips_compliance(cost, protection, vega),
        decision=decision_result(
            ips_config=ips_config,
            market_env=market_env,
            protection=protection,
            monetization_plan=plan,
        ),
        roll_records=evaluate_roll_status(portfolio, ips_config),
        triggers=evaluate_hedge_trigger_set(
            portfolio,
            HedgeTriggerThresholds.from_ips(ips_config.triggers),
        ),
        monetization=plan,
        cliff_days=PortfolioAnalyzer(portfolio).calculate_convexity_cliff_days(
            ips_config.convexity.cliff_threshold_days,
        ),
        history=history,
    )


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

    Returns:
        The ranked queue, or a
        :class:`~deltadewa.analysis.queue_items.QueueUnavailable` when
        building it raised. The latter still carries the feed alarm.

    """
    alarm = _alarm(state, now)
    try:
        return build_action_queue(
            _inputs(
                state,
                ips_config,
                market_env=market_env(),
                as_of=as_of,
                now=now,
                history=history,
            ),
            policy=ips_config,
            as_of=as_of,
        )
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _logger.exception("action queue: building the queue FAILED")
        return QueueUnavailable(reason=type(exc).__name__, feed_alarm=alarm)
