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

from deltadewa.app import trade_entry as te
from deltadewa.clock import program_now
from deltadewa.formatters.values import format_currency
from deltadewa.portfolio.history import (
    FillCorrection,
    FillKind,
    is_after_mark,
)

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
        else f"{fill.price_per_share:,.2f}"
    )
    return (
        f"{fill.kind.value} {fill.quantity:+d} x {fill.terms.describe()} "
        f"at {price}, dated {fill.trade_date}"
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
            f"Trade date is {traded}, after today ({today}).",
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
    if isinstance(value, float):
        return f"{value:,.2f}"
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
        ("Strike", old.terms.strike, new.terms.strike),
        ("Expiry", old.terms.expiry, new.terms.expiry),
        ("Quantity", old.quantity, new.quantity),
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
            else format_currency(cash, show_sign=True)
            for cash in (was_cash, now_cash)
        ]
        lines.append(f"Cash: {said[0]} \u2192 {said[1]}")
    return lines


def _warnings(
    history: PositionHistory,
    old: Fill,
    new: Fill,
) -> list[str]:
    warnings: list[str] = []
    booked = history.booked_at(old)
    split = [
        mark.mark_date
        for mark in history.marks
        if (booked <= mark.marked_at)
        == is_after_mark(new.trade_date, booked, mark)
    ]
    if split:
        warnings.append(
            f"Dated {new.trade_date}, this trade's cash and its lot fall on "
            f"different sides of the {split[0]} mark: the periods around it "
            "will read as not reconcilable.",
        )
    elif history.marks and booked <= history.marks[-1].marked_at:
        warnings.append(
            "A weekly mark has been taken since this trade: figures already "
            "reported for that period will change.",
        )
    if (old.trade_date, old.price_per_share) != (
        new.trade_date,
        new.price_per_share,
    ):
        used = [
            mark.mark_date
            for mark in history.marks
            for leg in mark.legs
            if leg.position_id == old.position_id
            and leg.volatility_origin == "FILL"
        ]
        if old.kind is FillKind.OPEN and used:
            warnings.append(
                f"The {used[0]} mark priced this lot from the recorded "
                "price, and a mark is never recomputed: its period will read "
                "as not reconcilable.",
            )
    if old.roll_id is not None and old.trade_date != new.trade_date:
        warnings.append(
            "This is one half of a roll. Its other half keeps the date "
            f"{old.trade_date} until you correct it too.",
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
            f"{old.trade_date}. The original stays in the history, shown as "
            "superseded."
        ),
        lines=tuple(_changes(old, new)),
        warnings=tuple(_warnings(history, old, new)),
    )


def record_correction(entry: CorrectionEntry, state: ProgramState) -> None:
    """Record the correction. The operator has confirmed it."""
    state.correct_fill(entry.event_id, entry.correction, confirm=True)
