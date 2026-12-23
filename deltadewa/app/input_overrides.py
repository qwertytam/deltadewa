"""The emergency override and the dividend yield, as review then confirm.

The logic behind `/design`'s Market data controls, with no Dash import, so it
is tested with plain values, like :mod:`deltadewa.app.trade_entry`. Each
action is two steps, the idiom the trade forms use:

1. :func:`review_entry` validates what was typed and says, in words, exactly
   what confirming would do, with a warning when your number is far from the
   feed's. Nothing is written.
2. :func:`record_entry` replays the same parsed entry into
   :class:`~deltadewa.state.ProgramState`.

Each changes what every number on every page is priced on:

* **Override spot or one option's IV**: an emergency tool for when the feed's
  number is wrong, and you must say why. Your value is pinned above the feed
  until you clear it, and every page and the digest list it with its age, the
  feed's figure and your reason.
* **Clear an override**: the feed prices it again.
* **Edit the dividend yield**, or confirm it still holds: never fetched
  (put-call parity cannot separate it from funding and timing), so it is
  typed and confirmed quarterly. Changing it re-solves every option's IV.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from deltadewa.analysis.pricing_resolution import OverrideKind
from deltadewa.formatters.values import (
    format_index,
    format_pct,
    format_vol_points,
)
from deltadewa.portfolio.book_record import (
    MAX_OVERRIDE_REASON,
    MAX_OVERRIDE_VOLATILITY,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from deltadewa.state import ProgramState

__all__ = [
    "EntryKind",
    "InputEntry",
    "InputEntryError",
    "Review",
    "parse_entry",
    "record_entry",
    "review_entry",
]

#: The form's ``target`` for the book's spot and for the dividend yield; an
#: option is ``"iv:<position_id>"``.
TARGET_SPOT: Final = "spot"
TARGET_DIVIDEND: Final = "dividend"
_IV_PREFIX: Final = "iv:"

_LISTED: Final = (
    "Every page and the digest list it, with its age, what the feed says and "
    "your reason, so it is not forgotten."
)

#: A typed IV below this many percent is almost certainly a fraction typed
#: where a percentage was asked for (``0.27`` for 27%), which would price an
#: option at a quarter of one percent.
_MIN_IV_PCT: Final = 1.0
_MAX_IV_PCT: Final = MAX_OVERRIDE_VOLATILITY * 100.0
#: Yields at or above this are not a dividend yield.
_MAX_DIVIDEND_PCT: Final = 20.0


class InputEntryError(ValueError):
    """What was typed cannot be acted on; the message says why."""


class EntryKind(StrEnum):
    """What an entry does."""

    OVERRIDE_SPOT = "override_spot"
    OVERRIDE_IV = "override_iv"
    CLEAR_SPOT = "clear_spot"
    CLEAR_IV = "clear_iv"
    DIVIDEND = "dividend"


@dataclass(frozen=True)
class InputEntry:
    """One parsed, valid entry.

    Attributes:
        kind: What it does.
        value: The index level, the IV as a fraction, or the yield as a
            fraction. ``None`` for a clear.
        position_id: The option, for an IV entry.
        reason: Why, for a set override; ``None`` otherwise.

    """

    kind: EntryKind
    value: float | None
    position_id: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class Review:
    """What confirming an entry would do.

    Attributes:
        summary: One sentence.
        lines: The facts behind it.
        warnings: What to think twice about; never blocks.

    """

    summary: str
    lines: tuple[str, ...]
    warnings: tuple[str, ...] = ()


def _number(raw: object, what: str) -> float:
    """Read a typed number, refusing blanks, text and non-finite values."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise InputEntryError(f"Enter {what}.")
    try:
        value = float(str(raw).replace(",", "").replace("%", "").strip())
    except ValueError as exc:
        raise InputEntryError(f"{what.capitalize()} is not a number.") from exc
    if not math.isfinite(value):
        raise InputEntryError(f"{what.capitalize()} is not a number.")
    return value


def _leg_id(target: str, state: ProgramState) -> str:
    position_id = target.removeprefix(_IV_PREFIX)
    if all(leg.position_id != position_id for leg in state.record.legs):
        raise InputEntryError(
            "That option is no longer in the book; pick it again.",
        )
    return position_id


def _why(raw: object) -> str:
    """Read the reason an override is set for, which it cannot do without."""
    reason = " ".join(str(raw or "").split())
    if not reason:
        raise InputEntryError(
            "Say why you are not using the feed's number; it is shown with "
            "the override.",
        )
    if len(reason) > MAX_OVERRIDE_REASON:
        raise InputEntryError(
            f"Keep the reason to {MAX_OVERRIDE_REASON} characters "
            f"(it is {len(reason)}).",
        )
    return reason


