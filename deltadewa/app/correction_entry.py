"""The "correct a recorded trade" form: parse and review, no Dash (#487).

What a correction may change, and what it does to the held lot, is
``ProgramState.correct_fill``'s; this module turns form values into a
:class:`~deltadewa.portfolio.history.FillCorrection` and says in words what
confirming it would record. The review builds the corrected fill through the
state's own rules, so it cannot accept what the write would refuse.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, Final

from deltadewa.analysis.realized_carry import correction_effect
from deltadewa.app import trade_entry as te
from deltadewa.clock import program_now
from deltadewa.formatters.values import (
    format_count,
    format_date,
    format_money,
    format_price,
    format_strike,
)
from deltadewa.portfolio.history import FillCorrection

if TYPE_CHECKING:
    from collections.abc import Mapping

    from deltadewa.portfolio.history import Fill, PositionHistory
    from deltadewa.state import ProgramState

__all__ = [
    "CorrectionForm",
    "correction_form",
    "fill_options",
    "parse_correction",
    "record_correction",
    "review_correction",
]

_NOT_CAPTURED: Final = "not captured"
_SPANS_SHOWN: Final = 4


@dataclass(frozen=True)
class CorrectionEntry:
    """A validated correction form."""

    event_id: str
    correction: FillCorrection


@dataclass(frozen=True)
class CorrectionForm:
    """What the form shows for one picked fill.

    Attributes:
        fill: The fill in force being corrected.
        contract_refusal: Why strike, expiry and quantity cannot be
            corrected, or ``None`` when they can.

    """

    fill: Fill
    contract_refusal: str | None


def _name(fill: Fill) -> str:
    price = (
        _NOT_CAPTURED
        if fill.price_per_share is None
        else format_price(fill.price_per_share)
    )
    return (
        f"{fill.kind.value} "
        f"{format_count(fill.quantity, 'contract', signed=True)} of "
        f"{fill.terms.describe()} "
        f"at {price}, dated {format_date(fill.trade_date)}"
    )


def _in_force(history: PositionHistory, event_id: str) -> Fill:
    for fill in history.fills:
        if fill.event_id == event_id:
            return fill
    raise te.TradeEntryError(
        "That trade is no longer in force (it has been corrected since). "
        "Pick it again.",
    )


def fill_options(history: PositionHistory) -> list[dict[str, str]]:
    """Return every fill in force, newest recorded first."""
    newest = sorted(history.fills, key=lambda f: f.recorded_at, reverse=True)
    return [{"label": _name(f), "value": f.event_id} for f in newest]


def correction_form(state: ProgramState, event_id: str) -> CorrectionForm:
    """Return what the form shows for the fill *event_id*.

    Raises:
        TradeEntryError: The fill is not in force, or there is no history.

    """
    history = _history(state)
    fill = _in_force(history, event_id)
    zone = state.ips_config.program.timezone if state.ips_config else None
    refusal = history.contract_fix_refusal(fill, at=program_now(zone))
    if refusal is None and all(
        leg.position_id != fill.position_id for leg in state.record.legs
    ):
        refusal = "the lot is no longer in the book"
    return CorrectionForm(fill=fill, contract_refusal=refusal)


def _history(state: ProgramState) -> PositionHistory:
    if state.history is None:
        raise te.TradeEntryError("There is no position history to correct.")
    return state.history.load()


def parse_correction(
    raw: Mapping[str, Any],
    *,
    today: date,
) -> CorrectionEntry:
    """Validate the correction form.

    Strike, expiry and quantity are read only when the form offered them.

    Raises:
        TradeEntryError: A field is blank, not a number, or in the future.

    """
    event_id = raw.get("event_id")
    if not isinstance(event_id, str) or not event_id:
        raise te.TradeEntryError("Pick the recorded trade to correct.")
    price = te.required_number(raw, "price", "Price per share")
    fees = te.required_number(
        raw,
        "fees",
        "Fees",
        hint=" (enter 0 if there were none)",
    )
    traded = te.required_date(raw.get("date"), "Trade date")
    if traded > today:
        raise te.TradeEntryError(
            f"Trade date is {format_date(traded)}, after today "
            f"({format_date(today)}).",
        )
    strike = quantity = expiry = None
    if "strike" in raw:
        strike = te.required_number(raw, "strike", "Strike", minimum=0.01)
    if "expiry" in raw:
        expiry = te.required_date(raw.get("expiry"), "Expiry")
    if "quantity" in raw:
        whole = te.required_number(raw, "quantity", "Quantity", minimum=-1e9)
        if not whole.is_integer() or whole == 0:
            raise te.TradeEntryError(
                "Quantity must be a non-zero whole number of contracts.",
            )
        quantity = int(whole)
    reason = raw.get("reason")
    note = raw.get("note")
    return CorrectionEntry(
        event_id=event_id,
        correction=FillCorrection(
            trade_date=traded,
            price_per_share=price,
            fees=fees,
            reason=te.close_reason(reason) if reason else None,
            note=note.strip() or None if isinstance(note, str) else None,
            strike=strike,
            expiry=expiry,
            quantity=quantity,
        ),
    )


def _shown(value: object) -> str:
    if value is None:
        return _NOT_CAPTURED
    if isinstance(value, date):
        return format_date(value)
    if isinstance(value, float):
        return format_price(value)
    return str(value)


def _changes(old: Fill, new: Fill) -> list[str]:
    pairs = (
        ("Trade date", old.trade_date, new.trade_date),
        ("Price per share", old.price_per_share, new.price_per_share),
        ("Fees", old.fees, new.fees),
        (
            "Reason",
            old.reason.value if old.reason else None,
            new.reason.value if new.reason else None,
        ),
        (
            "Strike",
            format_strike(old.terms.strike),
            format_strike(new.terms.strike),
        ),
        ("Expiry", old.terms.expiry, new.terms.expiry),
        (
            "Quantity",
            format_count(old.quantity, "contract"),
            format_count(new.quantity, "contract"),
        ),
        ("Note", old.note or "none", new.note or "none"),
    )
    lines = [
        f"{label}: {_shown(was)} \u2192 {_shown(now)}"
        for label, was, now in pairs
        if was != now
    ]
    was_cash, now_cash = old.cash_flow(), new.cash_flow()
    if was_cash != now_cash:
        said = [
            _NOT_CAPTURED
            if cash is None
            else format_money(cash, signed=True, places=2)
            for cash in (was_cash, now_cash)
        ]
        lines.append(f"Cash: {said[0]} \u2192 {said[1]}")
    return lines


def _spans(spans: tuple[tuple[date, date], ...]) -> str:
    named = [
        f"{format_date(start)} to {format_date(end)}"
        for start, end in spans[:_SPANS_SHOWN]
    ]
    more = len(spans) - len(named)
    if more:
        named.append(f"and {more} more")
    return ", ".join(named)


def _warnings(
    history: PositionHistory,
    old: Fill,
    new: Fill,
) -> list[str]:
    effect = correction_effect(history, new)
    warnings: list[str] = []
    if effect.broken:
        warnings.append(
            "These periods will read as not reconcilable: "
            f"{_spans(effect.broken)}.",
        )
    if effect.next_period_broken:
        warnings.append(
            "The period after the "
            f"{format_date(history.marks[-1].mark_date)} mark will read as "
            "not reconcilable.",
        )
    if effect.restated:
        warnings.append(
            "The figures for these periods will change, including any "
            f"already sent in a digest: {_spans(effect.restated)}.",
        )
    if old.roll_id is not None and old.trade_date != new.trade_date:
        warnings.append(
            "This is one half of a roll. Its other half keeps the date "
            f"{format_date(old.trade_date)} until you correct it too.",
        )
    return warnings


def review_correction(
    entry: CorrectionEntry,
    state: ProgramState,
) -> te.Review:
    """Say what the correction would record.

    Raises:
        TradeEntryError: The correction is refused.

    """
    history = _history(state)
    old = _in_force(history, entry.event_id)
    try:
        new = state.corrected_fill(history, entry.event_id, entry.correction)
    except ValueError as exc:
        raise te.TradeEntryError(f"{exc}.") from exc
    return te.Review(
        summary=(
            f"Correct the {old.kind.value} of {old.terms.describe()} dated "
            f"{format_date(old.trade_date)}. The original stays in the "
            "history, shown as superseded."
        ),
        lines=tuple(_changes(old, new)),
        warnings=tuple(_warnings(history, old, new)),
    )


def record_correction(entry: CorrectionEntry, state: ProgramState) -> None:
    """Record the correction. The operator has confirmed it."""
    state.correct_fill(entry.event_id, entry.correction, confirm=True)
