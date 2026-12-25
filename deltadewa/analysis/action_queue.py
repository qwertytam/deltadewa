"""The action queue: the one builder behind every "do this" (9c.4, B1).

``/monitor``, ``/design`` and the weekly digest render the queue this module
builds, and the digest's subject is its headline. Nothing else on any surface
says "do this". Built from one set of inputs
(:class:`~deltadewa.analysis.queue_items.QueueInputs`), by one function
(``reporting/queue_inputs.py``), so the three cannot read different things;
a referee test pins that they render the same keys in the same order.

What each source contributes is :mod:`deltadewa.analysis.queue_sources`; this
module only gathers, merges and ranks.

**Dedup** (design note, B1):

1. One item per key.
2. The feed alarm subsumes the stale-readings, old-quote and unmeasured-row
   items it causes; a lot nothing prices subsumes the unmeasured rows.
3. Legs of one structure are one item, by construction (the key).
4. The market verdict joins the breach item it explains, by construction
   (:func:`~deltadewa.analysis.queue_sources.combine_verdict`).
5. A cliff item whose roll is already due on or before the cliff date
   becomes that roll item's reason.
6. Lots expiring the same day are one item, by construction.
7. Monetization steps that fire are the MONETIZE item's *how*.

**Ranking**: level, then anything already decided last (9c.6), then source
precedence (the feed first, because
everything else rests on it, then breaches with a decision-needed first,
unmeasured readings, rolls and expiries, overrides, the dividend, then the
rest), then the soonest deadline (none last), then the longest run, then the
key, so the order is deterministic.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.breach_escalation import breach_standings
from deltadewa.analysis.pricing_resolution import stale_verdict_mark
from deltadewa.analysis.quarterly_review import review_status
from deltadewa.analysis.queue_items import (
    ActionItem,
    ActionQueue,
    ItemSource,
    Level,
)
from deltadewa.analysis.queue_sources import (
    CONFLICT_KEY,
    cliff_items,
    cliff_keys,
    combine_verdict,
    dividend_items,
    expiry_items,
    feed_items,
    history_items,
    market_items,
    override_items,
    review_items,
    roll_items,
    roll_members_by_item,
    roll_now_keys,
    trigger_items,
)
from deltadewa.analysis.roll_planner import find_next_roll
from deltadewa.analysis.runs import Run, breach_runs, roll_runs
from deltadewa.portfolio.decisions import ReviewLog

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from deltadewa.analysis.queue_items import QueueInputs
    from deltadewa.ips_config import IpsConfig

__all__ = ["build_action_queue"]

#: The order sources rank in within a level. The feed is first because every
#: other item rests on the prices it reports.
_SOURCE_ORDER: Final = {
    source: position
    for position, source in enumerate(
        (
            ItemSource.FEED,
            ItemSource.HISTORY,
            ItemSource.BREACH,
            ItemSource.MEASURE,
            ItemSource.ROLL,
            ItemSource.EXPIRY,
            ItemSource.OVERRIDE,
            ItemSource.DIVIDEND,
            ItemSource.REVIEW,
            ItemSource.TIMING,
            ItemSource.CLIFF,
            ItemSource.TRIGGER,
            ItemSource.MARKET,
        ),
    )
}


def _rank_key(
    item: ActionItem,
) -> tuple[int, bool, int, int, int, bool, date, int, str]:
    """Order items: level, decided last, source, decision, deadline, run."""
    return (
        -item.level.rank,
        item.deferred,
        _SOURCE_ORDER[item.source],
        0 if item.needs_decision else 1,
        0 if item.key == CONFLICT_KEY else 1,
        item.by is None,
        item.by or date.max,
        -(item.weeks or 0),
        item.key,
    )


def _merge(items: Iterable[ActionItem]) -> dict[str, ActionItem]:
    """Keep one item per key, the more urgent when two share one (rule 1)."""
    merged: dict[str, ActionItem] = {}
    for item in items:
        held = merged.get(item.key)
        if held is None or item.level.rank > held.level.rank:
            merged[item.key] = item
    return merged


def _fold_cliff(
    merged: dict[str, ActionItem],
    measured_from: frozenset[str],
) -> None:
    """Fold the cliff into a roll that is already due by then (rule 5).

    A cliff whose tranche has a roll due on or before the cliff date is not a
    second thing to do: it is a reason for the roll, so it becomes that roll
    item's ``why`` and is not queued on its own. Only the item of a long put
    the runway is measured from takes it (#576): another leg's roll is no
    answer to it. "Due" means ROLL NOW, or a
    dated ROLL BY on or before the cliff. A deferred roll, a review or a short
    leg with no action of its own is not due, and does not absorb it.
    """
    cliff = merged.get("cliff:runway")
    if cliff is None:
        return
    due = sorted(
        (
            item
            for item in merged.values()
            if item.source is ItemSource.ROLL
            and item.key in measured_from
            and (
                item.level is Level.DO
                or (
                    cliff.by is not None
                    and item.by is not None
                    and item.by <= cliff.by
                )
            )
        ),
        key=lambda item: (-item.level.rank, item.by or date.min, item.key),
    )
    if due:
        target = due[0]
        merged[target.key] = replace(
            target,
            why=f"{target.why} {cliff.what}: {cliff.why}",
        )
        del merged["cliff:runway"]


def _drop_caused(merged: dict[str, ActionItem], *, unpriced: bool) -> None:
    """Drop what a lot nothing prices already explains (rule 2).

    Every compliance row reads unmeasured while a lot is unpriced, so the
    feed's own item says it and the rows are not said again. The feed alarm
    explains nothing else: its sentence names the chain and the rate only,
    the market readings are stale for their own reasons, and a row can be
    unmeasured with every lot priced.
    """
    if unpriced:
        merged.pop("measure:compliance", None)


def build_action_queue(
    inputs: QueueInputs,
    *,
    policy: IpsConfig,
    as_of: date,
) -> ActionQueue:
    """Build the ranked queue for one book at one moment.

    Pure: every reading was graded before it got here, and the ages in
    *inputs* were taken at the caller's instant. Nothing here reads a clock.

    Args:
        inputs: What the surface read: the ledger, the IPS rows, the roll
            records, the verdict and the rest.
        policy: The IPS, for the roll triggers and the cliff's review line.
        as_of: The program's day: dates every run and the cliff's deadline.

    Returns:
        The queue, most urgent first.

    """
    ledger = inputs.ledger
    mark = stale_verdict_mark(ledger.alarm, ledger.old_quotes)
    stale = mark is not None
    rows = () if inputs.compliance is None else inputs.compliance.rows
    unpriced = bool(ledger.unmeasured)

    breaches = breach_runs(
        inputs.history,
        [(row.metric, row.passes) for row in rows],
        today=as_of,
    )
    rolling = roll_now_keys(inputs.roll_records, policy.triggers, as_of)
    rolls = roll_runs(
        inputs.history,
        rolling,
        today=as_of,
        members=roll_members_by_item(
            inputs.roll_records,
            as_of,
            regrouped=inputs.regrouped,
        ),
    )
    runs: Mapping[str, Run] = {**breaches, **rolls}
    # With no record to read, nothing is decided and no review is claimed.
    log = inputs.review_log
    standings = breach_standings(
        rows,
        runs=breaches,
        log=ReviewLog() if log is None else log,
        history=inputs.history,
        policy=policy.breach_escalation,
        as_of=as_of,
    )
    status = (
        None if log is None else review_status(log, policy.review, as_of=as_of)
    )

    next_roll = find_next_roll(
        inputs.roll_records,
        ips_triggers=policy.triggers,
    )
    gathered: list[ActionItem] = [
        *feed_items(ledger),
        *history_items(inputs.history_health),
        *override_items(ledger),
        *dividend_items(ledger),
        *review_items(status, inputs.review_log_error),
        *market_items(ledger),
        *combine_verdict(
            rows,
            inputs.decision,
            plan=inputs.monetization,
            runs=runs,
            stale=stale,
            standings=standings,
            next_roll=next_roll,
            candidates_priced=inputs.candidates_priced,
        ),
        *roll_items(
            inputs.roll_records,
            policy.triggers,
            as_of,
            runs=runs,
            stale=stale,
            targets=inputs.roll_targets,
        ),
        *expiry_items(inputs.roll_records, as_of),
        *cliff_items(inputs.cliff, policy.convexity, as_of=as_of),
        *trigger_items(inputs.triggers, stale=stale),
    ]
    merged = _merge(gathered)
    _drop_caused(merged, unpriced=unpriced)
    _fold_cliff(merged, cliff_keys(inputs.cliff))
    return ActionQueue(
        items=tuple(sorted(merged.values(), key=_rank_key)),
        feed_alarm=ledger.alarm,
        stale_mark=mark,
        breaches=tuple(standings.values()),
        review=status,
        compliance_rows=tuple(rows),
        roll_targets=inputs.roll_targets,
        next_roll=next_roll,
    )