def parse_entry(raw: Mapping[str, Any], state: ProgramState) -> InputEntry:
    """Turn the form's raw values into one valid entry.

    Args:
        raw: ``action`` (``"set"`` or ``"clear"``), ``target`` (``"spot"``,
            ``"dividend"`` or ``"iv:<position_id>"``) and, for a set,
            ``value`` (spot as an index level; an IV or a yield in percent)
            and, for an override, ``reason``.
        state: The program state, for which options exist.

    Returns:
        The entry.

    Raises:
        InputEntryError: If anything is missing, unreadable or implausible.

    """
    target = str(raw.get("target") or "")
    action = str(raw.get("action") or "set")
    if not target:
        raise InputEntryError("Pick the input first.")
    if target == TARGET_DIVIDEND:
        pct = _number(raw.get("value"), "the dividend yield (in %)")
        if not 0.0 <= pct < _MAX_DIVIDEND_PCT:
            raise InputEntryError(
                "A dividend yield is between "
                f"{format_pct(0, of=None, places=0)} and "
                f"{format_pct(_MAX_DIVIDEND_PCT, of=None, places=None)} a "
                "year; "
                f"{format_pct(pct, of=None, places=None)} is not one.",
            )
        return InputEntry(EntryKind.DIVIDEND, pct / 100.0)
    if target == TARGET_SPOT:
        if action == "clear":
            return InputEntry(EntryKind.CLEAR_SPOT, None)
        spot = _number(raw.get("value"), "your spot")
        if spot <= 0.0:
            raise InputEntryError("A spot must be positive.")
        return InputEntry(
            EntryKind.OVERRIDE_SPOT,
            spot,
            reason=_why(raw.get("reason")),
        )
    if not target.startswith(_IV_PREFIX):
        raise InputEntryError("Pick the input first.")
    position_id = _leg_id(target, state)
    if action == "clear":
        return InputEntry(EntryKind.CLEAR_IV, None, position_id)
    pct = _number(raw.get("value"), "your IV (in %)")
    if pct < _MIN_IV_PCT or pct > _MAX_IV_PCT:
        raise InputEntryError(
            "An IV is entered in percent, between "
            f"{format_pct(_MIN_IV_PCT, of=None, places=None)} and "
            f"{format_pct(_MAX_IV_PCT, of=None, places=None)} "
            "(27.5 for 27.5%); "
            f"{format_pct(pct, of=None, places=None)} is not one.",
        )
    return InputEntry(
        EntryKind.OVERRIDE_IV,
        pct / 100.0,
        position_id,
        reason=_why(raw.get("reason")),
    )


def _set_value(entry: InputEntry) -> float:
    """Return the value of an entry that sets one; a clear has none."""
    if entry.value is None:
        raise InputEntryError("Enter a value first.")
    return entry.value


def _set_reason(entry: InputEntry) -> str:
    """Return the reason of an entry that sets an override."""
    if entry.reason is None:
        raise InputEntryError("Say why first.")
    return entry.reason


def _feed_figure(state: ProgramState, entry: InputEntry) -> float | None:
    """Return what the feed says for the entry's input, if it says anything."""
    resolution = state.resolution
    if entry.kind in (EntryKind.OVERRIDE_SPOT, EntryKind.CLEAR_SPOT):
        value = resolution.spot
    elif entry.position_id is not None:
        value = resolution.legs.get(entry.position_id)
    else:
        return None
    if value is None:
        return None
    return value.value if value.from_feed else value.fetched


def _leg_label(state: ProgramState, position_id: str | None) -> str:
    for leg in state.record.legs:
        if leg.position_id == position_id:
            return leg.label()
    return "that option"


def review_entry(entry: InputEntry, state: ProgramState) -> Review:
    """Say what confirming *entry* would do. Writes nothing.

    Raises:
        InputEntryError: If the entry cannot be acted on.

    """
    if entry.kind is EntryKind.DIVIDEND:
        return _review_dividend(entry, state)
    fed = _feed_figure(state, entry)
    if entry.kind is EntryKind.OVERRIDE_SPOT:
        return _review_override_spot(entry, state, fed)
    if entry.kind is EntryKind.OVERRIDE_IV:
        return _review_override_iv(entry, state, fed)
    return _review_clear(entry, state, fed)


