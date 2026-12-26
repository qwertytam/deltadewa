"""The sentences the program says, as templates with typed slots (12a.1).

:func:`~deltadewa.analysis.vocabulary.say` prints one status word. This
module does the same for a sentence: a template whose blanks each have a kind
(a status word, a sum of money, a date) and are formatted by that kind, so a
template can be checked **without rendering a page**:

* every slot in the text is declared, and every declared slot is in the text;
* the longest rendering the slots allow is no more than
  :data:`MAX_WORDS` words (style rule 2);
* a template that carries a verdict puts it in its first
  :data:`VERDICT_WITHIN` words (rule 1).

``tests/test_sentences.py`` runs those checks over :data:`SENTENCES`.

Rounding follows the slot's kind and the :class:`Context`: a card shows what
a decision needs, a detail shows the figure (rule 4). No call site chooses
places.

**Opt in, a template at a time.** A sentence is registered by the PR that
writes it; what is not registered yet is held to the prose standard by the
render ratchets in ``tests/test_prose_standard.py``. Nothing here is a
status word: those stay in :mod:`~deltadewa.analysis.vocabulary`.

It sits beside ``vocabulary`` and imports it, so a module that
``vocabulary`` itself imports (``queue_items``, for one) cannot use it.
"""

# ruff: file-ignore[missing-f-string-syntax]  # a template's {blank} is not an f-string
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.convexity_band import NOT_MEASURED
from deltadewa.analysis.delta_ratio_text import DELTA_RATIO_TEMPLATE
from deltadewa.analysis.queue_items import Level
from deltadewa.analysis.vocabulary import VOCABULARY, say
from deltadewa.formatters.values import (
    EDGE_MAX_PLACES,
    format_count,
    format_date,
    format_money,
    format_multiple,
    format_pct,
    format_pp,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "DATE",
    "MAX_WORDS",
    "MONEY",
    "MULTIPLE",
    "PCT",
    "PP",
    "SENTENCES",
    "SPAN",
    "VERDICT_WITHIN",
    "Context",
    "Edged",
    "Sentence",
    "Slot",
    "SlotSpec",
    "count",
    "fill",
    "longest_rendering",
    "phrase",
    "sentence",
    "slots_in",
    "verdict_position",
    "word",
]

#: The most words any registered template may take (rule 2: aim for 20; over
#: 30 is a FAIL in ``prose-auditor``).
MAX_WORDS: Final = 30
#: A verdict slot must start within this many words (rule 1).
VERDICT_WITHIN: Final = 3

#: A percentage from this size up is whole on a card (style rule 4).
_WHOLE_FROM: Final = 10.0
#: A day count from which a card says "about N months".
_ABOUT_MONTHS_FROM: Final = 60
#: Display rounding only: a span said as months on a card is never a window
#: (a roll window is calendar months from the leg's own expiry).
_DAYS_PER_MONTH: Final = 365.25 / 12

_SLOT = re.compile(r"\{(\w+)\}")


class Slot(StrEnum):
    """What a blank holds, and so what formats it."""

    WORD = "word"
    MONEY = "money"
    PCT = "pct"
    PP = "pp"
    MULTIPLE = "multiple"
    DATE = "date"
    SPAN = "span"
    COUNT = "count"
    PHRASE = "phrase"


class Context(StrEnum):
    """Where a figure is read: a card or line, or a table and a full report."""

    CARD = "card"
    DETAIL = "detail"


@dataclass(frozen=True)
class SlotSpec:
    """One blank: its kind, and what the kind needs to be checked.

    Attributes:
        kind: What the blank holds.
        enum: For a ``WORD``, the status enum whose member fills it.
        noun: For a ``COUNT``, the singular noun counted.
        words: For a ``PHRASE``, the most words it may hold.

    """

    kind: Slot
    enum: type[StrEnum] | None = None
    noun: str | None = None
    words: int | None = None

    def __post_init__(self) -> None:
        """Refuse a spec that lacks what its kind needs."""
        needs = {
            Slot.WORD: self.enum,
            Slot.COUNT: self.noun,
            Slot.PHRASE: self.words,
        }
        if self.kind in needs and needs[self.kind] is None:
            msg = f"a {self.kind.value} slot needs its own detail"
            raise ValueError(msg)


