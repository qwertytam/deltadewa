"""Headless, deterministic weekly digest — the M2.6 report entrypoint.

Usage::

    python -m deltadewa.reporting.weekly_report [--as-of YYYY-MM-DD]
        [--export-dir exports] [--ips-path config/ips.yaml]
        [--period-label "Week of 2026-08-05"]

Assembles the same ``ProgramReport`` the notebook builds, but **leads with
what changed since last week** — verdict crossings, band exits, staleness —
rather than repeating a near-identical report 52 times a year.
``build_weekly_digest`` also enriches the embedded report's own §4 Return
Framing with the week's carry cost alongside the cumulative figure since
the first snapshot (see ``weekly_snapshot.py`` for why that cumulative
figure is carry cost, not premium paid — the latter is a stock, not a
flow, and would double-count or miss cash entirely across a roll), so a
single week of pure theta doesn't read as a loss story on its own — and so
it renders once, in the report, not a second time in this lede (Issue
#171).

Locked policy: **send stamped-stale, never silently skip.** One feed alarm
(``analysis.pricing_resolution.feed_alarm``, the rule the pages' header and
``/health`` read too) prefixes the headline with ``PRICING FEED DOWN (n
sessions)``, opens the digest with its sentence, and marks §6 and §7 "on
prices n sessions old". Section 3 always carries the freshness header's
sentence, stale or not. When **nothing** is priced the digest is a short
notice saying so and what to do: it is still written, sent and
heartbeat-pinged, so an unpriced week is never a silent one. It writes no
snapshot, because there is nothing to compare.

Only ``main()``'s ``--as-of`` default reads the wall clock; everything
downstream is a pure function of its arguments, which is what makes the
golden-file test possible.

With ``--send-email``, the digest is also sent over SMTP
(``deltadewa.reporting.email_smtp``), reading ``SMTP_HOST``,
``SMTP_PORT``, ``SMTP_USERNAME``, ``SMTP_PASSWORD``, ``REPORT_EMAIL_TO``,
``REPORT_EMAIL_FROM`` from the environment — any standard SMTP relay
works, so switching providers is a config change, not a code change.
The optional ``REPORT_EMAIL_FROM_NAME`` (#319, Batch 6) sets a friendlier
display name on the From header without changing the actual sending
address; see :func:`_from_header`. This is opt-in (default off) so
building the digest never requires mail credentials — only the cron line
that actually wants delivery passes the flag. A missing/invalid env var
or a failed send both exit **2**, distinct from the **1** used when the
report itself was refused: at that
point the report files are already written successfully, and a delivery
failure must never look like exit-0 success. On a confirmed send,
``DIGEST_HEARTBEAT_URL`` (``deltadewa.heartbeat``) is pinged — the *only*
path that pings it, per the dead-man's-switch design: a missing weekly
email is exactly the kind of silence that gets rationalised as "quiet
week," so it must alarm rather than ping regardless.

**#364 — the digest build is guarded, start to finish.** Everything from
loading ``ProgramState`` through rendering the markdown/html strings
(:func:`build_and_render`) can raise on an input this module does not
control — a corrupt state file, a provider outage, a malformed pricing
input, a repricing edge case. Before #364 that raise was unguarded: it took
the whole cron job down with an unhandled traceback, which is also silence
from the operator's chair, indistinguishable from the job never having run.
A blast-radius audit (R-a.3) later found that the original guard, though it
covered :func:`build_and_render`, still left ``ProgramState.load()`` ahead
of it exposed — Python's bare default exit on an uncaught exception is
``1``, indistinguishable from ``_EXIT_REFUSED``'s documented meaning of a
clean, expected refusal. ``main()`` now wraps the whole sequence — state
load through render — on failure prints and logs the exception, writes **no
files at all** (not even a partial one — next week's digest must still
compare against last week's real snapshot, not a corrupt or missing one),
sends a plain-language failure alert when ``--send-email`` was requested,
and exits **3**. See :func:`_send_build_failure_alert` and
``heartbeat.py``'s module docstring for why this path never pings the
heartbeat either.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from email.utils import formataddr
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Final, TypeVar

from deltadewa import __version__
from deltadewa.analysis import (
    GRADABLE_VERDICTS,
    CrashShock,
    PortfolioAnalyzer,
    RollVerdict,
    assess_market_environment,
    build_provenance_ledger,
    compute_crash_convexity,
    verdict_reason,
)
from deltadewa.analysis.book_changes import (
    PeriodTrades,
    describe_roll,
    trades_in_period,
)
from deltadewa.analysis.convexity_band import NOT_MEASURED
from deltadewa.analysis.drawdown import grade_crash_loss
from deltadewa.analysis.hedge_triggers import (
    HedgeTriggerReason,
    HedgeTriggerThresholds,
    TriggerStatus,
    rally_reason,
    worst_rally_from_entry,
)
from deltadewa.analysis.maturity import MaturityBuckets
from deltadewa.analysis.priced_book import lots_not_priced
from deltadewa.analysis.pricing_resolution import (
    FeedAlarm,
    feed_alarm,
    stale_verdict_mark,
)
from deltadewa.analysis.queue_items import (
    ActionQueue,
    Level,
    convexity_waits_on,
)
from deltadewa.analysis.queue_sources import REFRESH_HOW, snapshot_roll_keys
from deltadewa.analysis.roll_planner import (
    ROLL_IF_ADDING,
    leg_action_label,
    leg_action_rank,
    leg_reason,
    unplanned_note,
)
from deltadewa.analysis.runs import WEEK_DAYS, roll_key
from deltadewa.analysis.sentences import Context, sentence
from deltadewa.analysis.vocabulary import (
    leg_word,
    legend_lines,
    say,
    terms_in,
    words_in,
)
from deltadewa.clock import (
    describe_stamp,
    program_now,
    program_trading_date,
)
from deltadewa.formatters.values import (
    format_count,
    format_date,
    format_index,
)
from deltadewa.heartbeat import ping
from deltadewa.history_cli import MarkOutcome, take_mark
from deltadewa.marketdata import read_only_provider_for
from deltadewa.reporting.compliance_sections import (
    compliance_sentence,
)
from deltadewa.reporting.digest_glance import (
    Glance,
    Unavailable,
    build_glance,
    glance_html,
    glance_markdown,
    glance_unavailable_html,
    glance_unavailable_markdown,
)
from deltadewa.reporting.email_smtp import (
    EmailDeliveryError,
    EmailMessage,
    SmtpConfig,
    send_email,
)
from deltadewa.reporting.headline_numbers import (
    build_headline_numbers,
    valuation_day_line,
)
from deltadewa.reporting.history_check import (
    assess_program_history,
    recorded_counts,
)
from deltadewa.reporting.page_readings import PageReadings
from deltadewa.reporting.program_report import (
    HTML_STYLE,
    ProgramReport,
    RealizedCarrySection,
    RealizedStatus,
    build_program_report,
    build_realized_carry_section,
    render_html_body,
    render_markdown,
)
from deltadewa.reporting.queue_inputs import assemble_queue
from deltadewa.reporting.queue_render import (
    on_breach_sentence,
    queue_html,
    queue_lines_html,
    queue_lines_markdown,
    queue_markdown,
)
from deltadewa.reporting.report_files import report_path, report_url
from deltadewa.reporting.weekly_snapshot import (
    SnapshotChange,
    SnapshotDiff,
    WeeklySnapshot,
    diff_snapshots,
    read_snapshot_history,
    snapshot_dir,
    snapshot_from_report,
)
from deltadewa.state import ProgramState

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import tzinfo

    from deltadewa.analysis.history_health import HistoryHealth
    from deltadewa.analysis.queue_items import QueueOutcome
    from deltadewa.analysis.roll_status import RollStatusRecord
    from deltadewa.analysis.roll_target import RollTarget
    from deltadewa.analysis.vocabulary import Term
    from deltadewa.history_store import HistoryRecords
    from deltadewa.ips_config import IpsConfig, IpsTriggers
    from deltadewa.reporting.headline_numbers import HeadlineNumber
    from deltadewa.reporting.weekly_snapshot import SnapshotRead

_logger = logging.getLogger(__name__)

_T = TypeVar("_T")

_DEFAULT_EXPORT_DIR = Path("exports")
_DEFAULT_IPS_PATH = Path("config/ips.yaml")
# Stamped on the boundary marks this job takes (#313, #355). Not passed to
# ProgramState.load: this job never saves the book, and that label is for
# the process that does.
_WRITER_LABEL: Final[str] = "weekly_report"
_DEFAULT_ELAPSED_DAYS: Final[int] = 7  # nominal week, first run, at most

_ROLL_SEVERITY: Final[dict[str, int]] = {
    "HOLD": 0,
    "MONITOR": 1,
    "REVIEW": 2,
    "ROLL": 3,
}
#: What the snapshot stores as the worst roll verdict when no leg has one,
#: one word per reason so a book with nothing held never reads as one whose
#: every leg is past maturity or one that nothing prices.
_NO_POSITIONS_ROLL_VERDICT: Final[str] = "no positions"
_ALL_EXPIRED_ROLL_VERDICT: Final[str] = "all legs expired"
_NOTHING_PRICED_ROLL_VERDICT: Final[str] = "nothing priced"

#: The per-leg table's Action cell for a leg the plan makes no
#: recommendation for, or that has no active trigger (#461).
_NO_ACTION: Final[str] = "\u2014"

_EXIT_OK: Final[int] = 0
_EXIT_REFUSED: Final[int] = 1
_EXIT_SEND_FAILED: Final[int] = 2
_EXIT_BUILD_FAILED: Final[int] = 3

_SMTP_HOST_ENV_VAR: Final[str] = "SMTP_HOST"
_SMTP_PORT_ENV_VAR: Final[str] = "SMTP_PORT"
_SMTP_USERNAME_ENV_VAR: Final[str] = "SMTP_USERNAME"
_SMTP_PASSWORD_ENV_VAR: Final[str] = "SMTP_PASSWORD"  # ruff: ignore[hardcoded-password-string] -- var name, not a credential
_REPORT_EMAIL_TO_ENV_VAR: Final[str] = "REPORT_EMAIL_TO"
_REPORT_EMAIL_FROM_ENV_VAR: Final[str] = "REPORT_EMAIL_FROM"
_DIGEST_HEARTBEAT_ENV_VAR: Final[str] = "DIGEST_HEARTBEAT_URL"

# #319 (Batch 6b) — the footer for the non-technical reader.
_REPORT_EMAIL_FROM_NAME_ENV_VAR: Final[str] = "REPORT_EMAIL_FROM_NAME"
_DEFAULT_FROM_DISPLAY_NAME: Final[str] = "Weekly Hedge Digest"
_BIND_ADDR_ENV_VAR: Final[str] = "BIND_ADDR"
# compose.yaml's app service, both `ports:` and DELTADEWA_PORT.
_MONITOR_PORT: Final[int] = 8050
_CONTINUITY_ANNEX_URL: Final[str] = (
    "https://qwertytam.github.io/deltadewa-handbook/part-7/continuity-planning/"
)
# The jargon is glossed once, in deltadewa.analysis.vocabulary.TERMS, which
# the pages' word key prints too. The digest explains a term when it printed
# it, and points the first few at the section that carries the figure, which
# a full digest always renders (see docs/continuity-annex.md for what the
# whole program can be trusted for).
_SECTION_POINTERS: Final[dict[str, str]] = {
    "Theta": "§1 Cost, above",
    "Convexity": "§2 Protection, above",
    "IPS": "§6 IPS Compliance",
}


@dataclass(frozen=True)
class RollLegRow:
    """One leg's roll standing, ready to render (#374).

    A rendering-ready triple rather than the ``RollStatusRecord`` itself, so
    the two renderers below stay pure string work and the digest never
    reaches back into the analysis layer to format a number.

    Attributes:
        word: What every surface says of the leg (``vocabulary.leg_word``):
            ``EXPIRED``, the plan's action, or a dash (#583).
        leg: ``"PUT 4150"`` — the same label ``/monitor`` uses.
        reason: The plain-language reason from
            ``roll_status.verdict_reason``.
        action: The roll plan's action for the leg in the plan's own words
            (``"ROLL BY 2026-10-23"``), from ``roll_planner.
            leg_action_label``; ``None`` for a leg with no recommendation
            or no active trigger (#461).

    """

    word: str
    leg: str
    reason: str
    action: str | None = None
    rolls_to: str | None = None


def _rolls_to(
    record: RollStatusRecord,
    targets: Mapping[str, RollTarget] | None,
) -> str | None:
    """Say where a time roll moves this leg, from the queue's own targets.

    The costs and counts are in the item above; this is the leg's own expiry
    and strike. ``None`` for a leg that does not move out.
    """
    position = record.position
    if targets is None:
        flagged = record.time_trigger.verdict in {
            RollVerdict.REVIEW,
            RollVerdict.ROLL,
        }
        return "later expiry not worked out" if flagged else None
    target = targets.get(
        roll_key(position.structure_id, position.position_id),
    )
    if target is None:
        return None
    strike = next(
        (
            leg.strike
            for leg in target.legs
            if leg.position_id == position.position_id
        ),
        None,
    )
    if target.expiry is None or strike is None:
        return f"later expiry {NOT_MEASURED}: {target.gap}"
    return f"{format_date(target.expiry)} at {format_index(strike)}"


def _roll_leg_rows(
    records: Sequence[RollStatusRecord],
    ips_triggers: IpsTriggers | None = None,
    targets: Mapping[str, RollTarget] | None = None,
) -> tuple[RollLegRow, ...]:
    """Build one row per leg, in portfolio order.

    Every leg, not just the worst one. The crossing line above reports the
    *change*; this reports the *standing state*, which is the division the
    rest of the digest already uses — and it is what lets a reader act
    without separately opening ``/monitor`` (#374).
    """
    return tuple(
        RollLegRow(
            word=leg_word(record, _leg_action(record, ips_triggers)),
            leg=_leg_label(record),
            reason=_with_note(
                _leg_reason(record, ips_triggers),
                unplanned_note(record, records),
            ),
            action=_leg_action(record, ips_triggers),
            rolls_to=(
                None if ips_triggers is None else _rolls_to(record, targets)
            ),
        )
        for record in records
    )


def _with_note(reason: str, note: str | None) -> str:
    """Add the plan's "nothing for this leg" beside its reason (#495)."""
    return reason if note is None else f"{reason}. {note}"


def _leg_reason(
    record: RollStatusRecord,
    ips_triggers: IpsTriggers | None,
) -> str:
    """Return the reason beside a leg's verdict and action (#461).

    The action's own trigger where it differs from the verdict's (see
    ``roll_planner.leg_reason``); the verdict's reason without the IPS.
    """
    if ips_triggers is None:
        return verdict_reason(record)
    return leg_reason(record, ips_triggers=ips_triggers)


def _leg_action(
    record: RollStatusRecord,
    ips_triggers: IpsTriggers | None,
) -> str | None:
    """Return the plan's action for one leg, or ``None`` without the IPS.

    ``ips_triggers`` is ``None`` only for a caller assembling a digest from
    records alone (the golden test); ``build_and_render`` always passes it,
    and a test pins that.
    """
    if ips_triggers is None:
        return None
    return leg_action_label(record, ips_triggers=ips_triggers)


def _leg_label(record: RollStatusRecord) -> str:
    """Name one leg the way both dashboards do: ``"PUT 4150"``."""
    option = record.position.option
    return f"{option.option_type.value} {format_index(option.strike_price)}"


def _worst_roll_record(
    records: Sequence[RollStatusRecord],
    ips_triggers: IpsTriggers | None = None,
) -> RollStatusRecord | None:
    """Return the record carrying the worst roll verdict, or ``None``.

    Returns the *record*, not the verdict word (#374): the digest needs
    which leg and why, and everything but the word used to be discarded
    right here.

    Only gradable verdicts are considered. ``EXPIRED`` has no severity by
    design (#373) — an expired leg is gone, not urgent, and ranking it
    would let it dominate the headline over a real roll. Expired legs are
    reported through ``expired_leg_count`` instead, which crosses in its
    own right so a book whose only live leg expires cannot read as though
    the trigger resolved itself.

    The verdict decides which leg is worst; an action is never ranked
    *against* a verdict, so a ROLL BY leg cannot outrank a ROLL leg. Legs
    tied at the worst verdict are separated by how urgent the roll plan's
    action for each is (#461): two REVIEW legs, one ``CHECKED`` and one
    ``ROLL BY``, name the dated one, not whichever is listed first. Without
    ``ips_triggers`` there is no action to compare and the tie is left to
    portfolio order.

    Ties that remain break on portfolio order — the first record wins. That
    has to be stable: two legs at ROLL that swapped places week to week would
    manufacture a phantom crossing out of an unchanged book.
    """
    gradable = [
        record for record in records if record.verdict in GRADABLE_VERDICTS
    ]
    if not gradable:
        return None

    def rank(record: RollStatusRecord) -> tuple[int, int]:
        action = (
            -1
            if ips_triggers is None
            else leg_action_rank(record, ips_triggers=ips_triggers)
        )
        return _ROLL_SEVERITY[record.verdict.value], action

    return max(gradable, key=rank)


def _no_verdict_word(
    records: Sequence[RollStatusRecord],
    unpriced_lots: int,
) -> str:
    """Say why no leg has a roll verdict this week, in one stored word."""
    if records:
        # Every verdict but EXPIRED is gradable, so a book with legs and no
        # worst one has only expired legs.
        return _ALL_EXPIRED_ROLL_VERDICT
    if unpriced_lots:
        return _NOTHING_PRICED_ROLL_VERDICT
    return _NO_POSITIONS_ROLL_VERDICT


def _expired_leg_count(records: Sequence[RollStatusRecord]) -> int:
    """Count legs already past maturity (#373)."""
    return sum(1 for record in records if record.verdict is RollVerdict.EXPIRED)


# ── Pure assembly ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class WeeklyDigest:
    """A fully assembled weekly digest: report, baseline, and the diff.

    Attributes:
        report: The underlying Part VII ``ProgramReport``.
        snapshot: This week's ``WeeklySnapshot`` (the new baseline).
        diff: Comparison against the prior snapshot (or the first-run case).
        roll_legs: Every leg's roll standing, in portfolio order (#374) —
            the state behind ``snapshot.worst_roll_verdict``, which is a
            one-word reduction over all of them.
        queue: The action queue (9c.4): every Do-this and Worth-a-look
            item, ranked, or why there is none. It is the subject line's
            source and the digest's first section; ``NO ACTION`` is not a
            word the digest says (#494).
        weekly_carry_cost: This period's carry (theta) cost in dollars.
        elapsed_days: Days this ``weekly_carry_cost`` was integrated over
            (actual gap to the prior snapshot, or a nominal week on the
            first run).
        numbers: The five headline numbers (9c.5), as ``/monitor`` prints
            them; empty only for a digest assembled without them. They are in
            the full report, not the digest's four zones.
        glance: Zone 2: the five Tier-1 readings and the Tier-2 line, each
            with last week's value (12b.2), or why they could not be built.
            ``None`` is a digest assembled without them, which says so.
        trades: The trades that took effect since the prior snapshot, or why
            they could not be read; ``None`` when there is no history to read.
        report_linked: Whether the full report was written, so the digest may
            link to it.
        backup_heartbeat_warning: Human-readable caveat when
            ``ops/backup-exports.sh``'s last heartbeat ping failed, or
            ``None`` when it's unconfigured, unavailable, or last
            succeeded (#252). See ``_read_backup_heartbeat_warning``.

    """

    report: ProgramReport
    snapshot: WeeklySnapshot
    diff: SnapshotDiff
    queue: QueueOutcome
    weekly_carry_cost: float
    elapsed_days: int
    roll_legs: tuple[RollLegRow, ...] = ()
    backup_heartbeat_warning: str | None = None
    numbers: tuple[HeadlineNumber, ...] = ()
    glance: Glance | Unavailable | None = None
    trades: PeriodTrades | Unavailable | None = None
    report_linked: bool = True

    @property
    def headline(self) -> str:
        """The one-line subject: the queue's headline."""
        return self.queue.headline()


def _recorded_roll_now_keys(
    records: Sequence[RollStatusRecord],
    triggers: IpsTriggers,
    as_of: date,
) -> tuple[str, ...] | None:
    """Return the snapshot's ROLL NOW keys, or ``None`` if they cannot be read.

    ``None`` is "not recorded", which a later run counts and says may be
    longer. It is never a raise: this runs outside the queue's own guard, and
    a raise here would cost the week its digest, its snapshot and its
    heartbeat (the same reasoning as :func:`_take_weekly_mark`).
    """
    try:
        return snapshot_roll_keys(records, triggers, as_of)
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception("weekly_report: reading the ROLL NOW keys FAILED")
        return None


def build_weekly_digest(  # pylint: disable=too-many-arguments,too-many-locals  # every argument is a distinct input the caller supplies; the function is pure assembly
    *,
    report: ProgramReport,
    roll_records: Sequence[RollStatusRecord],
    queue: QueueOutcome,
    history: Sequence[WeeklySnapshot] = (),
    as_of: date,
    rally: HedgeTriggerReason | None = None,
    worst_rally_pct: float | None = None,
    backup_heartbeat_warning: str | None = None,
    realized: RealizedCarrySection | None = None,
    ips_triggers: IpsTriggers | None = None,
    numbers: Sequence[HeadlineNumber] = (),
    history_records: HistoryRecords | None = None,
    glance: Glance | Unavailable | None = None,
    trades: PeriodTrades | Unavailable | None = None,
) -> WeeklyDigest:
    """Pure assembly: report + roll records + history -> a WeeklyDigest.

    No I/O, no clock — every input is supplied by the caller, which is what
    makes this deterministic and what the golden-file test calls directly.
    ``rally``/``worst_rally_pct`` are the handbook Rule 2 book-level
    reading (#297), computed by the caller from the portfolio the same way
    ``roll_records`` is — this function never touches a portfolio. Omitting
    them yields ``UNAVAILABLE``, which is honest: a digest assembled
    without the reading has not measured it.

    ``backup_heartbeat_warning`` is no exception: ``main()`` reads it from
    disk (see ``_read_backup_heartbeat_warning``) and passes the resulting
    string (or ``None``) in here — this function still does no I/O of its
    own. Defaults to ``None`` so every existing caller, including the
    golden-file test, is unaffected.

    ``history`` is every prior snapshot, oldest first (see
    ``load_snapshot_history``); the prior snapshot is ``history[-1]`` when
    non-empty. The queue was built from the same history (see
    :func:`~deltadewa.reporting.queue_inputs.assemble_queue`), which is what
    lets it say how many consecutive weeks each item has stood. Defaults to
    ``()`` — the first-run case.

    ``queue`` is the action queue, built by the caller from the same
    state the report was (``build_and_render``); this function only carries
    it. Its headline is the digest's subject.

    Requires ``report.decision`` to be set — ``build_program_report``
    always populates it, so this is only reachable from a hand-built
    ``ProgramReport`` that skipped it. Raising here, rather than silently
    reading a placeholder verdict, is what makes "the digest always
    carries a real decision verdict" true by construction rather than by
    every caller remembering to set one (#307).

    Also enriches ``report``'s ``ReturnFramingSection`` with the same
    weekly-carry figures computed here (Issue #171): before this, the
    digest's own lede stated the real carry-consumption numbers in prose
    while the embedded ``ProgramReport`` two sections further down still
    rendered ``PENDING`` — a genuine contradiction inside one document.
    Populating the report's own fields instead makes it the single place
    those numbers render; the lede no longer repeats them.

    ``ips_triggers`` is what lets each leg's row (and the snapshot's worst
    leg) carry the roll plan's action and date (#461). Without it the rows
    carry none, which is honest: the action is a decision under the IPS, and
    a digest assembled without the IPS has not made it.

    ``realized`` is §4's realized-carry section from the position history
    (#313), assembled by the caller (``build_and_render`` reads the
    history; this function still does no I/O). ``None``, the default,
    keeps the theta-only framing, which is what every caller built
    without a history (including the golden-file test) gets.
    """
    if report.decision is None:
        msg = (
            "build_weekly_digest requires report.decision to be set — "
            "build_program_report always populates it."
        )
        raise ValueError(msg)

    prior_snapshot = history[-1] if history else None
    worst_roll_record = _worst_roll_record(roll_records, ips_triggers)
    # A queue that could not be built has no targets to give.
    roll_legs = _roll_leg_rows(
        roll_records,
        ips_triggers,
        queue.roll_targets if isinstance(queue, ActionQueue) else None,
    )
    worst_roll = (
        worst_roll_record.verdict.value
        if worst_roll_record is not None
        else _no_verdict_word(roll_records, report.cost.unpriced_lots)
    )
    # The running total is integrated week by week, so it can only cover
    # weeks that priced every lot: after one that did not, it starts again.
    carried = prior_snapshot is not None and not prior_snapshot.unpriced_lots
    if prior_snapshot is None:
        # A first run counts a nominal week, but not days before the history
        # began: nothing was held then, so no theta was spent (#648).
        elapsed_days = _DEFAULT_ELAPSED_DAYS
        if realized is not None and realized.history_start is not None:
            elapsed_days = min(
                elapsed_days,
                max((as_of - realized.history_start).days, 0),
            )
    else:
        elapsed_days = max((as_of - prior_snapshot.as_of).days, 0)
    if prior_snapshot is not None and carried:
        carry_since = prior_snapshot.carry_since
        prior_cumulative = prior_snapshot.cumulative_carry_cost
    else:
        # This run's days are in the total, so the total starts where they
        # do, not on the day of the run (#555).
        carry_since = as_of - timedelta(days=elapsed_days)
        prior_cumulative = 0.0

    # Only a cost is consumed: a week that earned theta spent nothing, and
    # must not be added to the running total as if it had (#588).
    weekly_carry_cost = (
        max(-report.cost.total_theta_annual, 0.0) / 365.0 * elapsed_days
    )
    cumulative_carry_cost = prior_cumulative + weekly_carry_cost

    enriched_report = replace(
        report,
        return_framing=replace(
            report.return_framing,
            weekly_carry_cost=weekly_carry_cost,
            elapsed_days=elapsed_days,
            cumulative_carry_cost=cumulative_carry_cost,
            cumulative_since=carry_since,
            premium_paid_point_in_time=report.protection.premium_paid,
            cumulative_restarted=prior_snapshot is not None and not carried,
            realized=realized,
        ),
    )

    snapshot = snapshot_from_report(
        enriched_report,
        decision_verdict=report.decision.verdict,
        worst_roll_verdict=worst_roll,
        worst_roll_leg=(
            _leg_label(worst_roll_record)
            if worst_roll_record is not None
            else None
        ),
        worst_roll_reason=(
            _leg_reason(worst_roll_record, ips_triggers)
            if worst_roll_record is not None
            else None
        ),
        worst_roll_action=(
            _leg_action(worst_roll_record, ips_triggers)
            if worst_roll_record is not None
            else None
        ),
        # Every leg at ROLL NOW, not just the worst one's action: the worst leg
        # is chosen by verdict first, so a short leg graded ROLL (no action)
        # can outrank a long put at ROLL NOW (#472). ``None`` without the IPS:
        # no action was decided, which is not "no leg at ROLL NOW".
        roll_now_keys=(
            None
            if ips_triggers is None
            else _recorded_roll_now_keys(roll_records, ips_triggers, as_of)
        ),
        expired_leg_count=_expired_leg_count(roll_records),
        history_records=history_records,
        rally_status=(
            rally.status.value
            if rally is not None
            else TriggerStatus.UNAVAILABLE.value
        ),
        worst_rally_pct=worst_rally_pct,
        carry_since=carry_since,
        cumulative_carry_cost=cumulative_carry_cost,
    )
    return WeeklyDigest(
        report=enriched_report,
        snapshot=snapshot,
        diff=_diff_or_say(prior_snapshot, snapshot),
        queue=queue,
        roll_legs=roll_legs,
        weekly_carry_cost=weekly_carry_cost,
        elapsed_days=elapsed_days,
        backup_heartbeat_warning=backup_heartbeat_warning,
        numbers=tuple(numbers),
        glance=glance,
        trades=trades,
    )


# ── Rendering ────────────────────────────────────────────────────────────


def _monitor_url() -> str | None:
    """Resolve this deployment's dashboard bookmark, or ``None``.

    Built from ``BIND_ADDR`` (RUNBOOK.md §10) — the only address this
    specific droplet is actually reachable at over Tailscale, and already
    read by the ``jobs`` container via ``env_file: .env`` (compose.yaml),
    so this needs no new configuration. ``None`` (never a loopback guess)
    when unset: a partner clicking a dead ``127.0.0.1`` link is worse
    than the plain-text fallback :func:`_footer_facts` uses instead.
    """
    bind_addr = os.environ.get(_BIND_ADDR_ENV_VAR)
    if not bind_addr:
        return None
    return f"http://{bind_addr}:{_MONITOR_PORT}/monitor"


def _term_fact(term: Term, *, sections: bool) -> str:
    """Say a glossary line: the term, its gloss and, where it has one, where.

    The digest has no sections to point at: they are in the full report.
    """
    pointer = _SECTION_POINTERS.get(term.word) if sections else None
    where = "" if pointer is None else f" ({pointer})"
    return f"{term.word}: {term.gloss}{where}."


def _footer_facts(
    *,
    glossary: bool = True,
    legend: bool = True,
    printed: str = "",
    sections: bool = True,
) -> tuple[str, ...]:
    """Facts appended to the digest footer, one per line (#319, Batch 6).

    Everything here is either always true (the version, the dashboard) or,
    with *glossary*, explains a term by pointing at a section (Cost,
    Protection, IPS Compliance) that a full digest renders — see
    :data:`~deltadewa.analysis.vocabulary.TERMS`. A message with no sections
    (the unpriced notice, the build-failure alert) passes ``glossary=False``,
    so it never points a reader at something that is not there. A tuple,
    not a hardcoded string, so a further fact can be added without
    restructuring this function or its callers.

    With *legend*, the three levels the queue ranks by are explained, in the
    words the pages use (9c.5); a message with no queue passes ``False``.

    With *glossary*, every status word the registry holds that *printed* (the
    digest's own text) says is explained once, in the registry's gloss, so
    the glossary cannot fall behind the words a digest prints. With
    *sections* false the glossary points at no section, for a message whose
    sections are in another document (the digest's four zones, 12b.2).
    """
    monitor_url = _monitor_url()
    dashboard_fact = (
        f"Dashboard: {monitor_url}"
        if monitor_url is not None
        else (
            "Dashboard: bookmark this program's own /monitor page — ask "
            "the operator for the address if you don't already have it "
            "saved."
        )
    )
    facts = [
        f"Running v{__version__}",
        dashboard_fact,
        (
            "No digest for two weeks usually means the system itself is "
            "down, not a quiet market — see the continuity annex: "
            f"{_CONTINUITY_ANNEX_URL}"
        ),
    ]
    if legend:
        facts.extend(legend_lines())
    if glossary:
        facts.extend(
            _term_fact(term, sections=sections) for term in terms_in(printed)
        )
        facts.extend(
            f"{word}: {meaning}" for word, _levels, meaning in words_in(printed)
        )
    return tuple(facts)


_URL_PATTERN: Final[re.Pattern[str]] = re.compile(r"(https?://\S+)")


def _linkify_urls(escaped_text: str) -> str:
    """Wrap bare URLs in an already-``html.escape``d string with ``<a>``.

    Field-tested (#319): a footer fact like ``Dashboard: http://...``
    rendered as plain text is invisible as a link the moment the digest
    is opened as a raw ``.html`` file rather than viewed through a mail
    client's own auto-linkify pass — exactly what happened checking this
    against the deployed app. Applied *after* escaping, not before: a
    bare ``http(s)://`` URL contains no characters ``escape`` would
    touch, so running the regex second is safe and keeps every other
    caller of :func:`_footer_facts` (the markdown renderer, which wants
    plain text, not HTML) untouched.
    """
    return _URL_PATTERN.sub(r'<a href="\1">\1</a>', escaped_text)


def _from_header(from_addr: str) -> str:
    """Format the SMTP From header: *from_addr* with a friendlier name.

    ``REPORT_EMAIL_FROM`` (required, RUNBOOK.md §10) stays the actual
    sending address — it must remain a verified/allowed sender at the
    relay — this only changes what a recipient's inbox shows next to it,
    from a raw address like ``deltadewa-a1c2@relay.example.com`` to
    something a non-technical reader recognises (#319).
    ``REPORT_EMAIL_FROM_NAME`` is optional and read fresh here, not added
    to compose.yaml's required-for-email set: it's a cosmetic override, a
    deploy should never fail loudly for leaving it unset.
    """
    display_name = os.environ.get(
        _REPORT_EMAIL_FROM_NAME_ENV_VAR,
        _DEFAULT_FROM_DISPLAY_NAME,
    )
    return formataddr((display_name, from_addr))


def _changes_markdown(title: str, changes: tuple[SnapshotChange, ...]) -> str:
    if not changes:
        return ""
    lines = [f"**{title}:**", ""]
    lines += [f"- **{c.label}:** {c.detail}" for c in changes]
    lines.append("")
    return "\n".join(lines)


def _waiting_note(
    rows: tuple[RollLegRow, ...],
    queue: QueueOutcome,
) -> str | None:
    """Say what the legs that roll only on adding convexity wait for."""
    waiting = sum(r.action == ROLL_IF_ADDING for r in rows)
    if not waiting:
        return None
    return on_breach_sentence(waiting, waits_on=convexity_waits_on(queue))


def _roll_legs_markdown(
    rows: tuple[RollLegRow, ...],
    queue: QueueOutcome,
) -> list[str]:
    """Render the per-leg roll table (#374), or nothing for an empty book."""
    if not rows:
        return []
    lines = [
        "## Roll status by leg",
        "",
        "Where each leg stands right now.",
        "",
    ]
    if (note := _waiting_note(rows, queue)) is not None:
        lines += [note, ""]
    # The column appears only when some leg moves out to a later expiry.
    moving = any(r.rolls_to for r in rows)
    head = ["Action", "Leg", *(["Rolls to"] if moving else [])]
    head.append("Reason")
    lines.append(f"| {' | '.join(head)} |")
    lines.append(f"| {' | '.join('---' for _ in head)} |")
    for r in rows:
        cells = [r.word, r.leg]
        if moving:
            cells.append(r.rolls_to or _NO_ACTION)
        cells.append(r.reason)
        lines.append(f"| {' | '.join(cells)} |")
    lines.append("")
    return lines


def _roll_unpriced_note(count: int) -> str:
    """Say which lots the roll table cannot grade."""
    if count == 1:
        rest = (
            "no roll action is given for it. Check its roll date by hand; "
            "section 3 names it."
        )
    else:
        rest = (
            "no roll action is given for them. Check their roll dates by "
            "hand; section 3 names them."
        )
    return f"{lots_not_priced(count)}, so {rest}"


def _roll_unpriced_html(count: int) -> str:
    """HTML counterpart of :func:`_roll_unpriced_note`, or ""."""
    if not count:
        return ""
    return (
        f'<p class="note">&#9888;&#160;{escape(_roll_unpriced_note(count))}</p>'
    )


def _roll_legs_html(
    rows: tuple[RollLegRow, ...],
    queue: QueueOutcome,
) -> str:
    """HTML counterpart of :func:`_roll_legs_markdown` (#374).

    Every cell is escaped: ``reason`` is engine-built prose today, but it
    interpolates a strike and an expiry date, and this module escapes all
    user-influenced strings on principle (see ``program_report``'s note).
    """
    if not rows:
        return ""
    moving = any(r.rolls_to for r in rows)
    note = _waiting_note(rows, queue)
    waiting = "" if note is None else f"<p>{escape(note)}</p>\n"
    body = "\n".join(
        f"<tr><td>{escape(r.word)}</td>"
        f"<td>{escape(r.leg)}</td>"
        + (f"<td>{escape(r.rolls_to or _NO_ACTION)}</td>" if moving else "")
        + f"<td>{escape(r.reason)}</td></tr>"
        for r in rows
    )
    return (
        "<h2>Roll status by leg</h2>\n"
        "<p>Where each leg stands right now.</p>\n"
        f"{waiting}<table>\n"
        "<tr><th>Action</th><th>Leg</th>"
        + ("<th>Rolls to</th>" if moving else "")
        + "<th>Reason</th></tr>\n"
        f"{body}\n"
        "</table>"
    )


def _standing_sentence(digest: WeeklyDigest) -> str:
    """Say the compliance strip, marked stale as §6 is."""
    said, _kind = compliance_sentence(
        digest.report.ips_compliance,
        stale_mark=_stale_mark(digest),
        accepted=dict(digest.report.accepted_breaches),
    )
    return said


def _stale_mark(digest: WeeklyDigest) -> str | None:
    """Return what a reading on old prices carries beside it, if anything."""
    context = digest.report.market_context
    return stale_verdict_mark(context.alarm, context.old_quotes)


def _aged_line(digest: WeeklyDigest) -> str | None:
    """Say the five numbers rest on old prices, when they do."""
    mark = _stale_mark(digest)
    return None if mark is None else f"These figures are read {mark}."


def _valuation_line(digest: WeeklyDigest) -> str | None:
    """Say the close the five numbers are priced on and the day counted from."""
    return valuation_day_line(
        digest.report.market_context.priced_session,
        digest.snapshot.as_of,
    )


def _history_counts(
    state: ProgramState,
    history: Sequence[WeeklySnapshot],
) -> HistoryRecords | None:
    """Count the history's records for this week's snapshot, never raising.

    Counted after this week's mark, so next week's check compares against
    what the files held once it was written, and never lower than the last
    snapshot's: a loss is named every week until the file is restored, not
    once (#445). A history directory the job cannot read costs the snapshot
    its counts (``None``, "not recorded"), never the digest or its heartbeat.
    """
    if state.history is None:
        return None
    try:
        return state.history.count_records().high_water(
            recorded_counts(history),
        )
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception("weekly_report: counting the history FAILED")
        return None


def _diff_or_say(
    prior: WeeklySnapshot | None,
    current: WeeklySnapshot,
) -> SnapshotDiff:
    """Compare this week with the prior snapshot; a raise is said, not sent.

    9d.3 (#548): a snapshot that loads but cannot be compared costs the
    digest its "What changed" lines, never the digest, and is never read as
    a quiet week.
    """
    try:
        return diff_snapshots(prior, current)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _logger.exception("weekly_report: comparing snapshots FAILED")
        return SnapshotDiff(
            is_first_run=prior is None,
            prior_as_of=None if prior is None else prior.as_of,
            crossings=(),
            material_moves=(),
            error=f"{type(exc).__name__}: {exc}",
        )


def _compared_against(diff: SnapshotDiff, as_of: date) -> str:
    """Name the snapshot compared against, and how far back when not a week.

    A missing week (a digest that did not run, or a snapshot that could not
    be read) makes the comparison span more than one week; the reader is
    told so rather than reading it as last week's change (9d.3, #548).
    """
    prior = diff.prior_as_of
    if diff.error is not None:
        return (
            f"What changed since the snapshot from {format_date(prior)} could "
            "not be "
            f"worked out ({diff.error}), so no change is listed."
        )
    said = f"Compared against the snapshot from {format_date(prior)}"
    if prior is None:  # pragma: no cover - a first run says so instead
        return f"{said}."
    weeks = round((as_of - prior).days / WEEK_DAYS)
    if weeks <= 1:
        return f"{said}."
    return (
        f"{said}, {format_count(weeks, 'week')} back: no snapshot was "
        "recorded in between, "
        "so these changes span all of them."
    )


def _quiet_week(digest: WeeklyDigest) -> str:
    """Say nothing changed, and on what: old prices cannot show a change."""
    mark = _stale_mark(digest)
    if mark is not None:
        return (
            f"No threshold crossing or material move is recorded, read {mark}."
        )
    return (
        "No changes crossed a threshold this week, and no material moves "
        "either — a quiet week."
    )


def _standing_markdown(digest: WeeklyDigest) -> list[str]:
    """Render "Where the program stands": the strip, then the five numbers."""
    lines = ["## Where the program stands", "", _standing_sentence(digest), ""]
    if digest.numbers:
        aged = _aged_line(digest)
        if aged is not None:
            lines += [f"> ⚠ {aged}", ""]
        lines += ["| Reading | Value | |", "|---|---|---|"]
        lines += [
            f"| {n.label} | {n.value} | {n.note or ''} |"
            for n in digest.numbers
        ]
        lines.append("")
        valued = _valuation_line(digest)
        if valued is not None:
            lines += [valued, ""]
    return lines


def _standing_html(digest: WeeklyDigest) -> str:
    """Render the same section as HTML."""
    rows = "".join(
        f"<tr><td>{escape(n.label)}</td><td><strong>{escape(n.value)}</strong>"
        f"</td><td>{escape(n.note or '')}</td></tr>"
        for n in digest.numbers
    )
    table = f"\n<table>{rows}</table>" if rows else ""
    valued = _valuation_line(digest)
    if valued is not None and rows:
        table += f"\n<p>{escape(valued)}</p>"
    aged = _aged_line(digest)
    if aged is not None and rows:
        table = f"\n<p><strong>{escape(aged)}</strong></p>{table}"
    return (
        "<h2>Where the program stands</h2>\n"
        f"<p>{escape(_standing_sentence(digest))}</p>{table}"
    )


def _guarded(
    zone: str,
    build: Callable[[], _T],
    failed: Callable[[str], _T],
) -> _T:
    """Build one zone; a raise becomes that zone saying so, and no more.

    A failing zone never stops the send or the heartbeat (12b.2): the digest
    still goes, with the zone's heading and a sentence in its place, and the
    log has the cause. Every zone is built through this, so one defect costs
    one zone.
    """
    try:
        return build()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _logger.exception("weekly_report: the %s zone FAILED", zone)
        return failed(type(exc).__name__)


def _glance_markdown(digest: WeeklyDigest) -> list[str]:
    """Zone 2 as markdown: the readings, or why there are none."""

    def build() -> list[str]:
        glance = digest.glance
        if glance is None:
            return glance_unavailable_markdown("not assembled")
        if isinstance(glance, Unavailable):
            return glance_unavailable_markdown(glance.reason)
        return glance_markdown(
            glance,
            accepted=dict(digest.report.accepted_breaches),
            stale_note=_aged_line(digest),
            overrides=digest.report.market_context.override_lines,
        )

    return _guarded("program at a glance", build, glance_unavailable_markdown)


def _glance_html(digest: WeeklyDigest) -> str:
    """Zone 2 as HTML, the same lines."""

    def build() -> str:
        glance = digest.glance
        if glance is None:
            return glance_unavailable_html("not assembled")
        if isinstance(glance, Unavailable):
            return glance_unavailable_html(glance.reason)
        return glance_html(
            glance,
            accepted=dict(digest.report.accepted_breaches),
            stale_note=_aged_line(digest),
            overrides=digest.report.market_context.override_lines,
        )

    return _guarded("program at a glance", build, glance_unavailable_html)


def _zone_three_moves(diff: SnapshotDiff) -> tuple[SnapshotChange, ...]:
    """Return the material moves zone 2 does not carry.

    A move of a reading zone 2 shows with last week's value is said there
    alone (rule 3), never twice.
    """
    return tuple(c for c in diff.material_moves if c.carried_by is None)


def _trades_markdown(trades: PeriodTrades | Unavailable | None) -> list[str]:
    """Say this week's trades: each roll totalled, then any other fill."""
    if trades is None:
        return []
    if isinstance(trades, Unavailable):
        said = sentence(
            "changes.trades_unavailable",
            context=Context.CARD,
            reason=trades.reason,
        )
        return [f"> ⚠ {said}", ""]
    if not trades:
        return [sentence("changes.no_trades", context=Context.CARD), ""]
    lines = ["**Trades this week:**", ""]
    lines += [f"- {describe_roll(total)}" for total in trades.rolls]
    lines += [f"- {other}" for other in trades.others]
    return [*lines, ""]


def _trades_html(trades: PeriodTrades | Unavailable | None) -> str:
    """HTML counterpart of :func:`_trades_markdown`."""
    if trades is None:
        return ""
    if isinstance(trades, Unavailable):
        said = sentence(
            "changes.trades_unavailable",
            context=Context.CARD,
            reason=trades.reason,
        )
        return f'<div class="caveat">&#9888;&#160;{escape(said)}</div>'
    if not trades:
        said = sentence("changes.no_trades", context=Context.CARD)
        return f"<p>{escape(said)}</p>"
    items = [describe_roll(total) for total in trades.rolls]
    items += list(trades.others)
    rows = "\n".join(f"<li>{escape(item)}</li>" for item in items)
    return f"<p><strong>Trades this week:</strong></p>\n<ul>\n{rows}\n</ul>"


def _changes_zone_markdown(digest: WeeklyDigest) -> list[str]:
    """Zone 3 as markdown: crossings, the moves zone 2 lacks, the trades."""

    def build() -> list[str]:
        s = digest.snapshot
        diff = digest.diff
        lines = ["## What changed", ""]
        if diff.is_first_run:
            lines += [
                (
                    "This is the first snapshot — there is no prior week to "
                    "compare against yet. Next week's digest will show real "
                    "week-over-week changes."
                ),
                "",
            ]
        else:
            lines += [_compared_against(diff, s.as_of), ""]
            crossings_md = _changes_markdown(
                "Threshold crossings",
                diff.crossings,
            )
            moves_md = _changes_markdown(
                "Other material moves",
                _zone_three_moves(diff),
            )
            lines += [part for part in (crossings_md, moves_md) if part]
            if (
                not diff.crossings
                and not diff.material_moves
                and not diff.error
            ):
                lines += [_quiet_week(digest), ""]
        return lines + _trades_markdown(digest.trades)

    def failed(reason: str) -> list[str]:
        said = sentence(
            "changes.unavailable",
            context=Context.CARD,
            reason=reason,
        )
        return ["## What changed", "", f"> ⚠ {said}", ""]

    return _guarded("what changed", build, failed)


def _changes_zone_html(digest: WeeklyDigest) -> str:
    """Zone 3 as HTML, the same lines."""

    def build() -> str:
        s = digest.snapshot
        diff = digest.diff
        if diff.is_first_run:
            change_html = (
                "<p>This is the first snapshot — there is no prior week to "
                "compare against yet.</p>"
            )
        else:
            quiet_html = (
                f"<p>{escape(_quiet_week(digest))}</p>"
                if not diff.crossings
                and not diff.material_moves
                and not diff.error
                else ""
            )
            change_html = (
                f"<p>{escape(_compared_against(diff, s.as_of))}</p>"
                + _changes_html("Threshold crossings", diff.crossings)
                + _changes_html("Other material moves", _zone_three_moves(diff))
                + quiet_html
            )
        return (
            f"<h2>What changed</h2>\n{change_html}\n"
            f"{_trades_html(digest.trades)}"
        )

    def failed(reason: str) -> str:
        said = sentence(
            "changes.unavailable",
            context=Context.CARD,
            reason=reason,
        )
        return (
            "<h2>What changed</h2>\n"
            f'<div class="caveat">&#9888;&#160;{escape(said)}</div>'
        )

    return _guarded("what changed", build, failed)


def _report_link_lines(digest: WeeklyDigest) -> list[str]:
    """Say where the full report is: the link, or why there is none."""
    if not digest.report_linked:
        said = sentence("digest.report_missing", context=Context.CARD)
        return [f"> ⚠ {said}", ""]
    day = digest.snapshot.as_of
    url = report_url(day)
    if url is None:
        name = report_path(Path(), day, suffix="html").name
        return [
            sentence("digest.report_saved", context=Context.CARD, name=name),
            "",
        ]
    return [sentence("digest.report_link", context=Context.CARD, url=url), ""]


def _report_link_markdown(digest: WeeklyDigest) -> list[str]:
    """Say where the full report is; a raise leaves a sentence, not the send."""

    def failed(_cause: str) -> list[str]:
        said = sentence("digest.report_missing", context=Context.CARD)
        return [f"> ⚠ {said}", ""]

    return _guarded("report link", lambda: _report_link_lines(digest), failed)


def _report_link_html(digest: WeeklyDigest) -> str:
    """HTML counterpart of :func:`_report_link_markdown`."""
    lines = _report_link_markdown(digest)
    if lines[0].startswith("> "):
        return f'<div class="caveat">&#9888;&#160;{escape(lines[0][2:])}</div>'
    return f"<p>{_linkify_urls(escape(lines[0]))}</p>"


def _footer(printed: str, *, sections: bool) -> tuple[str, ...]:
    """Return the footer facts; a raise leaves the version, never the digest."""
    return _guarded(
        "footer",
        lambda: _footer_facts(printed=printed, sections=sections),
        lambda _reason: (f"Running v{__version__}",),
    )


def _header_markdown(digest: WeeklyDigest, title: str) -> list[str]:
    """Return the lines a document opens with: title, date, what is wrong."""
    lines = [
        f"# {title} — {digest.headline}",
        "",
        f"**As of:** {format_date(digest.snapshot.as_of)}",
        "",
    ]
    alarm = digest.report.market_context.alarm
    if alarm is not None:
        lines += [
            (
                f"> ⚠ **{alarm.sentence}** Sent anyway, stamped, per "
                "policy: never silently price on old data."
            ),
            "",
        ]
    if digest.backup_heartbeat_warning:
        lines += [f"> ⚠ **{digest.backup_heartbeat_warning}**", ""]
    return lines


def _header_html(digest: WeeklyDigest, title: str) -> str:
    """HTML counterpart of :func:`_header_markdown`."""
    caveat_html = ""
    alarm = digest.report.market_context.alarm
    if alarm is not None:
        caveat_html = (
            '<div class="caveat">&#9888;&#160;<strong>'
            f"{escape(alarm.sentence)}</strong> Sent anyway, stamped, per "
            "policy: never silently price on old data.</div>"
        )
    backup_html = ""
    if digest.backup_heartbeat_warning:
        backup_html = (
            f'<div class="caveat">&#9888;&#160;<strong>'
            f"{digest.backup_heartbeat_warning}</strong></div>"
        )
    return (
        f"<h1>{escape(title)} &mdash; {digest.headline}</h1>\n"
        f"<p><strong>As of:</strong> {format_date(digest.snapshot.as_of)}</p>\n"
        f"{caveat_html}\n{backup_html}"
    )


def render_weekly_digest_markdown(digest: WeeklyDigest) -> str:
    """Render the digest: four zones, then a link to the full report.

    The header; zone 1, the queue, one line per item; zone 2, the program at
    a glance; zone 3, what changed; and the footer. The rest (sections 1 to 7,
    the roll table by leg and each item's full card) is the full report
    (:func:`render_weekly_report_markdown`), one link away. Each zone is built
    on its own, so one that fails says so and the others stand.
    """
    lines = _header_markdown(digest, "Weekly Digest")
    lines += queue_lines_markdown(digest.queue)
    lines += _glance_markdown(digest)
    lines += _changes_zone_markdown(digest)
    lines += _report_link_markdown(digest)
    body = "\n".join(lines) + "\n"
    footer = "\n".join(["---", *_footer(body, sections=False)])
    return body + "\n" + footer + "\n"


def render_weekly_report_markdown(digest: WeeklyDigest) -> str:
    """Render the full report: the queue's cards, the numbers, §1 to §7.

    What the digest's four zones leave out, in one document a reader opens
    from a link. It is built from the same :class:`WeeklyDigest` as the
    digest, so the two cannot disagree about the week.
    """
    lines = _header_markdown(digest, "Weekly Report")
    lines += queue_markdown(digest.queue)
    lines += _standing_markdown(digest)
    lines += _roll_legs_markdown(digest.roll_legs, digest.queue)
    unpriced = digest.report.cost.unpriced_lots
    if unpriced:
        lines += [f"> ⚠ {_roll_unpriced_note(unpriced)}", ""]
    lines += ["---", ""]
    body = "\n".join(lines) + "\n" + render_markdown(digest.report)
    footer = "\n".join(["---", *_footer(body, sections=True)])
    return body + "\n\n" + footer + "\n"


def _changes_html(title: str, changes: tuple[SnapshotChange, ...]) -> str:
    if not changes:
        return ""
    items = "\n".join(
        f"<li><strong>{c.label}:</strong> {c.detail}</li>" for c in changes
    )
    return f"<p><strong>{title}:</strong></p>\n<ul>\n{items}\n</ul>"


def _html_page(title: str, body_html: str, footer_html: str) -> str:
    """Wrap a body and a footer as one HTML page, readable on a phone."""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
{HTML_STYLE}
</style>
</head>
<body>

{body_html}

<footer>
{footer_html}
</footer>

</body>
</html>"""


def _footer_html(printed: str, *, sections: bool) -> str:
    """Return the footer facts as HTML paragraphs, URLs made links."""
    return "\n".join(
        f'<p class="note">{_linkify_urls(escape(fact))}</p>'
        for fact in _footer(printed, sections=sections)
    )


def render_weekly_digest_html(digest: WeeklyDigest) -> str:
    """Render the digest as one HTML page: the same four zones."""
    body_html = "\n".join(
        [
            _header_html(digest, "Weekly Digest"),
            queue_lines_html(digest.queue),
            _glance_html(digest),
            _changes_zone_html(digest),
            _report_link_html(digest),
        ],
    )
    return _html_page(
        f"Weekly Digest &mdash; {digest.headline}",
        body_html,
        _footer_html(body_html, sections=False),
    )


def render_weekly_report_html(digest: WeeklyDigest) -> str:
    """Render the full report as one HTML page."""
    lede = f"""{_header_html(digest, "Weekly Report")}
{queue_html(digest.queue)}
{_standing_html(digest)}
{_roll_legs_html(digest.roll_legs, digest.queue)}
{_roll_unpriced_html(digest.report.cost.unpriced_lots)}
<hr>"""
    body_html = f"{lede}\n\n{render_html_body(digest.report)}"
    return _html_page(
        f"Weekly Report &mdash; {digest.headline}",
        body_html,
        _footer_html(body_html, sections=True),
    )


# ── Snapshot persistence ────────────────────────────────────────────────


def _write_snapshot(export_dir: Path, snapshot: WeeklySnapshot) -> Path:
    weekly_dir = snapshot_dir(export_dir)
    weekly_dir.mkdir(parents=True, exist_ok=True)
    path = weekly_dir / f"snapshot-{snapshot.as_of.isoformat()}.json"
    path.write_text(json.dumps(snapshot.to_json_dict(), indent=2))
    return path


_BACKUP_HEARTBEAT_STATUS_FILENAME: Final[str] = ".backup-heartbeat-status.json"


def _said_failure_stamp(failed_at: str, zone: tzinfo) -> str:
    """Say the backup script's UTC stamp in the program's zone.

    A stamp that will not parse is quoted as written: it is evidence.
    """
    try:
        parsed = datetime.fromisoformat(failed_at)
    except ValueError:
        return failed_at
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return describe_stamp(parsed, zone)


def _read_backup_heartbeat_warning(
    export_dir: Path,
    zone: tzinfo,
) -> str | None:
    """Surface ``ops/backup-exports.sh``'s last heartbeat failure (#252).

    That script runs as root, outside this app's Python environment
    entirely, and never fails its own job on a heartbeat-ping failure —
    matching this package's own ``deltadewa.heartbeat.ping()`` contract:
    a monitoring hiccup must not read as a backup outage. That deliberate
    silence would otherwise make a broken ``BACKUP_HEARTBEAT_URL``
    invisible, so the bash script records a small marker on failure
    (cleared on the next successful ping) at *export_dir* — the one
    filesystem path both that root cron and this `jobs` container share
    (``compose.yaml`` bind-mounts only ``exports/``, not the repo root).

    Returns:
        A human-readable caveat string when the marker is present and
        readable; ``None`` otherwise (no failure recorded, or the marker
        itself is missing/corrupt — treated as "nothing to report" rather
        than raised, since this is a best-effort surfacing, not the
        digest's core content).

    """
    status_path = export_dir / _BACKUP_HEARTBEAT_STATUS_FILENAME
    if not status_path.exists():
        return None
    try:
        data = json.loads(status_path.read_text(encoding="utf-8"))
        failed_at = data["failed_at"]
    except (OSError, ValueError, KeyError) as exc:
        _logger.warning(
            "Unreadable backup heartbeat status file %s: %s",
            status_path,
            exc,
        )
        return None
    return (
        "Offsite backup heartbeat ping failed as of "
        f"{_said_failure_stamp(str(failed_at), zone)} (see "
        "ops/backup-exports.sh, RUNBOOK.md §13) — the nightly exports/ "
        "backup itself may still be fine; only the dead-man's-switch "
        "ping did not go through."
    )


# ── Position history (#313) ─────────────────────────────────────────────


def _take_weekly_mark(state: ProgramState, *, as_of: date) -> MarkOutcome:
    """Take this week's boundary mark, isolated from the digest build.

    Runs before the digest is built, and before its refusals: a digest
    that raises (#364) or refuses an empty book must not cost the week
    its mark (a book that has closed everything still needs its V1 = 0
    boundary). The reverse holds too: a mark that fails is logged and
    reported in §4, never raised, so it cannot stop the digest or its
    heartbeat.
    """
    try:
        return take_mark(
            state,
            written_by=_WRITER_LABEL,
            opening=False,
            as_of=as_of,
        )
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _logger.exception("weekly_report: weekly mark FAILED")
        return MarkOutcome(
            mark=None,
            written=False,
            message=f"no mark taken — the mark step failed: {exc}",
        )


def _section_health(
    state: ProgramState,
    ips_config: IpsConfig,
    as_of: date,
    snapshots: SnapshotRead,
) -> HistoryHealth | None:
    """Run the history check for §4, or ``None`` when it could not run.

    The same function the queue's history item and ``/health`` read, on the
    same inputs, so §4 says nothing the check does not. A raise leaves §4
    saying the lots were not checked rather than costing the digest.
    """
    try:
        return assess_program_history(
            state,
            ips_config,
            today=as_of,
            snapshots=snapshots.snapshots,
            skipped_snapshots=snapshots.skipped,
        )
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception("weekly_report: the history check failed")
        return None


def _realized_section(
    state: ProgramState,
    mark_outcome: MarkOutcome | None,
    *,
    ips_config: IpsConfig,
    as_of: date,
    snapshots: SnapshotRead,
) -> RealizedCarrySection:
    """Read the history for §4, degrading to a stated error, never raising.

    An unreadable history is a §4 problem, not a digest problem: the rest
    of the report is still true, so it still sends, and §4 says why it
    has no figures.
    """
    mark_note = (
        mark_outcome.message
        if mark_outcome is not None and mark_outcome.mark is None
        else None
    )
    store = state.history
    if store is None:
        return RealizedCarrySection(
            status=RealizedStatus.UNREADABLE,
            error="this run has no position-history store",
            mark_note=mark_note,
        )
    try:
        return build_realized_carry_section(
            store.load(),
            feed_down_after_sessions=(
                ips_config.pricing_feed.feed_down_after_sessions
            ),
            mark_note=mark_note,
            budget_pct=ips_config.budget.annual_carry_pct,
            health=_section_health(state, ips_config, as_of, snapshots),
        )
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # Broad on purpose, and not just HistoryCorruptError (which the
        # store raises for every read failure): section four is the
        # newest, least essential part of the digest, and a raise here
        # would reach main()'s outer handler and replace the whole week's
        # digest with a failure alert and skip the heartbeat. The same
        # reasoning as _take_weekly_mark, one step over.
        _logger.exception("weekly_report: position history unreadable")
        return RealizedCarrySection(
            status=RealizedStatus.UNREADABLE,
            error=str(exc),
            mark_note=mark_note,
        )


# ── Guarded body build (#364) ───────────────────────────────────────────


@dataclass(frozen=True)
class _RenderedDigest:
    """One week's assembled digest, plus its rendered markdown and HTML.

    Attributes:
        digest: The fully assembled ``WeeklyDigest``.
        markdown: ``render_weekly_digest_markdown(digest)``.
        html: ``render_weekly_digest_html(digest)``.

    """

    digest: WeeklyDigest
    markdown: str
    html: str
    report_markdown: str | None = None
    report_html: str | None = None


def _read_glance(
    readings: PageReadings,
    prior: WeeklySnapshot | None,
) -> Glance | Unavailable:
    """Read zone 2, or say why it could not be: it never costs the digest."""

    def build() -> Glance | Unavailable:
        return build_glance(readings, prior)

    return _guarded("program at a glance", build, Unavailable)


def _read_trades(
    state: ProgramState,
    *,
    after: date,
    through: date,
) -> PeriodTrades | Unavailable | None:
    """Read the week's trades from the history, or say why it could not.

    ``None`` is a run with no history store to read, which has no trades to
    say; a history that cannot be read is said, never read as a quiet week.
    """
    store = state.history
    if store is None:
        return None

    def build() -> PeriodTrades | Unavailable:
        return trades_in_period(store.load(), after=after, through=through)

    return _guarded("trades", build, Unavailable)


def _render_report(digest: WeeklyDigest) -> tuple[str, str] | None:
    """Render the full report, or ``None`` when it could not be built.

    A report that fails costs the week its report and nothing else: the
    digest still goes, and says there is no report to read.
    """
    try:
        return (
            render_weekly_report_markdown(digest),
            render_weekly_report_html(digest),
        )
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception("weekly_report: rendering the full report FAILED")
        return None


def build_and_render(  # pylint: disable=too-many-locals  # the one place every analysis the digest reads is called, so it can be guarded as one
    *,
    state: ProgramState,
    ips_config: IpsConfig,
    as_of: date,
    period_label: str,
    export_dir: Path,
    mark_outcome: MarkOutcome | None = None,
) -> _RenderedDigest:
    """Assemble and render this week's digest. Performs no writes.

    Every analysis call the digest depends on — the crash reprice, the
    market-environment read, the provenance ledger, carry, monetization,
    roll status, and the ``ProgramReport``/``WeeklyDigest`` assembly and
    render — lives here, unguarded. Raising here (rather than partially
    degrading) is deliberate: ``main()`` writes nothing on a raise, so a
    bad build never corrupts next week's snapshot baseline. See the module
    docstring / #364.

    Args:
        state: The already-loaded ``ProgramState`` (portfolio + IPS state).
        ips_config: The program's policy — ``state.ips_config``, passed
            explicitly since the caller has already confirmed it is not
            ``None``.
        as_of: The report date.
        period_label: Human-readable period label for the report header.
        export_dir: Shared state/export directory — read for market-data
            cache resolution and the prior snapshot history.
        mark_outcome: What this run's mark step did (#313), so §4 can say
            why there is no new mark when there is none.

    Returns:
        The assembled digest and its rendered markdown/HTML strings.

    """
    portfolio = state.portfolio
    # The one provider the book's inputs were resolved through at load, so
    # the market environment below and the prices above read one cache.
    market_data = (
        state.market_data
        if state.market_data is not None
        else read_only_provider_for(ips_config)
    )

    crash_result = compute_crash_convexity(
        portfolio,
        shock=CrashShock.from_ips(ips_config.convexity),
        ips_convexity=ips_config.convexity,
    )
    market_env = assess_market_environment(
        market_data,
        ips_config.market_environment,
    )
    now = program_now(ips_config.program.timezone)
    # What the digest reads once and shares with the queue and the numbers,
    # as a page does (#549): its roll records and its monetization plan are
    # the queue's own.
    readings = PageReadings(
        state,
        ips_config,
        market_env=lambda: market_env,
        as_of=as_of,
        now=now,
    )
    # The pages' ledger, built the same way (A3): the digest's freshness
    # line, feed alarm and stale marks cannot differ from their header's.
    provenance_ledger = build_provenance_ledger(
        market_env,
        state.record,
        ips_config.review,
        resolution=state.resolution,
        as_of=as_of,
        now=now,
    )
    analyzer = PortfolioAnalyzer(portfolio)
    carry_metrics = analyzer.calculate_carry_metrics(
        MaturityBuckets.from_ips(ips_config.maturity_buckets),
    )
    # The third compliance band (#409), computed here beside carry for the
    # same reason: build_program_report consumes figures, it does not
    # derive them.
    vega_sufficiency_pct = analyzer.calculate_vega_sufficiency_pct()
    monetization_plan = readings.monetization()
    roll_records = readings.roll_records()
    # Handbook Rule 2 (#297), book-level: the most-rallied long put, named.
    worst_rally = worst_rally_from_entry(portfolio)
    rally_reading = rally_reason(
        worst_rally,
        HedgeTriggerThresholds.from_ips(ips_config.triggers),
    )

    report = build_program_report(
        portfolio=portfolio,
        ips_config=ips_config,
        crash_result=crash_result,
        carry_metrics=carry_metrics,
        vega_sufficiency_pct=vega_sufficiency_pct,
        crash_loss=grade_crash_loss(portfolio, ips_config),
        market_env=market_env,
        provenance_ledger=provenance_ledger,
        period_label=period_label,
        as_of=as_of,
        monetization_plan=monetization_plan,
    )

    snapshots = read_snapshot_history(export_dir, before=as_of)
    history = snapshots.snapshots
    prior = history[-1] if history else None
    # The queue the pages show, built by the same function, guarded the same
    # way: a raise in it becomes a line saying so (ACTION QUEUE NOT BUILT),
    # never an unbuilt digest or a missed heartbeat.
    queue = assemble_queue(
        readings,
        history=history,
        skipped_snapshots=snapshots.skipped,
        this_week=True,
    )
    report = replace(
        report,
        accepted_breaches=tuple(queue.accepted_on().items()),
    )
    digest = build_weekly_digest(
        report=report,
        roll_records=roll_records,
        queue=queue,
        rally=rally_reading,
        worst_rally_pct=worst_rally[0] if worst_rally is not None else None,
        history=history,
        as_of=as_of,
        backup_heartbeat_warning=_read_backup_heartbeat_warning(
            export_dir,
            ips_config.program.timezone,
        ),
        realized=_realized_section(
            state,
            mark_outcome,
            ips_config=ips_config,
            as_of=as_of,
            snapshots=snapshots,
        ),
        ips_triggers=ips_config.triggers,
        numbers=build_headline_numbers(readings),
        history_records=_history_counts(state, history),
        glance=_read_glance(readings, prior),
        trades=_read_trades(
            state,
            after=(
                prior.as_of
                if prior is not None
                else as_of - timedelta(days=_DEFAULT_ELAPSED_DAYS)
            ),
            through=as_of,
        ),
    )
    full_report = _render_report(digest)
    digest = replace(digest, report_linked=full_report is not None)

    return _RenderedDigest(
        digest=digest,
        markdown=render_weekly_digest_markdown(digest),
        html=render_weekly_digest_html(digest),
        report_markdown=None if full_report is None else full_report[0],
        report_html=None if full_report is None else full_report[1],
    )


@dataclass(frozen=True)
class _UnpricedNotice:
    """What the digest says when nothing prices the book.

    Attributes:
        headline: The subject line's verdict: the feed alarm.
        markdown: The notice as markdown.
        html: The notice as a whole HTML page.

    """

    headline: str
    markdown: str
    html: str


def build_unpriced_notice(  # pylint: disable=too-many-locals  # the notice is one assembly of the queue, the alarm and the facts
    *,
    state: ProgramState,
    ips_config: IpsConfig,
    as_of: date,
    export_dir: Path,
    mark_outcome: MarkOutcome | None = None,
) -> _UnpricedNotice:
    """Say that nothing is priced and what to do about it (A1, 9c.4).

    The notice is the action queue alone: with nothing priced it is the feed
    item, the overrides and the dividend, and its headline is the subject.
    A broken feed cannot also break the message that reports it: building the
    queue is guarded, and if it fails the notice says so and still carries
    the one instruction, so the digest is still sent and its heartbeat still
    pinged.

    Args:
        state: The loaded state, which is not priced.
        ips_config: The program's policy.
        as_of: The report date.
        export_dir: Shared state/export directory, for the backup caveat.
        mark_outcome: What this run's mark step did.

    Returns:
        The notice.

    """
    # An unpriced book always raises the alarm; the fallback only keeps
    # this function total.
    now = program_now(ips_config.program.timezone)
    alarm = feed_alarm(state.resolution, now=now) or FeedAlarm(
        priced=False,
        sessions=None,
        session=None,
    )
    snapshots = read_snapshot_history(export_dir, before=as_of)
    queue = assemble_queue(
        PageReadings(
            state,
            ips_config,
            # Inside the queue's guard, provider and all: this notice reads
            # only what the load already read, so a broken feed cannot also
            # break the message that reports it.
            market_env=lambda: assess_market_environment(
                (
                    state.market_data
                    if state.market_data is not None
                    else read_only_provider_for(ips_config)
                ),
                ips_config.market_environment,
            ),
            as_of=as_of,
            now=now,
        ),
        history=snapshots.snapshots,
        skipped_snapshots=snapshots.skipped,
    )
    headline = queue.headline()
    facts: list[str] = []
    if state.resolution.error is not None:
        facts.append(f"Why: {state.resolution.error}.")
    if not isinstance(queue, ActionQueue):
        # The queue is what says what to do; without it the notice still
        # carries the one instruction an unpriced book always has.
        facts.append(f"{say(Level.DO)}: {REFRESH_HOW}")
    facts.append(
        "No figure is shown, and no weekly snapshot is written, until "
        "something prices the book.",
    )
    if mark_outcome is not None:
        facts.append(f"Position history: {mark_outcome.message}.")
    backup = _read_backup_heartbeat_warning(
        export_dir,
        ips_config.program.timezone,
    )
    if backup is not None:
        facts.append(backup)
    footer = _footer_facts(glossary=False)
    markdown = "\n".join(
        [
            f"# Weekly Digest — {headline}",
            "",
            f"**As of:** {format_date(as_of)}",
            "",
            f"> ⚠ **{alarm.sentence}**",
            "",
            *queue_markdown(queue),
            *[f"{fact}\n" for fact in facts],
            "---",
            *footer,
            "",
        ],
    )
    body = "\n".join(f"<p>{escape(fact)}</p>" for fact in facts)
    footer_html = "\n".join(
        f'<p class="note">{_linkify_urls(escape(fact))}</p>' for fact in footer
    )
    html_text = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>Weekly Digest &mdash; {escape(headline)}</title>
<style>
{HTML_STYLE}
</style>
</head>
<body>

<h1>Weekly Digest &mdash; {escape(headline)}</h1>
<p><strong>As of:</strong> {format_date(as_of)}</p>
<div class="caveat">&#9888;&#160;<strong>{escape(alarm.sentence)}</strong></div>
{queue_html(queue)}
{body}

<footer>
{footer_html}
</footer>

</body>
</html>"""
    return _UnpricedNotice(
        headline=headline,
        markdown=markdown,
        html=html_text,
    )


def _send_build_failure_alert(exc: Exception, *, as_of: date) -> None:
    """Best-effort alert email when :func:`build_and_render` raised (#364).

    Never raises: a failure while trying to report the original build
    failure must not mask it. Missing/invalid SMTP env vars and a failed
    send are both logged and swallowed here — the same posture
    :func:`_send_digest_email` takes on the happy path, except this
    function has no exit code of its own to report through, since
    ``main()`` has already committed to returning ``_EXIT_BUILD_FAILED``
    regardless of whether this alert gets out.

    **Never pings the digest heartbeat.** Only a confirmed send of a real
    digest does that (see ``heartbeat.py``'s module docstring) — a
    build-failed run, like a refused or delivery-failed one, must leave
    the check un-pinged. The heartbeat and this alert are independent
    signals on purpose: if SMTP itself is the fault, this alert never
    arrives either, and the heartbeat must not be traded away for a
    redundant signal that can fail the exact same way.

    Args:
        exc: The exception :func:`build_and_render` raised.
        as_of: The report date the failed build was for.

    """
    try:
        host = os.environ[_SMTP_HOST_ENV_VAR]
        port = int(os.environ[_SMTP_PORT_ENV_VAR])
        username = os.environ[_SMTP_USERNAME_ENV_VAR]
        password = os.environ[_SMTP_PASSWORD_ENV_VAR]
        to_addr = os.environ[_REPORT_EMAIL_TO_ENV_VAR]
        from_addr = os.environ[_REPORT_EMAIL_FROM_ENV_VAR]
    except KeyError as env_exc:
        _logger.warning(
            "weekly_report: cannot send the build-failure alert — %s is "
            "not set",
            env_exc,
        )
        return
    except ValueError:
        _logger.warning(
            "weekly_report: cannot send the build-failure alert — %s is "
            "not a valid integer",
            _SMTP_PORT_ENV_VAR,
        )
        return

    detail = escape(f"{type(exc).__name__}: {exc}")
    footer_html = "\n".join(
        f'<p class="note">{_linkify_urls(escape(fact))}</p>'
        for fact in _footer_facts(glossary=False, legend=False)
    )
    subject = f"Weekly Hedge Digest — FAILED to build ({format_date(as_of)})"
    body_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>{escape(subject)}</title>
<style>
{HTML_STYLE}
</style>
</head>
<body>

<h1>Weekly Hedge Digest &mdash; FAILED to build</h1>
<p>No digest was produced this week.</p>
<p><strong>No snapshot was written</strong>, so next week's digest will
compare across two weeks instead of one.</p>
<p>For detail, see <code>~/deltadewa/logs/weekly_report.log</code> on the
host, or RUNBOOK.md &sect;9.</p>
<p class="note">technical detail: &ldquo;{detail}&rdquo;</p>

<footer>
{footer_html}
</footer>

</body>
</html>"""

    message = EmailMessage(
        subject=subject,
        html_body=body_html,
        to_addr=to_addr,
        from_addr=_from_header(from_addr),
    )
    config = SmtpConfig(
        host=host,
        port=port,
        username=username,
        password=password,
    )
    try:
        send_email(message, config=config)
    except EmailDeliveryError as send_exc:
        _logger.warning(
            "weekly_report: build-failure alert send FAILED: %s",
            send_exc,
        )
        return

    _logger.info("weekly_report: build-failure alert emailed to %s", to_addr)
    # #364: deliberately no ping(...) call on this path — see this
    # function's docstring and heartbeat.py's module docstring for why.


# ── CLI ──────────────────────────────────────────────────────────────────


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse CLI arguments for the weekly digest."""
    parser = argparse.ArgumentParser(
        description=(
            "Build the weekly hedge-program digest: what changed since "
            "last week, then the full Part VII program report."
        ),
    )
    parser.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=None,
        help="Report date, YYYY-MM-DD (default: today).",
    )
    parser.add_argument(
        "--export-dir",
        type=Path,
        default=_DEFAULT_EXPORT_DIR,
        help=f"Shared state/export directory (default: {_DEFAULT_EXPORT_DIR}).",
    )
    parser.add_argument(
        "--ips-path",
        type=Path,
        default=_DEFAULT_IPS_PATH,
        help=f"Hedge program policy file (default: {_DEFAULT_IPS_PATH}).",
    )
    parser.add_argument(
        "--period-label",
        default=None,
        help='Human-readable period label (default: "Week of <as-of>").',
    )
    parser.add_argument(
        "--send-email",
        action="store_true",
        default=False,
        help=(
            "Send the digest over SMTP after writing it. Reads "
            f"{_SMTP_HOST_ENV_VAR}, {_SMTP_PORT_ENV_VAR}, "
            f"{_SMTP_USERNAME_ENV_VAR}, {_SMTP_PASSWORD_ENV_VAR}, "
            f"{_REPORT_EMAIL_TO_ENV_VAR}, {_REPORT_EMAIL_FROM_ENV_VAR} "
            "from the environment; opt-in so building the digest never "
            "requires mail credentials."
        ),
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Build and write this week's digest.

    Returns:
        Process exit code: ``0`` on a confirmed send of a real digest (or,
        without ``--send-email``, on a successful build+write); ``1`` if
        refused (no IPS policy, or an empty book — a report built from
        neither is not a degraded report, it isn't a report); ``2`` if the
        digest was built and written but ``--send-email`` was requested and
        delivery failed (missing/invalid env vars, or an SMTP send
        failure) — distinct from ``1`` since the report files did get
        written successfully; ``3`` if state loading or
        :func:`build_and_render` itself raised (#364; the state-load case
        via R-a.3's blast-radius audit) — an input this module does not
        control failed partway through, no files (including the snapshot)
        were written, and — with ``--send-email`` — a best-effort
        plain-language failure alert was sent in place of the digest. The
        digest heartbeat
        (``DIGEST_HEARTBEAT_URL``) is pinged on **outcome 0 only**; ``1``,
        ``2``, and ``3`` all leave it un-pinged.

        Every outcome after a successful state load, ``1`` and a build
        failure ``3`` included, has already written the week's boundary
        mark to the position history (#313): see :func:`_take_weekly_mark`.

    """
    logging.basicConfig(level=logging.INFO)
    args = _parse_args(argv)

    try:
        state = ProgramState.load(
            args.export_dir,
            ips_path=args.ips_path,
            market_data=read_only_provider_for,
        )
        ips_config = state.ips_config

        # `date.today()` was the last naive clock read in the package: a
        # local date on whatever the host's timezone happened to be, which
        # on the UTC droplet running the cron dated a Sunday-evening digest
        # to Monday (#182). The digest's as-of now follows the same program
        # clock the book is priced on, so the snapshot it writes and the
        # prior snapshot it compares against are on one calendar.
        as_of: date = (
            args.as_of
            if args.as_of is not None
            else program_trading_date(
                ips_config.program.timezone if ips_config is not None else None,
            ).date()
        )
        period_label = args.period_label or f"Week of {format_date(as_of)}"

        # Before the refusals and the build: see _take_weekly_mark.
        mark_outcome = _take_weekly_mark(state, as_of=as_of)
        print(f"weekly_report: {mark_outcome.message}")

        if ips_config is None:
            print(
                f"weekly_report: {args.ips_path} unavailable; refusing to "
                "build a policy-free report.",
                file=sys.stderr,
            )
            return _EXIT_REFUSED

        if not state.record.legs:
            print(
                "weekly_report: no positions in the book; load a "
                "portfolio first.",
                file=sys.stderr,
            )
            return _EXIT_REFUSED

        snapshot: WeeklySnapshot | None = None
        full_report: tuple[str, str] | None = None
        if state.priced:
            rendered = build_and_render(
                state=state,
                ips_config=ips_config,
                as_of=as_of,
                period_label=period_label,
                export_dir=args.export_dir,
                mark_outcome=mark_outcome,
            )
            headline = rendered.digest.headline
            markdown, html_text = rendered.markdown, rendered.html
            snapshot = rendered.digest.snapshot
            if (
                rendered.report_markdown is not None
                and rendered.report_html is not None
            ):
                full_report = (rendered.report_markdown, rendered.report_html)
        else:
            notice = build_unpriced_notice(
                state=state,
                ips_config=ips_config,
                as_of=as_of,
                export_dir=args.export_dir,
                mark_outcome=mark_outcome,
            )
            headline = notice.headline
            markdown, html_text = notice.markdown, notice.html
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # Unanticipated on purpose, and deliberately wraps state loading
        # too, not just build_and_render: a blast-radius audit (R-a.3)
        # found ProgramState.load() sitting ahead of this guard, unguarded
        # — a raise there exited with Python's bare default (1), colliding
        # with _EXIT_REFUSED's documented meaning ("no IPS policy, or an
        # empty book") for what is actually a crash, not a clean refusal.
        # Matches panel_guard.safe_render's precedent (#363): a raise this
        # module did not foresee must not go unreported. No files — not
        # even a partial one — are written below this point. `as_of` may
        # not have been computed yet if state loading itself is what
        # failed, so the alert below falls back to the same default-
        # timezone resolution used when ips_config is None.
        _logger.exception("weekly_report: digest build FAILED")
        print(
            f"weekly_report: could not build the digest — {exc}",
            file=sys.stderr,
        )
        if args.send_email:
            alert_as_of = (
                args.as_of
                if args.as_of is not None
                else program_trading_date(None).date()
            )
            _send_build_failure_alert(exc, as_of=alert_as_of)
        return _EXIT_BUILD_FAILED

    weekly_dir = snapshot_dir(args.export_dir)
    weekly_dir.mkdir(parents=True, exist_ok=True)
    md_path = weekly_dir / f"digest-{as_of.isoformat()}.md"
    html_path = weekly_dir / f"digest-{as_of.isoformat()}.html"
    md_path.write_text(markdown, encoding="utf-8")
    html_path.write_text(html_text, encoding="utf-8")
    written = [str(md_path), str(html_path)]
    if full_report is not None:
        for suffix, text in zip(("md", "html"), full_report, strict=True):
            path = report_path(args.export_dir, as_of, suffix=suffix)
            path.write_text(text, encoding="utf-8")
            written.append(str(path))
    if snapshot is not None:
        written.append(str(_write_snapshot(args.export_dir, snapshot)))

    print(headline)
    print(f"Wrote {', '.join(written)}")

    if args.send_email:
        failure_code = _send_digest_email(headline, html_text, as_of)
        if failure_code is not None:
            return failure_code

    return _EXIT_OK


def _send_digest_email(
    headline: str,
    html_text: str,
    as_of: date,
) -> int | None:
    """Send the digest over SMTP; ping the digest heartbeat on success.

    Returns:
        ``None`` on a confirmed send; otherwise the exit code ``main()``
        should return (``_EXIT_SEND_FAILED`` — required env vars missing/
        invalid, or the send itself failed).

    """
    try:
        host = os.environ[_SMTP_HOST_ENV_VAR]
        port = int(os.environ[_SMTP_PORT_ENV_VAR])
        username = os.environ[_SMTP_USERNAME_ENV_VAR]
        password = os.environ[_SMTP_PASSWORD_ENV_VAR]
        to_addr = os.environ[_REPORT_EMAIL_TO_ENV_VAR]
        from_addr = os.environ[_REPORT_EMAIL_FROM_ENV_VAR]
    except KeyError as exc:
        print(
            f"weekly_report: --send-email requires {exc} to be set; "
            "the digest was written above but not sent.",
            file=sys.stderr,
        )
        return _EXIT_SEND_FAILED
    except ValueError:
        print(
            f"weekly_report: --send-email requires {_SMTP_PORT_ENV_VAR} "
            "to be an integer; the digest was written above but not sent.",
            file=sys.stderr,
        )
        return _EXIT_SEND_FAILED

    config = SmtpConfig(
        host=host,
        port=port,
        username=username,
        password=password,
    )
    message = EmailMessage(
        subject=f"Weekly Hedge Digest — {headline} ({format_date(as_of)})",
        html_body=html_text,
        to_addr=to_addr,
        from_addr=_from_header(from_addr),
    )
    try:
        send_email(message, config=config)
    except EmailDeliveryError as exc:
        _logger.error("weekly_report: email delivery FAILED: %s", exc)
        print(f"weekly_report: email delivery FAILED — {exc}", file=sys.stderr)
        return _EXIT_SEND_FAILED

    _logger.info("weekly_report: digest emailed to %s", to_addr)
    ping(os.environ.get(_DIGEST_HEARTBEAT_ENV_VAR), label="digest")
    return None


if __name__ == "__main__":
    raise SystemExit(main())