def _review_override_spot(
    entry: InputEntry,
    state: ProgramState,
    fed: float | None,
) -> Review:
    value = _set_value(entry)
    ips = state.ips_config
    ivs = (
        (
            "It does not re-solve the IVs read from the chain: they stay "
            "solved at that close's own index level. A lot priced from its "
            "opening fill, with no record of that day, is solved at your spot."
        )
        if state.resolution.priced_session is not None
        else (
            "There is no chain, so only a lot with an opening fill can be "
            "priced; with no record of that day, its IV is solved at your spot."
        )
    )
    lines = [
        "Your spot prices every number on every page until you clear it.",
        _LISTED,
        f"Reason recorded: {_set_reason(entry)}",
        ivs,
    ]
    warnings: list[str] = []
    if fed is not None and fed > 0.0:
        gap = (value - fed) / fed * 100.0
        lines.insert(
            0,
            f"The feed says SPX is {format_index(fed, places=2)}.",
        )
        threshold = (
            ips.market_environment.index_spot_divergence_warn_pct
            if ips is not None
            else None
        )
        if threshold is not None and abs(gap) >= threshold:
            warnings.append(
                "Your spot is "
                f"{format_pct(gap, of=None, places=2, signed=True)} from the "
                "feed's (the policy warns from "
                f"{format_pct(threshold, of=None, places=None)}).",
            )
    return Review(
        "Price the book on spot "
        f"{format_index(value, places=2)} until you clear it.",
        tuple(lines),
        tuple(warnings),
    )


def _as_pct(fraction: float) -> str:
    """Say a rate or volatility held as a fraction."""
    return format_pct(fraction * 100, of=None, places=2)


def _review_override_iv(
    entry: InputEntry,
    state: ProgramState,
    fed: float | None,
) -> Review:
    value = _set_value(entry)
    ips = state.ips_config
    policy = ips.pricing_feed if ips is not None else None
    label = _leg_label(state, entry.position_id)
    lines = [
        f"{label} is priced on your IV until you clear it.",
        _LISTED,
        f"Reason recorded: {_set_reason(entry)}",
    ]
    warnings: list[str] = []
    if fed is not None:
        gap = (value - fed) * 100.0
        lines.insert(
            0,
            f"The feed's IV for it, solved at the book's rate and yield, is "
            f"{_as_pct(fed)}.",
        )
        if policy is not None and abs(gap) >= policy.override_warn_vol_points:
            warnings.append(
                "Your IV is "
                f"{format_vol_points(gap, signed=True)} from the feed's "
                "(the policy warns from "
                f"{format_vol_points(policy.override_warn_vol_points)}).",
            )
    return Review(
        f"Price {label} on IV {_as_pct(value)} until you clear it.",
        tuple(lines),
        tuple(warnings),
    )


def _review_clear(
    entry: InputEntry,
    state: ProgramState,
    fed: float | None,
) -> Review:
    what = (
        "spot"
        if entry.kind is EntryKind.CLEAR_SPOT
        else _leg_label(state, entry.position_id)
    )
    lines: list[str] = []
    if fed is not None:
        shown = format_index(fed, places=2) if what == "spot" else _as_pct(fed)
        lines.append(f"The feed says {shown}, and will price it again.")
    else:
        lines.append(
            "The feed has no figure for it: without one, it will not be "
            "priced.",
        )
    return Review(f"Let the feed price {what} again.", tuple(lines))


def _review_dividend(entry: InputEntry, state: ProgramState) -> Review:
    value = _set_value(entry)
    current = state.record.dividend_yield.value
    return Review(
        f"Set the dividend yield to {_as_pct(value)} (it is "
        f"{_as_pct(current)}), and record it as confirmed today.",
        (
            (
                "It is never fetched: put-call parity measures the dividend, "
                "funding and timing together and cannot isolate it. Confirm "
                "it against the published yield each quarter."
            ),
            (
                "Every option's IV is solved at the book's rate and yield, "
                "so changing it re-solves every IV."
            ),
        ),
    )


def record_entry(entry: InputEntry, state: ProgramState) -> None:
    """Write *entry* to the program state.

    Raises:
        ConfirmationRequiredError: Never: the page's Review then Confirm is
            the gate, so this passes ``confirm=True``.
        ValueError: If the state refuses the value or the option.

    """
    kind = entry.kind
    if kind is EntryKind.DIVIDEND and entry.value is not None:
        state.set_dividend_yield(entry.value, confirm=True)
    elif kind is EntryKind.OVERRIDE_SPOT and entry.value is not None:
        state.set_input_override(
            OverrideKind.SPOT,
            entry.value,
            reason=_set_reason(entry),
            confirm=True,
        )
    elif kind is EntryKind.OVERRIDE_IV and entry.value is not None:
        state.set_input_override(
            OverrideKind.VOLATILITY,
            entry.value,
            reason=_set_reason(entry),
            position_id=entry.position_id,
            confirm=True,
        )
    elif kind is EntryKind.CLEAR_SPOT:
        state.clear_input_override(OverrideKind.SPOT, confirm=True)
    elif kind is EntryKind.CLEAR_IV:
        state.clear_input_override(
            OverrideKind.VOLATILITY,
            position_id=entry.position_id,
            confirm=True,
        )