@dataclass(frozen=True)
class Edged:
    """A percentage graded against a band edge, shown without crossing it.

    A card rounds to whole percent, except that a reading is never rounded
    across the edge it is graded against: 9.96 against a floor of 10 shows
    as 9.96, not 10 (#436).

    Attributes:
        value: The reading, as a percent number.
        edge: The band edge it is graded against.

    """

    value: float
    edge: float


def word(enum: type[StrEnum]) -> SlotSpec:
    """Declare a status-word blank, filled by a member of *enum*."""
    return SlotSpec(Slot.WORD, enum=enum)


def phrase(words: int) -> SlotSpec:
    """Declare a phrase blank of at most *words* words."""
    return SlotSpec(Slot.PHRASE, words=words)


def count(noun: str) -> SlotSpec:
    """Declare a count blank of *noun*."""
    return SlotSpec(Slot.COUNT, noun=noun)


MONEY: Final = SlotSpec(Slot.MONEY)
PCT: Final = SlotSpec(Slot.PCT)
PP: Final = SlotSpec(Slot.PP)
MULTIPLE: Final = SlotSpec(Slot.MULTIPLE)
DATE: Final = SlotSpec(Slot.DATE)
SPAN: Final = SlotSpec(Slot.SPAN)


@dataclass(frozen=True)
class Sentence:
    """One template.

    Attributes:
        key: Where it is said, as ``surface.thing``.
        text: The words, with ``{name}`` for each blank.
        slots: Each blank's spec.

    """

    key: str
    text: str
    slots: Mapping[str, SlotSpec] = field(default_factory=dict)


def slots_in(text: str) -> tuple[str, ...]:
    """Return the blanks *text* names, in order."""
    return tuple(_SLOT.findall(text))


def _edged(value: Edged, kind: Slot = Slot.PCT) -> str:
    """Round to the fewest places that keep the reading off the edge.

    A percent from 10 up is whole; one under 10 keeps a place, since a whole
    number would hide most of it (0.46 as "0%", against a ceiling of 2). A
    multiple always keeps a place (2.96 is shown as 2.96 against a floor of 3,
    never as 3.0).
    """
    multiple = kind is Slot.MULTIPLE
    first = 1 if multiple or abs(value.value) < _WHOLE_FROM else 0
    for places in range(first, EDGE_MAX_PLACES + 1):
        shown = round(value.value, places)
        if (shown >= value.edge) == (value.value >= value.edge) and (
            shown != value.edge or value.value == value.edge
        ):
            break
    else:
        places = EDGE_MAX_PLACES
    if multiple:
        return format_multiple(value.value, places=places)
    return format_pct(value.value, of=None, places=places)


def _span(days: float, context: Context) -> str:
    if context is Context.CARD and days >= _ABOUT_MONTHS_FROM:
        return f"about {format_count(round(days / _DAYS_PER_MONTH), 'month')}"
    return format_count(days, "day")


def _text_slot(spec: SlotSpec, value: object) -> str:
    """Return a WORD, PHRASE or DATE blank, or refuse the value."""
    if spec.kind is Slot.WORD:
        enum = spec.enum
        if enum is None or not isinstance(value, enum):
            msg = f"a status word of {enum}, got {value!r}"
            raise TypeError(msg)
        return say(value)
    if spec.kind is Slot.PHRASE:
        text = str(value)
        if spec.words is not None and len(text.split()) > spec.words:
            msg = f"a phrase of at most {spec.words} words, got {text!r}"
            raise ValueError(msg)
        return text
    if not isinstance(value, date):
        msg = f"a date, got {value!r}"
        raise TypeError(msg)
    return format_date(value)


