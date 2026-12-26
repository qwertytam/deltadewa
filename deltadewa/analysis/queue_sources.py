"""What each source puts in the action queue (9c.4, B1 and B2).

One function per source, each returning :class:`ActionItem`s and nothing
else; ranking, dedup and the headline are the builder's
(:mod:`deltadewa.analysis.action_queue`). Every reading a source grades was
graded before it got here: a compliance row's ``passes``, a roll's action, a
trigger's status. Nothing in this module compares a number to a band, so
there is one definition of "in policy" and the queue only reads it (#298).

**B2 (#483): the verdict lives here, not in** ``decision_matrix``.
:func:`combine_verdict` reads the compliance rows and the market-timing
verdict together, so a program-level ``MAINTAIN`` is never said while a
banded row fails, and the verdict itself stays the handbook's Part X.2 table.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.breach_escalation import (
    OUTSIDE_POLICY_WORD,
    BreachState,
    Lapse,
)
from deltadewa.analysis.breach_text import (
    CONVEXITY_FLOOR_KEY,
    breach_line,
    breach_reading,
    hedge_phrase,
)
from deltadewa.analysis.compliance import ComplianceStanding, HedgeDirection
from deltadewa.analysis.convexity_band import (
    COULD_NOT_BE_MEASURED,
    UNMEASURED_NOT_BREACHING,
)
from deltadewa.analysis.crash_repricing import is_expiry_reached
from deltadewa.analysis.decision_matrix import DecisionVerdict
from deltadewa.analysis.health import NO_LONG_PUTS_CLIFF_DAYS
from deltadewa.analysis.hedge_triggers import TriggerStatus
from deltadewa.analysis.history_health import HistoryCondition
from deltadewa.analysis.queue_items import (
    ActionItem,
    Choice,
    ItemSource,
    Level,
    Where,
)
from deltadewa.analysis.roll_planner import (
    RollAction,
    leg_action,
    leg_action_rank,
    leg_name,
    own_trigger,
    rally_review_unchecked,
    roll_by_day,
)
from deltadewa.analysis.roll_status import RollVerdict
from deltadewa.analysis.roll_target import target_line
from deltadewa.analysis.runs import (
    BREACH_MAY_BE_LONGER_NOTE,
    MAY_BE_LONGER_NOTE,
    RollMembers,
    RunStart,
    breach_key,
    describe_weeks,
    roll_key,
)
from deltadewa.analysis.sentences import Context, sentence
from deltadewa.analysis.vocabulary import say
from deltadewa.constants import OptionType
from deltadewa.formatters.values import (
    format_count,
    format_date,
    format_days,
    format_money,
    format_pct,
)
from deltadewa.portfolio.decisions import BreachChoice

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date

    from deltadewa.analysis.breach_escalation import BreachStanding
    from deltadewa.analysis.breach_text import BreachReading
    from deltadewa.analysis.compliance import IpsComplianceRow
    from deltadewa.analysis.decision_matrix import DecisionResult
    from deltadewa.analysis.health import ConvexityCliff
    from deltadewa.analysis.hedge_triggers import HedgeTriggerSet
    from deltadewa.analysis.history_health import HistoryHealth
    from deltadewa.analysis.monetization import MonetizationPlan
    from deltadewa.analysis.provenance import ProvenanceLedger
    from deltadewa.analysis.quarterly_review import ReviewStatus
    from deltadewa.analysis.roll_planner import LegAction, NextRoll
    from deltadewa.analysis.roll_status import (
        RollStatusRecord,
    )
    from deltadewa.analysis.roll_target import RollTarget
    from deltadewa.analysis.runs import Run
    from deltadewa.ips_config import IpsConvexity, IpsTriggers
    from deltadewa.portfolio.position import OptionPosition

__all__ = [
    "CONFLICT_KEY",
    "FEED_DOWN_KEY",
    "LAPSED_WORDS",
    "NOTHING_CHOSEN",
    "REFRESH_HOW",
    "cliff_items",
    "combine_verdict",
    "dividend_items",
    "expiry_items",
    "feed_items",
    "history_items",
    "market_items",
    "next_roll_words",
    "override_items",
    "review_items",
    "roll_items",
    "roll_members_by_item",
    "roll_now_keys",
    "snapshot_roll_keys",
    "trigger_items",
]

#: The one item two breached rows that pull opposite ways become (B2, step 5).
CONFLICT_KEY: Final = "breach:conflict"
#: The feed alarm's item, which subsumes what it causes.
FEED_DOWN_KEY: Final = "feed:down"

REFRESH_HOW: Final = (
    "Run the market-data refresh, then restart the app (docs/RUNBOOK.md "
    "sections 11 and 12)."
)


# ── Words ────────────────────────────────────────────────────────────────


def describe_leg(position: OptionPosition) -> str:
    """Name a leg as the pages do, with its side and expiry.

    The side because the legs of one structure roll as one item and a reader
    must tell the protective put from the leg sold against it; the expiry so
    two lots at one strike never read alike.
    """
    option = position.option
    return leg_name(
        position.quantity,
        option.option_type,
        option.strike_price,
        option.maturity_date,
    )


def next_roll_words(next_roll: NextRoll | None) -> str:
    """Say which roll "the next roll" is, from the one shared reading.

    The same :func:`~deltadewa.analysis.roll_planner.find_next_roll` the
    headline's countdown reads, so a decision's "at the next roll" and the
    "Next roll date" figure never name two rolls (B10 close-out).
    """
    return f" ({next_roll_label(next_roll)})"


def next_roll_label(next_roll: NextRoll | None) -> str:
    """Name the next roll: the legs and the day, with no brackets round it."""
    if next_roll is None:
        return "no roll is scheduled yet"
    label = " / ".join(describe_leg(leg) for leg in next_roll.legs)
    if next_roll.due_now or next_roll.by is None:
        return f"{label}, now"
    return f"{label}, by {format_date(next_roll.by)}"


def _longest(
    keys: Sequence[str],
    runs: Mapping[str, Run],
) -> Run | None:
    """Return the longest run among *keys*, starting at the earliest start.

    The longest, never the shortest: a standing breach beside a new one is
    not new (#492). Its unrecorded weeks are the longest run's own. ``None``
    when none of them has a run.
    """
    found = [runs[key] for key in keys if key in runs]
    if not found:
        return None
    longest = max(found, key=lambda run: run.weeks)
    return replace(longest, since=min(run.since for run in found))


# ── The position history (9d.3, #445) ───────────────────────────────────

#: What each degrading history condition asks: the item's verdict and how.
_HISTORY_ASKS: Final[dict[HistoryCondition, tuple[str, str]]] = {
    HistoryCondition.UNREADABLE: (
        "Repair the position history",
        (
            "Restore the file from the offsite backup (docs/RUNBOOK.md "
            "sections 7 and 12); do not edit it by hand. Record no trade "
            "until it reads."
        ),
    ),
    HistoryCondition.LOST: (
        "Restore the position history",
        (
            "Restore the file from the offsite backup (docs/RUNBOOK.md section "
            "7). Record no trade until it is back."
        ),
    ),
    HistoryCondition.NO_MARK: (
        "Restore the position history's marks",
        (
            "Restore marks.jsonl from the offsite backup (docs/RUNBOOK.md "
            "section 7); only if the history was never started, run "
            "python -m deltadewa.history_cli init (section 5.1). Record no "
            "trade until it is back."
        ),
    ),
    HistoryCondition.DUPLICATE: (
        "Remove a record held twice in the position history",
        (
            "Restore the file from the offsite backup (docs/RUNBOOK.md "
            "sections 7 and 12); do not edit it by hand. Record no trade "
            "until python -m deltadewa.history_cli check reads clean."
        ),
    ),
    HistoryCondition.UNEXPLAINED: (
        "Record the trade the position history is missing",
        (
            "Record it on /design with the Close, Settle or Roll form; "
            "python -m deltadewa.history_cli status lists every lot it cannot "
            "explain."
        ),
    ),
    HistoryCondition.MARK_LATE: (
        "Take the weekly mark",
        (
            "Check that the weekly digest ran; python -m deltadewa.history_cli "
            "mark takes today's mark (docs/RUNBOOK.md section 11)."
        ),
    ),
}


def history_items(health: HistoryHealth | None) -> list[ActionItem]:
    """Return one Do this item per kind of fault in the position history.

    The history is the one record that cannot be rebuilt, so every fault
    that degrades ``/health`` is Do this, and the digest's subject carries
    it while the digest still sends. A past gap and an unstarted history
    ask nothing (see :mod:`deltadewa.analysis.history_health`).
    """
    if health is None:
        return []
    items: list[ActionItem] = []
    for condition, (what, how) in _HISTORY_ASKS.items():
        found = [f for f in health.findings if f.condition is condition]
        if not found:
            continue
        items.append(
            ActionItem(
                key=f"history:{condition.name.lower()}",
                level=Level.DO,
                what=what,
                why="; ".join(finding.detail for finding in found),
                by=None,
                since=None,
                weeks=None,
                how=how,
                source=ItemSource.HISTORY,
                where=Where.BOOK_CHANGES,
            ),
        )
    return items


# ── Feed, overrides, dividend, market readings ───────────────────────────


def feed_items(ledger: ProvenanceLedger) -> list[ActionItem]:
    """Return the pricing feed's items: the alarm, and what is off the feed.

    The alarm is Do this; a lot nothing prices, a lot on an old quote among
    newer prices, and a resolver fault are Worth a look. None of the last
    three is the alarm: one thinly quoted lot would hold that up for weeks
    and hide a real outage.
    """
    items: list[ActionItem] = []
    alarm = ledger.alarm
    if alarm is not None:
        items.append(
            ActionItem(
                key=FEED_DOWN_KEY,
                level=Level.DO,
                what="Restore the pricing feed",
                why=alarm.sentence,
                by=None,
                since=None,
                weeks=None,
                how=REFRESH_HOW,
                source=ItemSource.FEED,
                where=Where.MARKET_DATA,
            ),
        )
    if ledger.unmeasured:
        count = len(ledger.unmeasured)
        lots = format_count(count, "lot")
        items.append(
            ActionItem(
                key="feed:unmeasured",
                level=Level.LOOK,
                what=f"Price {lots} the feed cannot price",
                why="; ".join(ledger.unmeasured),
                by=None,
                since=None,
                weeks=None,
                how=(
                    "Check the contract is listed on the chain, or give "
                    "the Market data panel's override a figure while it is "
                    "not."
                ),
                source=ItemSource.FEED,
                where=Where.MARKET_DATA,
            ),
        )
    if ledger.old_quotes is not None:
        items.append(
            ActionItem(
                key="feed:old-quotes",
                level=Level.LOOK,
                what="Check the lots priced on an old quote",
                why=ledger.old_quotes.sentence,
                by=None,
                since=None,
                weeks=None,
                how=(
                    "Run the market-data refresh; a thinly quoted contract "
                    "can stay old for weeks without the feed being down."
                ),
                source=ItemSource.FEED,
                where=Where.MARKET_DATA,
            ),
        )
    if ledger.faults:
        items.append(
            ActionItem(
                key="feed:fault",
                level=Level.LOOK,
                what="Look into a pricing fault",
                why="; ".join(ledger.faults),
                by=None,
                since=None,
                weeks=None,
                how="Read the server log for the fault named here.",
                source=ItemSource.FEED,
                where=Where.MARKET_DATA,
            ),
        )
    return items


def override_items(ledger: ProvenanceLedger) -> list[ActionItem]:
    """Return one item per active override.

    An override is an emergency tool: while one is active, the program prices
    on a number a person typed, and the feed's own number is shown beside it.
    Worth a look from the first day; Do this once it has stood
    ``review.override_max_age_days`` with no review keeping it.
    """
    return [
        ActionItem(
            key=f"override:{note.key}",
            level=Level.DO if note.due else Level.LOOK,
            what=(
                f"Review the override on {note.label}"
                if note.due
                else f"Check the override on {note.label}"
            ),
            why=(
                f"{note.sentence()} More than {format_days(note.max_age_days)} "
                "have passed since it was set or a review kept it."
                if note.due
                else note.sentence()
            ),
            by=None,
            since=note.set_at.date(),
            weeks=None,
            how=(
                "Clear it once the reason given no longer holds (the feed's "
                "figure is beside yours), on the Market data panel's override "
                "section; or keep it in the Quarterly review."
            ),
            source=ItemSource.OVERRIDE,
            where=Where.REVIEW if note.due else Where.MARKET_DATA,
        )
        for note in ledger.overrides
    ]


def dividend_items(ledger: ProvenanceLedger) -> list[ActionItem]:
    """Return the dividend item when its yield wants confirming.

    The dividend yield is the one pricing input a person types, and one that
    has an age. Worth a look once it is ``review.interval_days`` old; Do
    this past ``review.dividend_yield_max_age_days``.
    """
    dividend = ledger.dividend
    if dividend is None or not (dividend.due or dividend.coming_due):
        return []
    confirmed = (
        None if dividend.confirmed_at is None else dividend.confirmed_at.date()
    )
    by = (
        None
        if dividend.due or confirmed is None
        else confirmed + timedelta(days=dividend.max_age_days)
    )
    return [
        ActionItem(
            key="dividend:yield",
            level=Level.DO if dividend.due else Level.LOOK,
            what="Confirm the dividend yield",
            why=f"The yield is {dividend.detail}.",
            by=by,
            since=confirmed,
            weeks=None,
            how=(
                "Check it against the published figure, then confirm it in "
                "the Quarterly review."
            ),
            source=ItemSource.DIVIDEND,
            where=Where.REVIEW,
        ),
    ]


def review_items(
    status: ReviewStatus | None,
    error: str | None,
) -> list[ActionItem]:
    """Return the quarterly review's item, or the record that cannot be read.

    A record that cannot be read is said, and nothing in it is believed: no
    breach is called accepted on the strength of a file nothing could read.
    """
    if error is not None:
        return [
            ActionItem(
                key="review:record",
                level=Level.LOOK,
                what="Read the review record: it cannot be read",
                why=(f"{error} Until it can, no breach is shown as decided."),
                by=None,
                since=None,
                weeks=None,
                how=(
                    "Check exports/history/decisions.jsonl, or restore it "
                    "from the offsite backup (docs/RUNBOOK.md section 7)."
                ),
                source=ItemSource.REVIEW,
                where=Where.REVIEW,
            ),
        ]
    if status is None or status.level is Level.NOTHING:
        return []
    why = (
        "No quarterly review has been recorded."
        if status.last is None
        else (
            f"The last one was {format_date(status.last)}; the next fell "
            f"due {format_date(status.due)}."
        )
    )
    return [
        ActionItem(
            key="review:quarterly",
            level=status.level,
            what="Do the quarterly review",
            why=why,
            by=status.overdue_after if status.level is Level.LOOK else None,
            since=status.due,
            weeks=None,
            how=(
                "Open the Quarterly review on /design, check each part and "
                "confirm once (docs/quarterly-review.md)."
            ),
            source=ItemSource.REVIEW,
            where=Where.REVIEW,
        ),
    ]


def market_items(ledger: ProvenanceLedger) -> list[ActionItem]:
    """Return the stale market-readings item, or none.

    The VIX, term-structure and SKEW readings feed the timing verdict, which
    withholds itself on stale data; they do not price the book. So this is
    Worth a look, never the feed alarm.
    """
    note = ledger.market_readings_note
    if note is None:
        return []
    return [
        ActionItem(
            key="market:series",
            level=Level.LOOK,
            what="Refresh the market readings",
            why=note,
            by=None,
            since=None,
            weeks=None,
            how=REFRESH_HOW,
            source=ItemSource.MARKET,
            where=Where.MARKET_ENVIRONMENT,
        ),
    ]


# ── Compliance and the verdict (B2) ──────────────────────────────────────


def _monetize_how(plan: MonetizationPlan | None) -> str:
    """Say what taking gains asks, from the schedule that fires."""
    if plan is None or plan.recommended_cumulative_sell_pct <= 0:
        return (
            "Take gains: no schedule step asks for a sale yet; the "
            "Monetization panel shows the steps."
        )
    return (
        "Sell into strength: the schedule asks for about "
        f"{format_pct(plan.recommended_cumulative_sell_pct, of=None, places=0)}"
        f" of the long puts (about {format_money(plan.value_to_harvest)})."
    )


def _how(
    direction: HedgeDirection,
    decision: DecisionResult | None,
    plan: MonetizationPlan | None,
    next_roll: NextRoll | None = None,
    *,
    chosen: bool = False,
) -> str:
    """Return how to act on a direction, the market verdict supplying it.

    Under a choice (*chosen*, the Act text) it is what Act does. On the
    item itself it is conditional, so a line beside "Do now." never reads as
    an order to trade now when the act waits for a roll or for cheaper
    protection (#677).
    """
    verdict = None if decision is None else decision.verdict
    roll = next_roll_words(next_roll)
    if direction is HedgeDirection.REDUCE:
        if verdict is DecisionVerdict.MONETIZE:
            return _monetize_how(plan)
        if chosen:
            return (
                "Trim at the next roll, not now. "
                f"That roll: {next_roll_label(next_roll)}."
            )
        return f"If you trim, do it at the next roll{roll}, not now."
    if verdict is DecisionVerdict.AVOID:
        if chosen:
            return "Wait for cheaper protection, then add."
        return "If you wait for cheaper protection, add the hedge then."
    if verdict is DecisionVerdict.BUY:
        return "Add to the hedge now: protection is not expensive."
    if chosen:
        return f"Add to the hedge at the next roll{roll}, or sooner."
    return f"If you add, do it at the next roll{roll}, or sooner."


def _act_by(
    direction: HedgeDirection,
    decision: DecisionResult | None,
    next_roll: NextRoll | None,
) -> date | None:
    """Return the day an Act is due: the next roll's, when Act waits for it.

    The one date the headline's countdown reads (:func:`find_next_roll`), so
    a decision is due now and its action by this day, never two dates for
    one thing (#677). Taking gains, waiting for cheaper protection and
    adding now are not timed by a roll, so they have none.
    """
    verdict = None if decision is None else decision.verdict
    if direction is HedgeDirection.REDUCE:
        timed = verdict is not DecisionVerdict.MONETIZE
    else:
        timed = verdict not in {DecisionVerdict.AVOID, DecisionVerdict.BUY}
    if not timed or next_roll is None or next_roll.due_now:
        return None
    return next_roll.by


def _sized(act: str, rows: Sequence[IpsComplianceRow]) -> str:
    """Follow *act* with how big a change each row needs, where said."""
    return " ".join([act, *(row.remedy for row in rows if row.remedy)])


def _may_be_longer(
    rows: Sequence[IpsComplianceRow],
    runs: Mapping[str, Run],
) -> list[str]:
    """Name the breached rows whose run stopped where it could not be read."""
    return [
        row.metric
        for row in rows
        if (run := runs.get(breach_key(row.metric))) is not None
        and run.may_be_longer
    ]


#: Where the operator looks to see what acting on a convexity shortfall by
#: rolling would mean. The shortfall is queued here once, never per leg (#564).
ROLL_PLAN_NOTE: Final = (
    "The Roll plan shows which legs, if any, would roll up if you act on "
    "convexity"
)


def _short_of_convexity(rows: Sequence[IpsComplianceRow]) -> bool:
    """Whether a row can be acted on by rolling strikes up."""
    return any(
        row.direction is HedgeDirection.ADD
        and row.band_key == CONVEXITY_FLOOR_KEY
        for row in rows
    )


def _sentences(parts: Sequence[str]) -> str:
    """Join sentences, closing the last."""
    joined = ". ".join(part.rstrip(".") for part in parts if part)
    return f"{joined}." if joined else ""


def _breach_why(
    rows: Sequence[IpsComplianceRow],
    runs: Mapping[str, Run],
    *extra: str,
    roll_note: bool = True,
) -> str:
    """Say what a reader should weigh beside the readings.

    The readings themselves are the item's :attr:`ActionItem.readings`.
    *extra* is said first (why a decision is needed, the market verdict that
    joined the item), then where rolling would apply, unless a choice says it,
    then, if a run may be longer than counted, that.
    """
    notes = list(extra)
    if roll_note and _short_of_convexity(rows):
        notes.append(ROLL_PLAN_NOTE)
    short = _may_be_longer(rows, runs)
    if short:
        # "This row" means nothing in an item that holds several.
        notes.append(
            BREACH_MAY_BE_LONGER_NOTE
            if len(rows) == 1
            else (
                f"The count for {', '.join(short)} may be longer than shown: "
                "it stops at an earlier week in which that row was "
                "unmeasured, or was not tracked."
            ),
        )
    return _sentences(notes)


def stood_day(since: date, start: RunStart) -> str:
    """Say the day a run began: the date, or the first digest on record.

    A run counts weekly digests, so a start that is only the oldest digest
    says so (#678): it may have begun earlier.
    """
    if start is RunStart.FIRST_DIGEST:
        return sentence(
            "queue.first_digest_day",
            context=Context.DETAIL,
            date=since,
        )
    return format_date(since)


def _row_run(run: Run) -> str:
    """Say one row's run: its start and week, or "new" where it only began.

    A run in its first week began this week, and says how it is new; every
    longer one says the day it began (#666).
    """
    weeks = describe_weeks(run.weeks, run.unrecorded_weeks, start=run.start)
    if run.weeks == 1:
        return weeks
    return f"since {stood_day(run.since, run.start)}, {weeks}"


def _item_readings(
    rows: Sequence[IpsComplianceRow],
    runs: Mapping[str, Run],
) -> tuple[BreachReading, ...]:
    """Return each row's reading, with its run only where the runs differ.

    One run for all of them is said once, by the item (#593).
    """
    found = [runs.get(breach_key(row.metric)) for row in rows]
    differ = len({0 if run is None else run.weeks for run in found}) > 1
    return tuple(
        breach_reading(
            row,
            run=(_row_run(run) if differ and run is not None else ""),
        )
        for row, run in zip(rows, found, strict=True)
    )


def _oldest_first(
    rows: Sequence[IpsComplianceRow],
    runs: Mapping[str, Run],
) -> list[IpsComplianceRow]:
    """Order breached rows longest run first, then by name.

    The item names each row with its own week, and a reader should meet the
    oldest breach first. It also means the item reads, and is keyed, the same
    whatever order the rows arrived in.
    """

    def age(row: IpsComplianceRow) -> int:
        run = runs.get(breach_key(row.metric))
        return 0 if run is None else run.weeks

    return sorted(rows, key=lambda row: (-age(row), row.metric))


def _joined_verdict(
    direction: HedgeDirection,
    decision: DecisionResult | None,
) -> tuple[str, ...]:
    """Return the market verdict's own reason when it joined the item.

    A MONETIZE verdict joins a REDUCE item and supplies its *how*; its reason
    comes with it, so the item does not say less than the verdict did.
    """
    if (
        direction is HedgeDirection.REDUCE
        and decision is not None
        and decision.verdict is DecisionVerdict.MONETIZE
    ):
        return (f"Market timing: {decision.rationale}",)
    return ()


#: Why a recorded decision stopped holding, in a reader's words.
LAPSED_WORDS: Final = {
    Lapse.REVIEW_MISSED: "its review date passed and no review renewed it",
    Lapse.BAND_CHANGED: "the band in ips.yaml has changed since",
    Lapse.OTHER_SIDE: "the row has since broken the other edge of its band",
    Lapse.WORSE: "the reading has since moved materially further outside",
}


def _ladder_notes(
    rows: Sequence[IpsComplianceRow],
    standings: Mapping[str, BreachStanding],
) -> tuple[str, ...]:
    """Say what an earlier decision on these rows came to."""
    notes: list[str] = []
    for row in rows:
        standing = standings.get(row.metric)
        if standing is None or standing.decision is None:
            continue
        decided = format_date(standing.decision.decided_at)
        if standing.state is BreachState.ACT_OVERDUE:
            notes.append(
                f"{row.metric}: {say(BreachState.ACT_OVERDUE)}. You decided "
                f"on {decided} to act by "
                f"{format_date(standing.decision.act_by)}, and it is still "
                f"{OUTSIDE_POLICY_WORD}",
            )
        elif standing.lapse is not None:
            notes.append(
                f"The decision of {decided} on {row.metric} no longer holds: "
                f"{LAPSED_WORDS[standing.lapse]}",
            )
    return tuple(notes)


def _needs_decision(
    rows: Sequence[IpsComplianceRow],
    standings: Mapping[str, BreachStanding],
) -> bool:
    """Whether any of these rows has reached the ladder's decision step."""
    return any(
        row.metric in standings and standings[row.metric].needs_decision
        for row in rows
    )


#: What Act says of its effect on every reading it has no figure for (#662):
#: it names the three, never "the other readings".
NOT_WORKED_OUT: Final = (
    "This page does not work out its effect on convexity, vega or the net loss"
)

#: What a decision item says happens when nothing is chosen.
NOTHING_CHOSEN: Final = (
    "If you choose nothing, the book does not change, and this stays under "
    f"{say(Level.DO)} with its week count growing."
)

_RESTRUCTURE_LABEL: Final = "Restructure the hedge"


def _restructure_choice(*, candidates_priced: bool) -> Choice:
    """Return the choice to change the structure, and whether it can be costed.

    The Ladder composer prices a structure against the same bands, on
    candidates the chain supplies. With none priced, the choice says it
    cannot be costed (#662) rather than point at a tool that has no figure.
    """
    if not candidates_priced:
        return Choice(
            _RESTRUCTURE_LABEL,
            "Cannot be costed: the candidates are not priced. Record it in "
            "the review as Act.",
        )
    return Choice(
        _RESTRUCTURE_LABEL,
        "Not costed here; the Ladder composer prices a structure against the "
        "same bands. Record it in the review as Act.",
    )


def _act_cost(
    direction: HedgeDirection | None,
    decision: DecisionResult | None,
) -> str:
    """Say what acting costs *now*, before what it does (B10 close-out).

    The trim's own figure ("about $X a year less theta") is what acting
    *does*, not what it costs, and a reader took it for the cost.
    """
    if direction is None:
        return (
            "Trading cost now: it depends on the band; adding costs premium, "
            "trimming at a roll costs nothing today"
        )
    if direction is HedgeDirection.ADD:
        return "Trading cost now: the premium of the protection added"
    if decision is not None and decision.verdict is DecisionVerdict.MONETIZE:
        return "Trading cost now: the protection you sell"
    return "Trading cost now: nothing today"


def _act_choice(
    label: str,
    act: str,
    rows: Sequence[IpsComplianceRow],
    cost: str,
) -> Choice:
    """Return the choice to trade, with what each row says it would take."""
    remedies = [row.remedy for row in rows if row.remedy]
    parts = [cost, act, *remedies]
    short = _short_of_convexity(rows)
    if short:
        parts.append(ROLL_PLAN_NOTE)
    if not remedies:
        parts.append(NOT_WORKED_OUT)
    elif short:
        # A row's remedy speaks for its own trade, not for a roll.
        parts.append(
            "This page does not work out what a roll for convexity does to "
            "the other readings",
        )
    return Choice(label, _sentences(parts))


def _amend_choice(rows: Sequence[IpsComplianceRow]) -> Choice:
    """Return the choice to change a band in the policy."""
    keys = ", ".join(row.band_key for row in rows if row.band_key is not None)
    return Choice(
        f"{say(BreachChoice.AMEND)} a band",
        f"No cash. Change {keys or 'the band'} in ips.yaml with a written "
        "rationale; the breach stands until the new band is loaded and the "
        "app restarted.",
    )


def _accept_choice() -> Choice:
    """Return the choice to live with a breach until the next review."""
    return Choice(
        f"{say(BreachChoice.ACCEPT)} until the next review is overdue",
        "Nothing to pay now. The row still reads "
        f"{say(ComplianceStanding.FAIL)}, marked "
        f"{say(BreachState.ACCEPTED)}.",
    )


def _group_item(  # pylint: disable=too-many-arguments  # one keyword each, all read from the one verdict
    direction: HedgeDirection,
    rows: Sequence[IpsComplianceRow],
    *,
    decision: DecisionResult | None,
    plan: MonetizationPlan | None,
    runs: Mapping[str, Run],
    stale: bool,
    standings: Mapping[str, BreachStanding],
    beside: Sequence[str],
    next_roll: NextRoll | None = None,
) -> ActionItem:
    """Return the one item for breached rows that all point one way (B2).

    Each row is named with its own week, and the item's weeks are the
    longest, so a standing breach beside a new one never reads as new (#492).
    Once any of them has reached the ladder's decision step, the item asks
    for a decision and spells out the choices (9c.6).
    """
    rows = _oldest_first(rows, runs)
    keys = [breach_key(row.metric) for row in rows]
    longest = _longest(keys, runs)
    needed = _needs_decision(rows, standings)
    readings = _item_readings(rows, runs)
    phrase = hedge_phrase(readings)
    title = (
        f"{say(BreachState.DECISION_NEEDED)}: the hedge {phrase}"
        if needed
        else f"Add to the hedge: it {phrase}"
        if direction is HedgeDirection.ADD
        else f"Reduce the hedge: it {phrase}"
    )
    act = _how(direction, decision, plan, next_roll, chosen=True)
    return ActionItem(
        key=(
            keys[0]
            if len(keys) == 1
            else "breach:" + "+".join(sorted(row.metric for row in rows))
        ),
        level=Level.DO,
        what=title,
        why=_breach_why(
            rows,
            runs,
            *_joined_verdict(direction, decision),
            *_ladder_notes(rows, standings),
            *beside,
            roll_note=not needed,
        ),
        by=None,
        since=None if longest is None else longest.since,
        weeks=None if longest is None else longest.weeks,
        unrecorded_weeks=0 if longest is None else longest.unrecorded_weeks,
        start=(RunStart.COUNTED if longest is None else longest.start),
        how=(
            ""
            if needed
            else _sized(_how(direction, decision, plan, next_roll), rows)
        ),
        act_by=_act_by(direction, decision, next_roll) if needed else None,
        source=ItemSource.BREACH,
        where=Where.REVIEW if needed else Where.COMPLIANCE,
        stale=stale,
        needs_decision=needed,
        readings=readings,
        choices=(
            (
                _act_choice(
                    say(BreachChoice.ACT),
                    act,
                    rows,
                    _act_cost(direction, decision),
                ),
                _amend_choice(rows),
                _accept_choice(),
            )
            if needed
            else ()
        ),
        default=NOTHING_CHOSEN if needed else "",
    )


def _conflict_item(
    rows: Sequence[IpsComplianceRow],
    *,
    runs: Mapping[str, Run],
    stale: bool,
    standings: Mapping[str, BreachStanding],
    beside: Sequence[str],
    candidates_priced: bool = True,
) -> ActionItem:
    """Return the one decision-needed item for rows pulling opposite ways.

    No precedence chooses silently: this structure cannot satisfy both bands,
    and which to give up is the operator's decision (B2, step 5). It asks
    from the first week.
    """
    rows = _oldest_first(rows, runs)
    keys = [breach_key(row.metric) for row in rows]
    longest = _longest(keys, runs)
    readings = _item_readings(rows, runs)
    return ActionItem(
        key=CONFLICT_KEY,
        level=Level.DO,
        what=(
            f"{say(BreachState.DECISION_NEEDED)}: the hedge "
            f"{hedge_phrase(readings)}"
        ),
        why=_breach_why(
            rows,
            runs,
            "These bands pull opposite ways, so this structure cannot "
            "meet them all",
            *_ladder_notes(rows, standings),
            *beside,
            roll_note=False,
        ),
        by=None,
        since=None if longest is None else longest.since,
        weeks=None if longest is None else longest.weeks,
        unrecorded_weeks=0 if longest is None else longest.unrecorded_weeks,
        start=(RunStart.COUNTED if longest is None else longest.start),
        how="",
        source=ItemSource.BREACH,
        where=Where.REVIEW,
        stale=stale,
        needs_decision=True,
        readings=readings,
        choices=(
            _act_choice(
                "Act on one band",
                "Move the hedge one way",
                rows,
                _act_cost(None, None),
            ),
            _restructure_choice(candidates_priced=candidates_priced),
            _amend_choice(rows),
            _accept_choice(),
        ),
        default=NOTHING_CHOSEN,
    )


def _held_item(
    row: IpsComplianceRow,
    standing: BreachStanding,
    *,
    decision: DecisionResult | None,
    plan: MonetizationPlan | None,
    runs: Mapping[str, Run],
    stale: bool,
    next_roll: NextRoll | None = None,
) -> ActionItem:
    """Return the item for a row that follows a recorded decision.

    Accepted: one quiet line, which asks nothing and still says the row is
    outside policy. Acting or amending: still Do this, ranked below what
    has not been decided.
    """
    recorded = standing.decision
    if recorded is None or row.direction is None:  # pragma: no cover
        msg = f"{row.metric}: a held row has no decision"
        raise ValueError(msg)
    key = breach_key(row.metric)
    run = runs.get(key)
    decided = format_date(recorded.decided_at)
    why = _breach_why(
        [row],
        runs,
        f"Decided {decided}: {recorded.reason}",
        f"Revisit if: {recorded.revisit_if}",
    )
    by = None
    deferred = standing.state is not BreachState.ACCEPTED
    if standing.state is BreachState.ACCEPTED:
        level = Level.NOTHING
        what = (
            f"{row.metric} {OUTSIDE_POLICY_WORD}, {say(BreachState.ACCEPTED)} "
            f"{decided}; review "
            "quarterly"
        )
        accepted = sentence(
            "review.accepted_until",
            context=Context.CARD,
            date=recorded.review_by,
        )
        how = (
            f"{say(Level.NOTHING)} before then. {accepted} The next review is "
            "overdue that day. Each Monday's digest checks whether it has "
            "got worse."
        )
    elif standing.state is BreachState.ACTING:
        level, by = Level.DO, recorded.act_by
        what = (
            f"{row.metric} still {OUTSIDE_POLICY_WORD}: "
            f"{say(BreachState.ACTING)}"
        )
        how = _sized(_how(row.direction, decision, plan, next_roll), [row])
    else:
        level = Level.DO
        what = (
            f"{row.metric} still {OUTSIDE_POLICY_WORD}: "
            f"{say(BreachState.AMENDING)}"
        )
        how = (
            f"Change {row.band_key} in ips.yaml with a written rationale, "
            "then rebuild and restart (docs/RUNBOOK.md section 4)."
        )
    return ActionItem(
        key=key,
        level=level,
        what=what,
        why=why,
        by=by,
        since=None if run is None else run.since,
        weeks=None if run is None else run.weeks,
        unrecorded_weeks=0 if run is None else run.unrecorded_weeks,
        start=(RunStart.COUNTED if run is None else run.start),
        how=how,
        source=ItemSource.BREACH,
        where=Where.REVIEW,
        stale=stale,
        deferred=deferred,
        readings=tuple(
            replace(
                reading,
                accepted=(
                    recorded.decided_at.date()
                    if standing.state is BreachState.ACCEPTED
                    else None
                ),
            )
            for reading in _item_readings([row], runs)
        ),
    )


def _no_direction_item(
    row: IpsComplianceRow,
    *,
    runs: Mapping[str, Run],
    stale: bool,
) -> ActionItem:
    """Return the item for a breached row with no side to name.

    The only such row is crash convexity with no convexity policy loaded: a
    missing policy, not a band the book is on the wrong side of. It casts no
    vote, and it is still something to do.
    """
    key = breach_key(row.metric)
    run = runs.get(key)
    return ActionItem(
        key=key,
        level=Level.DO,
        what=f"Fix {row.metric}: {say(BreachState.BREACH)}",
        why=" ".join(
            part
            for part in (
                row.action or breach_line(breach_reading(row)),
                BREACH_MAY_BE_LONGER_NOTE
                if run is not None and run.may_be_longer
                else "",
            )
            if part
        ),
        by=None,
        since=None if run is None else run.since,
        weeks=None if run is None else run.weeks,
        unrecorded_weeks=0 if run is None else run.unrecorded_weeks,
        start=(RunStart.COUNTED if run is None else run.start),
        how="Load the missing policy in ips.yaml, then restart the app.",
        source=ItemSource.BREACH,
        where=Where.COMPLIANCE,
        stale=stale,
    )


def _measure_item(
    rows: Sequence[IpsComplianceRow],
    *,
    stale: bool,
) -> ActionItem:
    """Return the item for rows whose reading could not be taken.

    Unmeasured is not breaching and not a pass (#433): it never votes, and it
    is never read as a pass either, so it is an item of its own.
    """
    names = ", ".join(row.metric for row in rows)
    what = (
        f"Find out why {rows[0].metric} {COULD_NOT_BE_MEASURED}"
        if len(rows) == 1
        else f"Find out why {len(rows)} IPS metrics {COULD_NOT_BE_MEASURED}"
    )
    return ActionItem(
        key="measure:compliance",
        level=Level.LOOK,
        what=what,
        why=f"{names}: {UNMEASURED_NOT_BREACHING}",
        by=None,
        since=None,
        weeks=None,
        how="Read each row's note on the compliance strip for the cause.",
        source=ItemSource.MEASURE,
        where=Where.COMPLIANCE,
        stale=stale,
    )


def _monetize_item(
    decision: DecisionResult,
    plan: MonetizationPlan | None,
    *,
    stale: bool,
) -> ActionItem:
    """Return the Worth-a-look item for a MONETIZE verdict on its own.

    A judgement call the operator may decline, so it is never Do this (#494).
    The monetization steps that fire are its *how*.
    """
    return ActionItem(
        key="timing:monetize",
        level=Level.LOOK,
        what="Consider taking gains (monetize)",
        why=decision.rationale,
        by=None,
        since=None,
        weeks=None,
        how=_monetize_how(plan),
        source=ItemSource.TIMING,
        where=Where.MONETIZATION,
        stale=stale,
    )


def combine_verdict(
    rows: Sequence[IpsComplianceRow],
    decision: DecisionResult | None,
    *,
    plan: MonetizationPlan | None = None,
    runs: Mapping[str, Run],
    stale: bool = False,
    standings: Mapping[str, BreachStanding] | None = None,
    next_roll: NextRoll | None = None,
    candidates_priced: bool = True,
) -> tuple[ActionItem, ...]:
    """Read every compliance row and the market verdict as one answer (B2).

    The rule, from the design note:

    1. Each **failing** row votes: ADD (convexity or vega below its floor) or
       REDUCE (convexity or vega above its ceiling, carry over budget). The
       direction was set where the row's ``passes`` was decided, never
       re-derived here.
    2. **Unmeasured rows never vote** (#433). They are one item of their own.
    3. No failing row: MONETIZE is a Worth-a-look item; MAINTAIN, BUY and
       AVOID add nothing.
    4. All voting rows point **one way**: one Do-this item naming every row.
       The market verdict supplies the *how*.
    5. Voting rows point **opposite ways**: one decision-needed item, at
       once. No precedence chooses silently.
    6. A program-level MAINTAIN is therefore never said while a banded row
       fails: with a failing row there is always a Do-this item.

    A MONETIZE verdict joins a REDUCE item, whose *how* it supplies; beside
    an ADD item or a conflict it would contradict, so it stays its own item.

    **The ladder (9c.6)** changes how a failing row is asked about, never
    whether it fails. A row that follows a recorded decision leaves the
    votes and is an item of its own: a quiet line when accepted, Do this
    when it is being acted on or its band amended. The other rows vote as
    above, and ask for a decision once any of them has reached that step.

    Args:
        rows: The IPS compliance rows.
        decision: The market-timing verdict, or ``None`` when there is none.
        plan: The monetization plan, for what selling would look like.
        runs: Each breached row's run, by ``breach:<metric>``.
        stale: Whether the prices are past the feed limit.
        standings: Each breached row's place on the ladder, by metric.
        next_roll: The roll "at the next roll" means, so an act text names it.
        candidates_priced: Whether the chain prices a candidate, so a
            restructure can be costed (#662).

    Returns:
        The items, in no particular order.

    """
    standings = {} if standings is None else standings
    failing = [row for row in rows if row.passes is False]
    items = [
        _no_direction_item(row, runs=runs, stale=stale)
        for row in failing
        if row.direction is None
    ]
    sided = [row for row in failing if row.direction is not None]
    held = [
        row
        for row in sided
        if row.metric in standings and standings[row.metric].held
    ]
    items += [
        _held_item(
            row,
            standings[row.metric],
            decision=decision,
            plan=plan,
            runs=runs,
            stale=stale,
            next_roll=next_roll,
        )
        for row in held
    ]
    voting = [row for row in sided if row not in held]
    beside = tuple(
        f"{row.metric} is also {OUTSIDE_POLICY_WORD}, with a decision recorded"
        for row in held
    )
    directions = {row.direction for row in voting if row.direction is not None}
    reduced = False
    if len(directions) > 1:
        items.append(
            _conflict_item(
                voting,
                runs=runs,
                stale=stale,
                standings=standings,
                beside=beside,
                candidates_priced=candidates_priced,
            ),
        )
    elif directions:
        direction = next(iter(directions))
        reduced = direction is HedgeDirection.REDUCE
        items.append(
            _group_item(
                direction,
                voting,
                decision=decision,
                plan=plan,
                runs=runs,
                stale=stale,
                standings=standings,
                beside=beside,
                next_roll=next_roll,
            ),
        )
    unmeasured = [row for row in rows if row.passes is None]
    if unmeasured:
        items.append(_measure_item(unmeasured, stale=stale))
    if (
        decision is not None
        and decision.verdict is DecisionVerdict.MONETIZE
        and not reduced
    ):
        items.append(_monetize_item(decision, plan, stale=stale))
    return tuple(items)


# ── Rolls and expiries ───────────────────────────────────────────────────


def _expired(record: RollStatusRecord, as_of: date) -> bool:
    """Whether a lot has reached its expiry on the program's day *as_of*.

    The boundary the Settle form's unsettled-expiry prompt uses
    (:func:`~deltadewa.analysis.crash_repricing.is_expiry_reached`), judged on
    the program's day, not on the valuation date the app was seeded with at
    boot: an app left running past midnight must not call a lot a live roll
    here and an expired one there.
    """
    return is_expiry_reached(
        record.position.option.maturity_date.date(),
        valuation_date=datetime.combine(as_of, time.min),
    )


def _structures(
    records: Sequence[RollStatusRecord],
    as_of: date,
) -> dict[str, list[RollStatusRecord]]:
    """Group live roll records by the item they roll as, in book order.

    Legs sharing a structure tag roll as one trade, so they are one item;
    a leg standing alone is its own. Expired legs are not rolled, they are
    settled, and are :func:`expiry_items`'.
    """
    groups: dict[str, list[RollStatusRecord]] = {}
    for record in records:
        if _expired(record, as_of):
            continue
        key = roll_key(
            record.position.structure_id,
            record.position.position_id,
        )
        groups.setdefault(key, []).append(record)
    return groups


def _lot_keys(legs: Sequence[RollStatusRecord]) -> tuple[str, ...]:
    return tuple(roll_key(None, leg.position.position_id) for leg in legs)


def roll_members_by_item(
    records: Sequence[RollStatusRecord],
    as_of: date,
    *,
    regrouped: Mapping[str, date],
) -> dict[str, RollMembers]:
    """Return the lots behind each roll item, for its week count (#571).

    Args:
        records: One roll status per priced leg.
        as_of: The program's day.
        regrouped: The latest day each lot was tagged or untagged, by id.

    """
    members: dict[str, RollMembers] = {}
    for key, legs in _structures(records, as_of).items():
        entered = [leg.position.entry_date for leg in legs]
        changed = [
            regrouped[leg.position.position_id]
            for leg in legs
            if leg.position.position_id in regrouped
        ]
        members[key] = RollMembers(
            lot_keys=_lot_keys(legs),
            held_since=(
                None
                if any(day is None for day in entered)
                else min(day.date() for day in entered if day is not None)
            ),
            regrouped=max(changed, default=None),
        )
    return members


def snapshot_roll_keys(
    records: Sequence[RollStatusRecord],
    triggers: IpsTriggers,
    as_of: date,
) -> tuple[str, ...]:
    """Return what a week records of its ROLL NOW items (#571).

    Each item's key and its lots' own keys, so that a later week can follow
    the lots when the item's name has changed.
    """
    structures = _structures(records, as_of)
    keys: dict[str, None] = {}
    for key in roll_now_keys(records, triggers, as_of):
        keys.update(dict.fromkeys((key, *_lot_keys(structures[key]))))
    return tuple(keys)


#: Actions that ask nothing of the reader on their own.
_QUIET: Final = frozenset(
    {RollAction.HOLD, RollAction.CHECKED, RollAction.ON_BREACH},
)


def _window_day(action: LegAction) -> int:
    """Order two ROLL BY actions: the earlier window is the more urgent."""
    return (
        0 if action.window_opens is None else -action.window_opens.toordinal()
    )


def _decided(
    legs: Sequence[RollStatusRecord],
    triggers: IpsTriggers,
) -> LegAction | None:
    """Return the most urgent action among a structure's legs, or ``None``.

    Two legs at one urgency are separated by their dates: of two ROLL BYs,
    the earlier window is the structure's, so the deadline shown is the first
    one that falls due, never whichever leg is listed first.
    """
    scored = [
        (leg_action_rank(record, ips_triggers=triggers), decided)
        for record in legs
        if (decided := leg_action(record, ips_triggers=triggers)) is not None
    ]
    if not scored:
        return None
    return max(scored, key=lambda pair: (pair[0], _window_day(pair[1])))[1]


def _unchecked(
    legs: Sequence[RollStatusRecord],
    triggers: IpsTriggers,
) -> LegAction | None:
    """Return a leg's action when its REVIEW condition could not be checked.

    A rally REVIEW whose own condition could not be evaluated (#471) says so
    in its rationale and is HOLD, which a sibling's CHECKED must not hide.
    """
    for record in legs:
        if rally_review_unchecked(record):
            return leg_action(record, ips_triggers=triggers)
    return None


def _unplanned(
    legs: Sequence[RollStatusRecord],
    triggers: IpsTriggers,
) -> list[RollStatusRecord]:
    """Return the legs a trigger of their own fired on, with no action."""
    return [
        record
        for record in legs
        if own_trigger(record) is not None
        and leg_action(record, ips_triggers=triggers) is None
    ]


def roll_now_keys(
    records: Sequence[RollStatusRecord],
    triggers: IpsTriggers,
    as_of: date,
) -> tuple[str, ...]:
    """Return the item key of every structure whose action is ROLL NOW.

    The one reading of "ROLL NOW" the queue's Do-this items, its runs and the
    weekly snapshot's ``roll_now_keys`` all take, so the three cannot name
    different legs.
    """
    keys: list[str] = []
    for key, legs in _structures(records, as_of).items():
        decided = _decided(legs, triggers)
        if decided is not None and decided.action is RollAction.ROLL_NOW:
            keys.append(key)
    return tuple(keys)


def _roll_item(  # pylint: disable=too-many-locals  # one item built from the action, its run and its siblings
    key: str,
    legs: Sequence[RollStatusRecord],
    decided: LegAction,
    *,
    unchecked: LegAction | None,
    unplanned: Sequence[RollStatusRecord],
    run: Run | None,
    stale: bool,
    how: str,
) -> ActionItem | None:
    """Return the item for a decided action, or ``None`` when it asks nothing.

    ROLL NOW is Do this; ROLL BY, DELAY and a REVIEW whose condition could not
    be checked are Worth a look. HOLD and CHECKED ask nothing, and nothing
    here makes ROLL BY, DELAY or CHECKED Do this (#472). A leg of the structure
    that is graded for a roll but has no action of its own is named in the
    reason, so its verdict is not lost behind its sibling's.
    """
    label = " / ".join(describe_leg(leg.position) for leg in legs)
    action = decided.action
    reason = decided.rationale
    if action is RollAction.ROLL_NOW:
        level, what, by = Level.DO, f"Roll {label} now", None
    elif action is RollAction.ROLL_BY:
        by = (
            None
            if decided.window_opens is None
            else roll_by_day(decided.window_opens)
        )
        level, what = Level.LOOK, f"Roll {label}"
        if by is not None and by != decided.window_opens:
            # Two dates would otherwise read as two answers.
            reason = (
                f"{reason} The date it is due by is the last session before "
                "the window's opening day."
            )
    elif action is RollAction.DELAY:
        level, what, by = Level.LOOK, f"Roll {label} later (deferred)", None
    elif action in _QUIET and unchecked is not None:
        level, what, by = Level.LOOK, f"Review {label}", None
        reason = unchecked.rationale
    else:
        return None
    if unplanned:
        names = ", ".join(describe_leg(leg.position) for leg in unplanned)
        reason = (
            f"{reason} A trigger has also fired on a leg with no action of its "
            f"own, which rolls with this structure: {names}."
        )
    if run is not None and run.may_be_longer:
        reason = f"{reason} {MAY_BE_LONGER_NOTE}"
    return ActionItem(
        key=key,
        level=level,
        what=what,
        why=reason,
        by=by,
        since=None if run is None else run.since,
        weeks=None if run is None else run.weeks,
        unrecorded_weeks=0 if run is None else run.unrecorded_weeks,
        start=(RunStart.COUNTED if run is None else run.start),
        how=how,
        source=ItemSource.ROLL,
        where=Where.ROLL_PLAN,
        stale=stale,
    )


def _unplanned_item(
    key: str,
    unplanned: Sequence[RollStatusRecord],
    *,
    stale: bool,
) -> ActionItem:
    """Return the item for a leg graded for a roll with no action of its own.

    A short put or a call graded ROLL or REVIEW has no standalone roll, and
    the badge alone said nothing to do (#495).
    """
    label = " / ".join(describe_leg(leg.position) for leg in unplanned)
    return ActionItem(
        key=key,
        level=Level.LOOK,
        what=f"No standalone roll for {label}: decide with its structure",
        why=next(
            reading.reason
            for record in unplanned
            if (reading := own_trigger(record)) is not None
        ),
        by=None,
        since=None,
        weeks=None,
        how=(
            "The Roll plan makes no recommendation for this leg on its own; "
            "read why there, and decide with whatever it is held against."
        ),
        source=ItemSource.ROLL,
        where=Where.ROLL_PLAN,
        stale=stale,
    )


def _how_to_roll(
    key: str,
    legs: Sequence[RollStatusRecord],
    targets: Mapping[str, RollTarget] | None,
) -> str:
    """Say what doing a roll looks like, with the later expiry's figures.

    The figures are the Roll plan's own (:func:`~deltadewa.analysis.
    roll_target.target_line`): nothing is priced or sized here.
    """
    target = None if targets is None else targets.get(key)
    if target is not None:
        return (
            f"{target_line(target)} The Roll plan shows the carry; then "
            "place the roll on /design."
        )
    flagged = any(
        record.time_trigger.verdict in {RollVerdict.REVIEW, RollVerdict.ROLL}
        for record in legs
    )
    if targets is None and flagged:
        return (
            "The later expiry's figures could not be worked out; see the log."
            " Choose the expiry yourself, then place the roll on /design."
        )
    return (
        "Open the Roll plan for the target strike and the cost of rolling, "
        "then place the roll on /design."
    )


def roll_items(
    records: Sequence[RollStatusRecord],
    triggers: IpsTriggers,
    as_of: date,
    *,
    runs: Mapping[str, Run],
    stale: bool,
    targets: Mapping[str, RollTarget] | None,
) -> list[ActionItem]:
    """Return one item per structure that asks something of the reader.

    Legs of one structure roll as one item, keyed by its tag (else the leg),
    so a spread is never two items and two expiries at one strike are never
    one. The structure's action is its most urgent leg's, and the earliest
    date among legs at the same urgency.
    """
    items: list[ActionItem] = []
    for key, legs in _structures(records, as_of).items():
        decided = _decided(legs, triggers)
        unplanned = _unplanned(legs, triggers)
        item = (
            None
            if decided is None
            else _roll_item(
                key,
                legs,
                decided,
                unchecked=_unchecked(legs, triggers),
                unplanned=unplanned,
                run=runs.get(key),
                stale=stale,
                how=_how_to_roll(key, legs, targets),
            )
        )
        if item is None and unplanned:
            item = _unplanned_item(key, unplanned, stale=stale)
        if item is not None:
            items.append(item)
    return items


def expiry_items(
    records: Sequence[RollStatusRecord],
    as_of: date,
) -> list[ActionItem]:
    """Return one Do-this item per expiry date with lots left to settle.

    A lot at or past its expiry is still in the book until a settlement is
    recorded. Lots expiring the same day are one item.
    """
    by_date: dict[date, list[RollStatusRecord]] = {}
    for record in records:
        if _expired(record, as_of):
            expiry = record.position.option.maturity_date.date()
            by_date.setdefault(expiry, []).append(record)
    items: list[ActionItem] = []
    for expiry, legs in sorted(by_date.items()):
        lots = format_count(len(legs), "lot")
        names = ", ".join(describe_leg(leg.position) for leg in legs)
        items.append(
            ActionItem(
                key=f"expiry:{expiry.isoformat()}",
                level=Level.DO,
                what=f"Settle {lots} that expired {format_date(expiry)}",
                why=f"Still in the book past expiry: {names}.",
                by=None,
                since=expiry,
                weeks=None,
                how=(
                    "Record each settlement on /design's Settle form; the "
                    "expired lot is priced at its intrinsic value until then."
                ),
                source=ItemSource.EXPIRY,
                where=Where.TRADES,
            ),
        )
    return items


# ── Cliff and triggers ───────────────────────────────────────────────────


def cliff_keys(cliff: ConvexityCliff | None) -> frozenset[str]:
    """Return the roll items the runway is measured from."""
    if cliff is None:
        return frozenset()
    return frozenset(
        roll_key(leg.structure_id, leg.position_id) for leg in cliff.nearest
    )


def cliff_items(
    cliff: ConvexityCliff | None,
    convexity: IpsConvexity,
    *,
    as_of: date,
) -> list[ActionItem]:
    """Return the convexity-cliff item when the runway is short.

    The runway is the days until the nearest long put enters the high-gamma
    window, where its convexity decays quickly. At or under
    ``convexity.cliff_review_days`` it is Worth a look, and its deadline is
    the date the runway ends.
    """
    if (
        cliff is None
        or cliff.days == NO_LONG_PUTS_CLIFF_DAYS
        or cliff.days > convexity.cliff_review_days
    ):
        return []
    days = cliff.days
    names = " and ".join(
        leg_name(leg.quantity, OptionType.PUT, leg.strike, leg.expiry)
        for leg in cliff.nearest
    )
    if days == 0:
        # The reading clamps at zero once a long put is inside the window, so
        # zero means "already there", not "arrives today".
        return [
            ActionItem(
                key="cliff:runway",
                level=Level.LOOK,
                what=(
                    f"Plan the roll: the {names} is already inside its "
                    "high-gamma window"
                ),
                why=(
                    "It is the nearest long put. Inside that window its "
                    "convexity decays quickly, so every day held costs more "
                    "of it."
                ),
                by=None,
                since=None,
                weeks=None,
                how=(
                    "Roll it; the Convexity cliff panel shows how far inside "
                    "the window the book is."
                ),
                source=ItemSource.CLIFF,
                where=Where.CONVEXITY_CLIFF,
            ),
        ]
    entry = as_of + timedelta(days=days)
    return [
        ActionItem(
            key="cliff:runway",
            level=Level.LOOK,
            what=f"Plan the roll before the cliff: runway {format_days(days)}",
            why=(
                f"The {names}, the nearest long put, enters its high-gamma "
                f"window on {format_date(entry)}. Its convexity decays "
                "quickly there."
            ),
            by=entry,
            since=None,
            weeks=None,
            how=(
                "Roll before that date; the Convexity cliff panel shows the "
                "runway."
            ),
            source=ItemSource.CLIFF,
            where=Where.CONVEXITY_CLIFF,
        ),
    ]


def trigger_items(
    triggers: HedgeTriggerSet | None,
    *,
    stale: bool,
) -> list[ActionItem]:
    """Return an item for each rebalance trigger that has reached ACTION.

    Only the delta and gamma triggers: theta, expiry and rally repeat what
    carry and roll already say, so queueing them would say it twice.
    """
    if triggers is None:
        return []
    return [
        ActionItem(
            key=f"trigger:{name}",
            level=Level.LOOK,
            what=f"Review the {reading.label.lower()} trigger",
            why=reading.reason,
            by=None,
            since=None,
            weeks=None,
            how=(
                "If you rebalance, bring the hedge back inside its band; "
                "the Hedge triggers panel shows the reading and its "
                "threshold. The outer line is not a policy limit, so this "
                "can wait."
            ),
            source=ItemSource.TRIGGER,
            where=Where.HEDGE_TRIGGERS,
            stale=stale,
        )
        for name, reading in (
            ("delta", triggers.delta),
            ("gamma", triggers.gamma),
        )
        if reading.status is TriggerStatus.ACTION
    ]
