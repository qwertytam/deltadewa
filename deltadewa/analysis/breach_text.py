"""How a breached IPS row is worded, once (#593, #583).

The action queue's items, the compliance strip, the quarterly review form and
the roll plan's convexity note all read these, so one breach is said the same
way wherever it is said. Nothing here grades anything: a row's ``passes`` and
``direction`` were decided where the row was built
(:mod:`deltadewa.analysis.compliance`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.breach_escalation import (
    ACCEPTED_WORD,
    OUTSIDE_POLICY_WORD,
)
from deltadewa.analysis.compliance import HedgeDirection
from deltadewa.formatters.values import format_date

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date

    from deltadewa.analysis.compliance import IpsComplianceRow

__all__ = [
    "CARRY_BUDGET_KEY",
    "CONVEXITY_FLOOR_KEY",
    "BreachReading",
    "breach_line",
    "breach_reading",
    "breach_values",
    "hedge_phrase",
    "needs_word",
]

#: The IPS key of the ceiling on carry.
CARRY_BUDGET_KEY: Final = "budget.annual_carry_pct"
#: The IPS key of the edge a book short of crash convexity is beyond.
CONVEXITY_FLOOR_KEY: Final = "convexity.target_min_pct"

#: What a breach says about the hedge, by the edge it is beyond. The rows a
#: key maps to are ``program_report.build_ips_compliance``'s.
_PHRASES: Final[dict[str, str]] = {
    CARRY_BUDGET_KEY: "costs more than the budget allows",
    CONVEXITY_FLOOR_KEY: "protects less than policy requires",
    "convexity.target_max_pct": "protects more than policy requires",
    "drawdown.max_tolerance_pct": "protects less than policy requires",
    "vega.sufficiency_min_pct": "has less vega than policy requires",
    "vega.sufficiency_max_pct": "has more vega than policy requires",
}

_NEEDS: Final = {
    HedgeDirection.ADD: "more hedge",
    HedgeDirection.REDUCE: "less hedge",
}


@dataclass(frozen=True)
class BreachReading:
    """One breached row as a reader meets it: a reading beside its policy.

    Attributes:
        metric: The row's name.
        now: The reading, as the row prints it.
        policy: The band or ceiling it breaks, as the row prints it.
        direction: Which way the hedge would have to move, or ``None``.
        band_key: The ``ips.yaml`` key of the edge it is beyond.
        run: How long it has stood, said only where an item's rows differ.
        accepted: The day it was accepted, when it still is.

    """

    metric: str
    now: str
    policy: str
    direction: HedgeDirection | None = None
    band_key: str | None = None
    run: str = ""
    accepted: date | None = None


def breach_reading(
    row: IpsComplianceRow,
    *,
    run: str = "",
    accepted: date | None = None,
) -> BreachReading:
    """Read a breached compliance row into the parts a surface lays out."""
    return BreachReading(
        metric=row.metric,
        now=row.actual,
        policy=row.target,
        direction=row.direction,
        band_key=row.band_key,
        run=run,
        accepted=accepted,
    )


def breach_values(reading: BreachReading) -> str:
    """Say a reading beside its policy: ``"3.10% against ≤ 1.00%"``."""
    return f"{reading.now} against {reading.policy}"


def breach_line(reading: BreachReading) -> str:
    """Say a breach in one line: metric, reading, policy.

    ``"Annual carry cost 3.10% against ≤ 1.00% of notional"``, with how long
    it has stood or when it was accepted in brackets after it.
    """
    extra = [reading.run] if reading.run else []
    if reading.accepted is not None:
        extra.append(
            f"{ACCEPTED_WORD} {format_date(reading.accepted)}",
        )
    tail = f" ({', '.join(extra)})" if extra else ""
    return f"{reading.metric} {breach_values(reading)}{tail}"


def needs_word(reading: BreachReading) -> str:
    """Say which way the hedge would have to move: "more hedge" or "less"."""
    if reading.direction is None:
        return "—"
    return _NEEDS[reading.direction]


def _phrase(reading: BreachReading) -> str:
    key = reading.band_key
    if key is not None and key in _PHRASES:
        return _PHRASES[key]
    return f"has {reading.metric} {OUTSIDE_POLICY_WORD}"


def _joined(phrases: Sequence[str]) -> str:
    if len(phrases) <= 1:
        return "".join(phrases)
    return f"{', '.join(phrases[:-1])} and {phrases[-1]}"


def hedge_phrase(readings: Sequence[BreachReading]) -> str:
    """Say what the breaches say about the hedge, as one clause.

    "costs more than the budget allows, yet protects less than policy
    requires": the rows asking for less are said first, and "yet" joins them
    to the rows asking for more. The same phrase is not said twice.
    """

    def said(direction: HedgeDirection) -> str:
        return _joined(
            list(
                dict.fromkeys(
                    _phrase(r) for r in readings if r.direction is direction
                ),
            ),
        )

    less, more = said(HedgeDirection.REDUCE), said(HedgeDirection.ADD)
    return f"{less}, yet {more}" if less and more else less or more