def _number_slot(spec: SlotSpec, value: object, context: Context) -> str:
    """Return a MONEY, PCT, PP, MULTIPLE, SPAN or COUNT blank."""
    card = context is Context.CARD
    kind = spec.kind
    if kind in {Slot.PCT, Slot.MULTIPLE} and isinstance(value, Edged) and card:
        return _edged(value, kind)
    number = _number(value)
    if kind is Slot.MONEY:
        return format_money(number, compact=card)
    if kind is Slot.PCT:
        return format_pct(number, of=None, places=0 if card else 1)
    if kind is Slot.PP:
        return format_pp(number, places=0 if card else 1)
    if kind is Slot.MULTIPLE:
        return format_multiple(number, places=1 if card else 2)
    if kind is Slot.SPAN:
        return _span(number, context)
    return format_count(number, spec.noun or "")


def fill(spec: SlotSpec, value: object, context: Context) -> str:
    """Return *value* as *spec*'s kind says it, for *context*.

    Raises:
        TypeError: If *value* is not what the kind holds.
        ValueError: If a phrase is longer than its declared maximum.

    """
    if spec.kind in {Slot.WORD, Slot.PHRASE, Slot.DATE}:
        return _text_slot(spec, value)
    return _number_slot(spec, value, context)


def _number(value: object) -> float:
    """Return *value* as a number, or refuse it."""
    if isinstance(value, Edged):
        return value.value
    if isinstance(value, bool) or not isinstance(value, int | float):
        msg = f"a number, got {value!r}"
        raise TypeError(msg)
    return float(value)


def sentence(key: str, /, *, context: Context, **values: object) -> str:
    """Say the registered sentence *key*, each blank filled by its kind.

    Raises:
        KeyError: If *key* is not registered.
        TypeError: If a blank holds a value of the wrong kind.
        ValueError: If a blank is missing or extra, or a phrase is too long.

    """
    entry = SENTENCES[key]
    if set(values) != set(entry.slots):
        msg = f"{key}: blanks {sorted(entry.slots)}, got {sorted(values)}"
        raise ValueError(msg)
    return _SLOT.sub(
        lambda found: fill(
            entry.slots[found.group(1)],
            values[found.group(1)],
            context,
        ),
        entry.text,
    )


def _words(text: str) -> int:
    """Count the words in *text*: a lone mark of punctuation is not one."""
    return sum(any(ch.isalnum() for ch in token) for token in text.split())


def _longest_word(spec: SlotSpec) -> int:
    """Return the most words the blank *spec* can print."""
    kind = spec.kind
    if kind is Slot.WORD and spec.enum is not None:
        return max(_words(w.text) for w in VOCABULARY[spec.enum].values())
    if kind is Slot.PHRASE:
        return spec.words or 0
    return {
        Slot.DATE: 3,
        Slot.SPAN: 3,
        Slot.COUNT: 2,
        Slot.PP: 2,
    }.get(kind, 1)


def longest_rendering(entry: Sentence) -> int:
    """Return the most words *entry* can print, every blank at its longest."""
    fixed = _words(_SLOT.sub(" ", entry.text))
    return fixed + sum(_longest_word(spec) for spec in entry.slots.values())


def verdict_position(entry: Sentence) -> int | None:
    """Return the word a verdict first appears at, or ``None`` if none does.

    A verdict is a ``WORD`` blank whose enum carries a level (it asks
    something of the reader). Counted from 0, by the words before it.
    """
    for found in _SLOT.finditer(entry.text):
        spec = entry.slots[found.group(1)]
        if spec.kind is not Slot.WORD or spec.enum is None:
            continue
        if any(w.level is not None for w in VOCABULARY[spec.enum].values()):
            return _words(entry.text[: found.start()])
    return None


