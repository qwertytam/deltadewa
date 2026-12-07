"""Builders for tests of the action queue and of what renders it (9c.4).

Everything here is invented: a ledger, some compliance rows, a book of
invented puts. The queue under test is always the real builder
(:func:`~deltadewa.analysis.action_queue.build_action_queue`), never a
stand-in; :data:`NO_QUEUE` is for tests of some *other* part of the digest,
which only need a queue to carry.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

from deltadewa.analysis.action_queue import build_action_queue
from deltadewa.analysis.compliance import (
    HedgeDirection,
    IpsComplianceRow,
    IpsComplianceSection,
)
from deltadewa.analysis.health import CliffLeg, ConvexityCliff
from deltadewa.analysis.market_environment import DataQuality
from deltadewa.analysis.pricing_resolution import FeedAlarm
from deltadewa.analysis.provenance import ProvenanceLedger
from deltadewa.analysis.queue_items import ActionQueue, QueueInputs

if TYPE_CHECKING:
    from collections.abc import Sequence

    from deltadewa.analysis.decision_matrix import DecisionResult
    from deltadewa.analysis.roll_status import RollStatusRecord
    from deltadewa.analysis.runs import SnapshotRecord
    from deltadewa.ips_config import IpsConfig

NO_QUEUE = ActionQueue(items=(), feed_alarm=None)

#: A day the invented books are read on.
AS_OF = date(2026, 8, 5)

#: Metric names the compliance builder uses, for rows built by hand.
CARRY = "Annual carry cost"
CONVEXITY = "Crash convexity (-25% shock)"
VEGA = "Vega sufficiency"


def ledger(**overrides: object) -> ProvenanceLedger:
    """Return a ledger for a book priced on a current close, with no alarm."""
    base = ProvenanceLedger(
        market_data_quality=DataQuality.LIVE,
        market_data_as_of=None,
        market_data_fetched_at=None,
        oldest_series=None,
        series=(),
        priced=True,
        priced_session=AS_OF,
        priced_at=datetime(2026, 8, 5, 12, tzinfo=UTC),
        sessions_behind=0,
        feed_down_after_sessions=3,
        alarm=None,
    )
    return replace(base, **overrides)  # type: ignore[arg-type]


def feed_down(sessions: int = 5) -> FeedAlarm:
    """Return a PRICING FEED DOWN alarm that is *sessions* old."""
    return FeedAlarm(priced=True, sessions=sessions, session=AS_OF)


def row(
    metric: str,
    passes: bool | None,
    direction: HedgeDirection | None = None,
) -> IpsComplianceRow:
    """Return one compliance row with invented readings."""
    return IpsComplianceRow(
        metric=metric,
        target="a band",
        actual="a reading" if passes is not None else "\u2014",
        passes=passes,
        action=None if passes else f"{metric}: fix it",
        direction=direction,
    )


def compliance(*rows: IpsComplianceRow) -> IpsComplianceSection:
    """Return a section of *rows*."""
    return IpsComplianceSection(
        rows=rows,
        all_pass=all(r.passes is True for r in rows),
    )


def cliff_of(days: int, *position_ids: str) -> ConvexityCliff:
    """A convexity runway measured from the named (invented) long puts."""
    return ConvexityCliff(
        days=days,
        nearest=tuple(
            CliffLeg(
                position_id=position_id,
                structure_id=None,
                quantity=10,
                strike=4000.0,
                expiry=date(2027, 1, 15),
            )
            for position_id in position_ids or ("far-from-any-roll",)
        ),
    )


def queue_of(
    policy: IpsConfig,
    *,
    ledger_: ProvenanceLedger | None = None,
    rows: Sequence[IpsComplianceRow] | None = None,
    decision: DecisionResult | None = None,
    records: Sequence[RollStatusRecord] = (),
    history: Sequence[SnapshotRecord] = (),
    as_of: date = AS_OF,
    **inputs: object,
) -> ActionQueue:
    """Build the real queue from invented inputs."""
    built = build_action_queue(
        QueueInputs(
            ledger=ledger_ if ledger_ is not None else ledger(),
            compliance=None if rows is None else compliance(*rows),
            decision=decision,
            roll_records=records,
            history=history,
            **inputs,  # type: ignore[arg-type]
        ),
        policy=policy,
        as_of=as_of,
    )
    assert isinstance(built, ActionQueue)  # the builder returns a queue
    return built
