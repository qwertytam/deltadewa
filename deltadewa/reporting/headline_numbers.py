"""The five numbers "Where the program stands" opens with (9c.5, B5).

``/monitor`` and the weekly digest both print them, from here, so they cannot
differ. The compliance strip beside them grades the four limits; these are
the figures the strip does not carry:

1. hedge gain at the IPS crash shock,
2. offset ratio at the same shock,
3. annual carry in dollars,
4. realized cost since the position history began (from
   :mod:`deltadewa.reporting.program_cost`, which section 4 reads too),
5. days to the next roll date.

Each is read on its own: one that raises, or that nothing can measure, says so
and the other four stand. With any held lot unpriced the first three are not
measured, since each is a figure for the whole book. The fourth reads no price
today, so it stands.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from deltadewa.analysis.book_changes import build_book_change_log
from deltadewa.analysis.convexity_band import NOT_MEASURED, format_depth
from deltadewa.analysis.monitor_scenario import (
    build_scenario,
    ips_anchor_dials,
)
from deltadewa.analysis.priced_book import lots_not_priced
from deltadewa.analysis.realized_carry import cost_since_inception
from deltadewa.analysis.roll_planner import (
    find_next_roll,
    unplanned_note,
)
from deltadewa.analysis.roll_status import evaluate_roll_status
from deltadewa.analysis.vocabulary import NO_WORD
from deltadewa.formatters.values import (
    PER_YEAR,
    format_carry_cost,
    format_date,
    format_days,
    format_money,
    format_multiple,
)
from deltadewa.reporting.program_cost import cost_lines

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import date

    from deltadewa.analysis.monitor_scenario import ScenarioResult
    from deltadewa.ips_config import IpsConfig
    from deltadewa.state import ProgramState

__all__ = ["HeadlineNumber", "build_headline_numbers", "valuation_day_line"]

_logger = logging.getLogger(__name__)

#: Sentences printed under a figure on ``/monitor``.
Detail = tuple[str, ...]


def valuation_day_line(priced_session: date | None, as_of: date) -> str | None:
    """Say which close prices the figures and which day they count from.

    The page and the digest both print it under the five numbers, so a
    reader who sees two surfaces differ can tell a different close from a
    different day (#648). ``None`` when nothing is priced.
    """
    if priced_session is None:
        return None
    return (
        f"Priced on the {format_date(priced_session)} close; counted from "
        f"{format_date(as_of)}."
    )


@dataclass(frozen=True)
class HeadlineNumber:
    """One of the five, as a reader meets it.

    Attributes:
        key: A stable name, for a surface's markup and a test.
        label: What the number is.
        value: The figure, or why there is none.
        note: A clause that qualifies it, or ``None``.
        detail: Sentences ``/monitor`` prints under the figure and the digest
            leaves to its own section, or none.

    """

    key: str
    label: str
    value: str
    note: str | None = None
    detail: tuple[str, ...] = ()


def _unmeasured(why: str) -> tuple[str, str]:
    return NOT_MEASURED, why


def _guarded(
    key: str,
    label: str,
    build: Callable[
        [], tuple[str, str | None] | tuple[str, str | None, Detail]
    ],
) -> HeadlineNumber:
    """Build one number without letting it cost the other four."""
    detail: Detail = ()
    try:
        value, note, *rest = build()
        if rest:
            detail = rest[0]
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception("headline numbers: reading %s FAILED", key)
        value, note = _unmeasured("it could not be read; see the server log")
    return HeadlineNumber(
        key=key,
        label=label,
        value=value,
        note=note,
        detail=detail,
    )


def _scenario(state: ProgramState, ips_config: IpsConfig) -> ScenarioResult:
    dials = ips_anchor_dials(state.portfolio, ips_config)
    return build_scenario(
        state.portfolio,
        ips_config,
        spot_pct=dials.spot_pct,
        vol_points=dials.vol_points,
        quantity=dials.quantity,
    )


def _whole_book(
    state: ProgramState,
    build: Callable[[], tuple[str, str | None]],
) -> tuple[str, str | None]:
    """Refuse a whole-book figure while any held lot is unpriced."""
    count = len(state.portfolio.unpriced_legs)
    if count:
        return _unmeasured(lots_not_priced(count))
    return build()


def _hedge_gain(
    state: ProgramState,
    ips_config: IpsConfig,
) -> tuple[str, str | None]:
    result = _scenario(state, ips_config)
    return (
        format_money(result.hedge_gain, signed=True),
        f"at a {format_depth(result.spot_pct, signed=True)} SPX shock",
    )


def _offset_ratio(
    state: ProgramState,
    ips_config: IpsConfig,
) -> tuple[str, str | None]:
    result = _scenario(state, ips_config)
    if result.offset_ratio is None:
        return NO_WORD, "no underlying loss to offset"
    return (
        format_multiple(result.offset_ratio, places=2),
        "of the underlying's loss at that shock",
    )


def _annual_carry(
    state: ProgramState,
    ips_config: IpsConfig,
) -> tuple[str, str | None]:
    theta = _scenario(state, ips_config).carry.theta_annual
    # Theta is negative when holding costs money, which is the usual case.
    if theta <= 0:
        return format_carry_cost(theta), "what holding the hedge costs"
    return (
        format_money(theta, per=PER_YEAR),
        "the book earns rather than pays",
    )


def _realized_cost(
    state: ProgramState,
    ips_config: IpsConfig,
) -> tuple[str, str | None] | tuple[str, str | None, Detail]:
    """Word the cost since inception: one function, shared with section 4.

    It reads no price today, so a lot unpriced now does not unmeasure it.
    """
    store = state.history
    if store is None:
        return _unmeasured("there is no position history here")
    history = store.load()
    lines = cost_lines(
        cost_since_inception(history),
        budget_pct=ips_config.budget.annual_carry_pct,
        limit_sessions=ips_config.pricing_feed.feed_down_after_sessions,
        changes_after_mark=(
            build_book_change_log(history, limit=0).since_last_mark or 0
        ),
        history=history,
    )
    return lines.figure, lines.note, lines.detail


def _next_roll(
    state: ProgramState,
    ips_config: IpsConfig,
    *,
    as_of: date,
) -> tuple[str, str | None]:
    """Days to the next roll date among the legs the plan acts on.

    "Now" for a leg at ROLL NOW, or expired and unsettled; otherwise the
    days to the earliest long put's roll window. A due leg is said even with
    another lot unpriced; "none due" and a count never are, since the
    unpriced one might be sooner.
    """
    records = evaluate_roll_status(state.portfolio, ips_config)
    # One reading of "the next roll", shared with a decision's "at the next
    # roll", so the countdown and the act-by help name one date.
    found = find_next_roll(records, ips_triggers=ips_config.triggers)
    if found is not None and found.due_now:
        return "now", found.why
    count = len(state.portfolio.unpriced_legs)
    if count:
        return _unmeasured(lots_not_priced(count))
    if found is None or found.opens is None or found.by is None:
        if any(unplanned_note(record, records) for record in records):
            return (
                "none due",
                "but a leg with a trigger fired has no plan: see Roll status",
            )
        return "none due", "no long put has a roll date"
    first = found.opens
    # The queue's own deadline: the session before a window that opens on a
    # closed day, so the countdown and the queue's "By" are one date.
    due = found.by
    days = max((due - as_of).days, 0)
    note = f"by {format_date(due)}"
    if due != first:
        note += (
            f"; the window's opening day, {format_date(first)}, is a closed day"
        )
    return format_days(days), note


def build_headline_numbers(
    state: ProgramState,
    ips_config: IpsConfig,
    *,
    as_of: date,
) -> tuple[HeadlineNumber, ...]:
    """Return the five numbers for a priced book. Never raises.

    Args:
        state: The loaded program state, priced.
        ips_config: The program's policy.
        as_of: The program's day, which the roll countdown is counted from.

    Returns:
        The five, in the order the design gives them.

    """
    return (
        _guarded(
            "hedge-gain",
            "Hedge gain in the IPS crash",
            lambda: _whole_book(
                state,
                lambda: _hedge_gain(state, ips_config),
            ),
        ),
        _guarded(
            "offset-ratio",
            "Offset ratio in the IPS crash",
            lambda: _whole_book(
                state,
                lambda: _offset_ratio(state, ips_config),
            ),
        ),
        _guarded(
            "annual-carry",
            "Annual carry",
            lambda: _whole_book(
                state,
                lambda: _annual_carry(state, ips_config),
            ),
        ),
        _guarded(
            "realized-cost",
            "Realized cost since inception",
            lambda: _realized_cost(state, ips_config),
        ),
        _guarded(
            "next-roll",
            "Next roll date",
            lambda: _next_roll(state, ips_config, as_of=as_of),
        ),
    )