#: Every registered sentence, by key. A PR that writes a sentence adds it.
_REGISTERED: Final[tuple[Sentence, ...]] = (
    Sentence(
        "changes.unavailable",
        "What changed could not be worked out ({reason}), so no change is "
        "listed.",
        {"reason": phrase(6)},
    ),
    Sentence(
        "changes.trades_unavailable",
        "This week's trades could not be read ({reason}).",
        {"reason": phrase(6)},
    ),
    Sentence("changes.no_trades", "No trade was recorded this week."),
    Sentence(
        "digest.report_link",
        "The full report for this week: {url}",
        {"url": phrase(1)},
    ),
    Sentence(
        "digest.report_saved",
        "The full report for this week is saved on the server as {name}.",
        {"name": phrase(1)},
    ),
    Sentence(
        "digest.report_missing",
        "The full report for this week could not be built, so there is none "
        "to read. The log has the cause.",
    ),
    Sentence(
        "glance.line",
        "{verdict} \u00b7 {what} \u00b7 band {band}",
        {"verdict": phrase(6), "what": phrase(8), "band": phrase(12)},
    ),
    Sentence(
        "glance.line_was",
        "{verdict} \u00b7 {what}, was {prior} \u00b7 band {band}",
        {
            "verdict": phrase(6),
            "what": phrase(8),
            "prior": phrase(4),
            "band": phrase(10),
        },
    ),
    Sentence(
        "glance.market",
        "{verdict} \u00b7 {what}",
        {"verdict": phrase(3), "what": phrase(12)},
    ),
    Sentence(
        "glance.market_was",
        "{verdict} \u00b7 {what}, was {prior}",
        {"verdict": phrase(3), "what": phrase(12), "prior": phrase(4)},
    ),
    Sentence(
        "glance.unmeasured",
        f"{NOT_MEASURED.capitalize()} \u00b7 {{what}} \u00b7 {{why}}",
        {"what": phrase(6), "why": phrase(16)},
    ),
    Sentence(
        "glance.unavailable",
        "The readings could not be built ({reason}), so this digest cannot "
        "say where the program stands.",
        {"reason": phrase(6)},
    ),
    Sentence(
        "glance.no_prior",
        "No prior reading: {names}.",
        {"names": phrase(20)},
    ),
    Sentence(
        "glance.first_run",
        "No prior reading yet: this is the first snapshot.",
    ),
    Sentence(
        "history.roll_cost",
        "The roll on {date} cost {net} net (paid {paid}, received "
        "{received}, fees {fees}).",
        {
            "date": DATE,
            "net": MONEY,
            "paid": MONEY,
            "received": MONEY,
            "fees": MONEY,
        },
    ),
    Sentence(
        "history.roll_credit",
        "The roll on {date} brought in {net} net (paid {paid}, received "
        "{received}, fees {fees}).",
        {
            "date": DATE,
            "net": MONEY,
            "paid": MONEY,
            "received": MONEY,
            "fees": MONEY,
        },
    ),
    Sentence(
        "history.roll_unmeasured",
        "The roll on {date} has no total: a price or a fee was not captured.",
        {"date": DATE},
    ),
    Sentence("roll.forecast_by", "Forecast: by {date}.", {"date": DATE}),
    Sentence("queue.by", "By {date}.", {"date": DATE}),
    Sentence(
        "queue.line",
        "{level} \u00b7 {what} \u00b7 {when} \u00b7 {link}",
        {
            "level": word(Level),
            "what": phrase(12),
            "when": phrase(7),
            "link": phrase(7),
        },
    ),
    Sentence(
        "queue.line_undated",
        "{level} \u00b7 {what} \u00b7 {link}",
        {"level": word(Level), "what": phrase(12), "link": phrase(7)},
    ),
    Sentence("queue.when_by", "by {date}", {"date": DATE}),
    Sentence("queue.when_do_now", "do now"),
    Sentence("queue.when_decide_now", "decide now"),
    Sentence(
        "queue.when_decide_now_act_by",
        "decide now; act by {date}",
        {"date": DATE},
    ),
    Sentence(
        "review.clearing_reprices_carry",
        "Clearing the override reprices the book: carry {was} to {now}.",
        {"was": phrase(10), "now": phrase(10)},
    ),
    Sentence(
        "review.clearing_reprices_convexity",
        "Convexity {was} to {now}.",
        {"was": phrase(10), "now": phrase(10)},
    ),
    Sentence(
        "review.clearing_unprices",
        "Clearing the override leaves the book unpriced: the feed cannot "
        "price what it stands in for.",
    ),
    Sentence("queue.decide_now", "Decide now."),
    Sentence(
        "crash.answer",
        "The hedge {change} if SPX moves {shock}, offsetting {offset} of the "
        "loss.",
        {"change": phrase(3), "shock": PCT, "offset": MULTIPLE},
    ),
    Sentence(
        "crash.answer_no_underlying",
        "The hedge {change} if SPX moves {shock}; there is no underlying loss "
        "to offset.",
        {"change": phrase(3), "shock": PCT},
    ),
    Sentence(
        "crash.dials_footnote",
        "The dials move this scenario only; the cards above and the annual "
        "carry stay at the IPS crash.",
    ),
    Sentence(
        "positions.answer",
        "{lots} in {structures}; next roll: {roll}.",
        {
            "lots": count("lot"),
            "structures": count("structure"),
            "roll": phrase(6),
        },
    ),
    Sentence(
        "positions.rolls_intro",
        "Each lot's roll action, then any monetization the IPS schedule asks "
        "for.",
    ),
    Sentence(
        "positions.convexity_bars",
        "Each bar is the whole book's crash convexity at the IPS crash.",
    ),
    Sentence(
        "positions.expired_note",
        "An expired lot is left out of the book's convexity.",
    ),
    Sentence(
        "positions.monetization",
        "The long puts' gain on premium paid is {gain}. The IPS schedule sells "
        "{sell} of them, {harvest} to harvest.",
        {"gain": PCT, "sell": PCT, "harvest": MONEY},
    ),
    Sentence(
        "positions.monetization_unread",
        f"The long puts' gain on premium paid is {NOT_MEASURED}. The IPS "
        "schedule sells {sell} of them, {harvest} to harvest.",
        {"sell": PCT, "harvest": MONEY},
    ),
    Sentence(
        "queue.decide_now_act_by",
        "Decide now; act by {date}.",
        {"date": DATE},
    ),
    Sentence("queue.do_now", "Do now."),
    Sentence(
        "queue.first_digest_day",
        "{date}, the first weekly digest on record",
        {"date": DATE},
    ),
    Sentence(
        "report.bad_name",
        "No report has that name: a report is named by its date.",
    ),
    Sentence(
        "report.missing",
        "There is no full report for {date}. The weekly job writes one "
        "when the book is priced.",
        {"date": DATE},
    ),
    Sentence(
        "report.unreadable",
        "The full report for {date} is there but could not be read.",
        {"date": DATE},
    ),
    Sentence(
        "review.accepted_until",
        "Accepted until {date}.",
        {"date": DATE},
    ),
    Sentence(
        "review.due",
        "Quarterly review (due {date})",
        {"date": DATE},
    ),
    Sentence("review.none", "Quarterly review (no review recorded yet)"),
    Sentence(
        "standing.inside",
        "{inside} of {total} inside their bands.",
        {"inside": phrase(1), "total": count("reading")},
    ),
    Sentence("standing.outside", "Outside: {names}.", {"names": phrase(14)}),
    Sentence(
        "standing.unmeasured",
        f"{NOT_MEASURED.capitalize()}: {{names}}.",
        {"names": phrase(14)},
    ),
    Sentence(
        "triggers.delta_ratio",
        DELTA_RATIO_TEMPLATE,
        {"net": PCT, "gross": PCT, "target": PCT, "pp": PP},
    ),
)

SENTENCES: Final[dict[str, Sentence]] = {s.key: s for s in _REGISTERED}
