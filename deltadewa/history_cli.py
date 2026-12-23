"""Start, mark and inspect the position history (#313).

Run inside the ``jobs`` container, like the other cron entry points::

    python -m deltadewa.history_cli init     # start the history now
    python -m deltadewa.history_cli mark     # take today's mark
    python -m deltadewa.history_cli status   # what is recorded, then check
    python -m deltadewa.history_cli check    # is the history whole (9d.3)

``init`` writes the **opening mark**: the book as it stands, priced once,
which every later period is measured from. Nothing before it is known, and
nothing is reconstructed: legs already held come in at their value in this
mark, never as synthetic opening trades. Run it once, at deploy. **Only
``init`` writes an opening mark** (9d.3, #445): ``mark`` and the weekly
digest refuse to mark a history that has not started, and say to run
``init``. Before, they started it themselves, so a lost ``marks.jsonl``
silently restarted the history on the next Monday.

``mark`` is what the weekly digest does every Monday (see
:func:`take_mark`); running it by hand is for a boundary the operator
wants recorded, e.g. a quarter-end. At most one mark per program date:
a second on the same day keeps the first, because a boundary mark is
computed once and reused, never recomputed.

``status`` says what is recorded and then ends with what ``check`` finds,
with ``check``'s exit code, so the two cannot disagree (#608). It says the
lots reconcile only when the history is whole. It lists every period that
cannot be reconciled against statements, not only the latest (#603); ``check``
counts them (``PERIOD NOT RECONCILED``), which does not change its exit code.

``check`` grades the history as ``/health`` does
(:mod:`deltadewa.analysis.history_health`) and says each finding. Its exit
code is what the nightly backup reads (``ops/backup-exports.sh``): ``0``
nothing degrades; ``10`` something degrades but every file is whole (a late
mark, a lot the history does not explain), so the backup still runs; ``20`` a
file is unreadable, lost records or holds one twice, so the backup keeps the
last good archive rather than replace it with this one. **Any other code
means the check did not run**: Python exits ``1`` on a crash, argparse ``2``
on a command an old image does not have, Docker ``125``-``127``, so none of
them can pass for "whole". It needs no policy:
without ``ips.yaml`` only the late-mark grade is left out, because a policy
fault must not stop the backup.
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.convexity_band import NOT_MEASURED
from deltadewa.analysis.pricing_resolution import sessions_behind
from deltadewa.analysis.realized_carry import (
    cost_since_inception,
    every_period,
    latest_period,
)
from deltadewa.analysis.vocabulary import say
from deltadewa.clock import describe_stamp, program_now, program_trading_date
from deltadewa.formatters.values import (
    format_count,
    format_date,
    format_money,
    plural_phrase,
)
from deltadewa.history_store import HistoryCorruptError
from deltadewa.marketdata import read_only_provider_for
from deltadewa.portfolio.history import BookMark, MarkInput, mark_book
from deltadewa.reporting.history_check import (
    assess_program_history,
    recorded_counts,
)
from deltadewa.reporting.weekly_snapshot import (
    load_snapshot_history,
    read_snapshot_history,
)
from deltadewa.state import ProgramState

if TYPE_CHECKING:
    from collections.abc import Sequence

    from deltadewa.analysis.history_health import HistoryHealth
    from deltadewa.analysis.realized_carry import RealizedCarry
    from deltadewa.portfolio.history import PositionHistory

_DEFAULT_EXPORT_DIR: Final = Path("exports")
_DEFAULT_IPS_PATH: Final = Path("config/ips.yaml")
_WRITER_LABEL: Final = "history_cli"
_INIT_COMMAND: Final = "python -m deltadewa.history_cli init"

_EXIT_OK: Final = 0
_EXIT_REFUSED: Final = 1
_EXIT_DEGRADED: Final = 10
_EXIT_DAMAGED: Final = 20

_RESTORE_LINE: Final = (
    "history_cli: a history file is not whole; restore it from the "
    "offsite backup (RUNBOOK §7)"
)


@dataclass(frozen=True)
class MarkOutcome:
    """What a mark attempt did, in words an operator can act on.

    Attributes:
        mark: The mark now standing for the date: the one just written,
            or the one already there. ``None`` when no mark was taken.
        written: Whether this call wrote it.
        message: One sentence for a log line or a digest caveat.

    """

    mark: BookMark | None
    written: bool
    message: str


def take_mark(
    state: ProgramState,
    *,
    written_by: str,
    opening: bool,
    as_of: date | None = None,
) -> MarkOutcome:
    """Mark the live book once for its program date.

    Only an *opening* mark starts the history, and only a history with no
    marks takes one: a history that has not started is never started by a
    routine mark, and one that has is never started again. A book nothing
    prices gets no mark; a priced book with some lots unpriced is marked,
    with those lots marked at nothing.

    Args:
        state: The loaded program state.
        written_by: The calling process, stamped on the mark (#355).
        opening: Whether this is ``history_cli init``'s opening mark.
        as_of: The date the caller is reporting for. The book is priced
            on its own valuation date, so a caller reporting for any
            other day (a back-dated digest re-run) gets no mark rather
            than a mark carrying the wrong date.

    Returns:
        What happened.

    Raises:
        RuntimeError: If *state* has no history store.

    """
    store = state.history
    if store is None:
        raise RuntimeError("this ProgramState has no history store")
    existing = store.load().marks
    if opening and existing:
        return MarkOutcome(
            mark=None,
            written=False,
            message=(
                "no mark taken: the position history already started on "
                f"{format_date(existing[0].mark_date)}"
            ),
        )
    if not opening and not existing:
        return MarkOutcome(
            mark=None,
            written=False,
            message=(
                "no mark taken: the position history has no marks. If it was "
                f"never started, run `{_INIT_COMMAND}`; if it was, "
                "marks.jsonl was lost: restore it, and do not run init "
                "(RUNBOOK §5.1)"
            ),
        )
    # Read together, once: the portfolio is the priced book the resolution
    # describes, so the mark's volatilities and their origins cannot come
    # from two different rebuilds.
    resolution = state.resolution
    if not state.priced:
        reason = resolution.error or "no spot or no rate from the feed"
        return MarkOutcome(
            mark=None,
            written=False,
            message=f"no mark taken: the book is not priced ({reason})",
        )
    portfolio = state.portfolio
    book_date = portfolio.valuation_date.date()
    if as_of is not None and as_of != book_date:
        return MarkOutcome(
            mark=None,
            written=False,
            message=(
                f"no mark taken: the book is priced on "
                f"{format_date(book_date)}, not the report date "
                f"{format_date(as_of)}"
            ),
        )
    zone = state.program_timezone
    now = program_now(zone)
    mark = mark_book(
        portfolio,
        marked_at=now,
        written_by=written_by,
        is_opening=opening,
        inputs={
            position_id: MarkInput(leg.origin.value, leg.session)
            for position_id, leg in resolution.legs.items()
        },
        priced_session=resolution.priced_session,
        sessions_behind=sessions_behind(resolution, now=now),
    )
    if store.append_mark(mark):
        started = (
            " — the position history starts here" if mark.is_opening else ""
        )
        unpriced = len(mark.unpriced_legs)
        if unpriced:
            started += "; " + plural_phrase(
                unpriced,
                "{count} lot not priced",
                "{count} lots not priced",
            )
        return MarkOutcome(
            mark=mark,
            written=True,
            message=(
                f"marked {format_count(len(mark.legs), 'lot')} on "
                f"{format_date(mark.mark_date)} at "
                f"{format_money(mark.hedge_value, places=2)}{started}"
            ),
        )
    kept = next(m for m in existing if m.mark_date == mark.mark_date)
    return MarkOutcome(
        mark=kept,
        written=False,
        message=(
            f"kept the {format_date(kept.mark_date)} mark already taken at "
            f"{describe_stamp(kept.marked_at, zone)}"
        ),
    )


def _carry_lines(history: PositionHistory) -> list[str]:
    """Say the latest period, every broken one, and what the span includes."""
    period = latest_period(history)
    if period is None:
        return ["Realized carry: not yet measurable (one mark)."]
    amounts = (
        f"{NOT_MEASURED} (a lot was unpriced at a mark)"
        if period.leaves_out_lots
        else (
            f"gross {format_money(period.gross, places=2)}, "
            f"net {format_money(period.net, places=2)}"
        )
    )
    lines = [
        f"Latest period {format_date(period.start)} to "
        f"{format_date(period.end)}: {amounts}"
        + ("" if period.reconcilable else " — NOT reconcilable:"),
        *_reason_lines(period),
    ]
    periods = every_period(history)
    for earlier in periods[:-1]:
        if not earlier.reconcilable:
            lines.append(
                f"Period {format_date(earlier.start)} to "
                f"{format_date(earlier.end)}: NOT reconcilable:",
            )
            lines.extend(_reason_lines(earlier))
    cost = cost_since_inception(history)
    inception = cost.carry
    if (
        inception is not None
        and (inception.start, inception.end) != (period.start, period.end)
        and not inception.reconcilable
    ):
        lines.append(
            f"Since {format_date(inception.start)}: NOT reconcilable "
            f"({format_count(len(inception.breaks), 'reason')}).",
        )
        # A reason read at the span's two ends can be no one period's.
        listed = {reason for each in periods for reason in each.breaks}
        lines.extend(
            f"  - {reason.text}"
            for reason in inception.breaks
            if reason not in listed
        )
    if cost.repricings:
        lines.append(
            "Re-pricings in the span since inception (a change of pricing "
            "source with no trade; not a break):",
        )
        lines.extend(f"  - {r.describe()}" for r in cost.repricings)
    return lines


def _reason_lines(period: RealizedCarry) -> list[str]:
    return [f"  - {reason.text}" for reason in period.breaks]


def _status_lines(
    state: ProgramState,
    health: HistoryHealth | None = None,
) -> list[str]:
    """Say what is recorded. *health* is what the check found, if it ran."""
    store = state.history
    if store is None:  # pragma: no cover - load() always attaches one
        return ["no history store"]
    history = store.load()
    if history.history_start is None:
        if health is not None and health.damaged:
            # "Run init" would be wrong: marks were lost, not never taken.
            return ["There is no weekly mark to report from."]
        return [
            (f"The position history has not started. Run `{_INIT_COMMAND}`."),
        ]
    lines = [
        f"No position history before {format_date(history.history_start)}.",
        (
            f"{format_count(len(history.marks), 'mark')}, "
            f"{format_count(len(history.fills), 'fill')}, "
            f"{format_count(len(history.edits), 'book edit')}."
        ),
    ]
    lines.extend(_carry_lines(history))
    if health is not None and health.whole:
        lines.append("Lots reconcile with the history.")
    return lines


def _assess(state: ProgramState, export_dir: Path) -> HistoryHealth | None:
    """Run the history check, the same inputs for ``status`` and ``check``."""
    policy = state.ips_config
    read = read_snapshot_history(export_dir, before=date.max)
    return assess_program_history(
        state,
        policy,
        today=program_trading_date(
            policy.program.timezone if policy is not None else None,
        ).date(),
        snapshots=read.snapshots,
        skipped_snapshots=read.skipped,
    )


def _report(health: HistoryHealth | None, *, policy_loaded: bool) -> int:
    """Say every finding about the history; return the backup's exit code."""
    if health is None:  # pragma: no cover - load() always attaches a store
        print("history_cli: no history store")
        return _EXIT_DAMAGED
    for finding in health.findings:
        where = f" in {finding.file}" if finding.file else ""
        print(f"history_cli: {say(finding.condition)}{where}: {finding.detail}")
    if not policy_loaded:
        print(
            "history_cli: no policy loaded, so whether a mark is late is "
            "not checked",
        )
    if health.damaged:
        print(_RESTORE_LINE)
        return _EXIT_DAMAGED
    if health.degraded:
        return _EXIT_DEGRADED
    if not health.findings:
        print("history_cli: the position history is whole and up to date")
    return _EXIT_OK


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Start, mark and inspect the position history.",
    )
    parser.add_argument(
        "command",
        choices=("init", "mark", "status", "check"),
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
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Run one history command.

    Returns:
        ``0`` on success; ``1`` when ``init`` is refused because the
        history has already started, or no mark could be taken. ``check``
        and ``status`` return ``0``, ``10`` or ``20`` as the module docstring
        says.

    """
    logging.basicConfig(level=logging.INFO)
    args = _parse_args(argv)
    state = ProgramState.load(
        args.export_dir,
        ips_path=args.ips_path,
        market_data=read_only_provider_for,
    )
    policy_loaded = state.ips_config is not None
    if args.command == "status":
        health = _assess(state, args.export_dir)
        try:
            print("\n".join(_status_lines(state, health)))
        except HistoryCorruptError as exc:
            # RUNBOOK sends the operator here after a restore, which is when
            # a damaged file is likely (#598). The check's findings below
            # name each file and line; if it saw nothing, say what did.
            if health is None or not health.damaged:
                print(f"history_cli: {exc}")
                print(_RESTORE_LINE)
                return _EXIT_DAMAGED
        return _report(health, policy_loaded=policy_loaded)
    if args.command == "check":
        return _report(
            _assess(state, args.export_dir),
            policy_loaded=policy_loaded,
        )
    if args.command == "init":
        store = state.history
        start = store.history_start if store is not None else None
        if start is not None:
            print(
                f"history_cli: the position history already started on "
                f"{format_date(start)}; it has one opening mark.",
                file=sys.stderr,
            )
            return _EXIT_REFUSED
        kept = recorded_counts(
            load_snapshot_history(args.export_dir, before=date.max),
        )
        if kept is not None and kept.marks:
            print(
                f"history_cli: the last weekly digest counted "
                f"{format_count(kept.marks, 'mark')}, so marks.jsonl was lost, "
                "not never started. Restore it from the offsite backup "
                "(RUNBOOK section 7); init would start a second history from "
                "today.",
                file=sys.stderr,
            )
            return _EXIT_REFUSED
    outcome = take_mark(
        state,
        written_by=_WRITER_LABEL,
        opening=args.command == "init",
    )
    print(f"history_cli: {outcome.message}")
    return _EXIT_OK if outcome.mark is not None else _EXIT_REFUSED


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
