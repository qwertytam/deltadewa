"""Render the action queue in the weekly digest (9c.4, B1).

The queue sits at the top of the digest, under the subject (which is its
headline) and above "What changed". Each item is one reading for the
reader: the verdict first, the date it is due by, why, and what doing it looks
like. The pages draw the same items with Dash (``app/queue_block.py``); both
read the one :class:`~deltadewa.analysis.queue_items.ActionQueue`.
"""

from __future__ import annotations

import logging
from html import escape
from typing import TYPE_CHECKING, Final

from deltadewa.analysis.breach_escalation import BreachState
from deltadewa.analysis.breach_text import breach_line, needs_word
from deltadewa.analysis.queue_items import ActionQueue, Level, Where
from deltadewa.analysis.queue_sources import stood_day
from deltadewa.analysis.roll_planner import RollAction
from deltadewa.analysis.runs import describe_weeks
from deltadewa.analysis.sentences import Context, sentence
from deltadewa.analysis.vocabulary import say
from deltadewa.formatters.values import (
    format_count,
    format_date,
    plural_phrase,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from deltadewa.analysis.queue_items import ActionItem, QueueOutcome

__all__ = [
    "CHOICES_HEADING",
    "QUEUE_QUESTION",
    "QUIET_HEADING",
    "QUIET_SENTENCE",
    "READING_COLUMNS",
    "item_facts",
    "link_label",
    "on_breach_sentence",
    "queue_html",
    "queue_line",
    "queue_lines_html",
    "queue_lines_markdown",
    "queue_markdown",
    "quiet_line",
    "reading_cells",
]

_logger = logging.getLogger(__name__)

#: The levels that ask something, in the order they are listed.
_ASKING = (Level.DO, Level.LOOK)

_NOTHING_SENTENCE = (
    f"{say(Level.NOTHING)}: every IPS band the program checks is met, and "
    "nothing else is due."
)
#: Over the quiet lines, and in place of the sentence above when the only
#: items are quiet ones: a breach is then standing, so "every band is met"
#: would be untrue.
QUIET_HEADING = (
    f"{say(Level.NOTHING)}: accepted until the next review is overdue"
)
QUIET_SENTENCE = (
    f"{say(Level.NOTHING)}. What you have accepted is listed below; each is "
    f"still {say(BreachState.BREACH)}."
)
_UNAVAILABLE_SENTENCE = (
    "The action queue could not be built ({reason}), so this report cannot "
    "tell you whether anything needs doing. Check /monitor and the server log."
)


#: The columns of an item's readings table, on every surface that draws one.
READING_COLUMNS = ("Reading", "Now", "Policy", "Needs")
CHOICES_HEADING = "Your choices"

#: What a closing link says, by where it goes, so it names its destination.
_LINKS = {
    Where.COMPLIANCE: "See the compliance table",
    Where.MARKET_ENVIRONMENT: "See the market environment",
    Where.ROLL_PLAN: "Open the Roll plan",
    Where.ROLL_STATUS: "See Roll status by tranche",
    Where.MARKET_DATA: "Open Market data",
    Where.HEDGE_TRIGGERS: "See the Hedge rebalance triggers",
    Where.CONVEXITY_CLIFF: "See the Convexity cliff",
    Where.MONETIZATION: "Open Monetization",
    Where.TRADES: "Open the trade forms",
    Where.REVIEW: "Open the quarterly review",
    Where.BOOK_CHANGES: "See Book changes",
}


#: Zone 1's question, on the pages and in the digest (12b).
QUEUE_QUESTION = "Does anything need doing?"

#: The most words a line gives an item's subject; the card has the rest.
_SUBJECT_WORDS: Final = 12


def link_label(item: ActionItem) -> str:
    """Name where an item's link goes."""
    if item.needs_decision:
        return "Record your choice in the quarterly review"
    return _LINKS[item.where]


def _subject(item: ActionItem) -> tuple[str, bool]:
    """Return an item's subject for its line, and whether it was cut short."""
    words = item.what.split()
    if len(words) <= _SUBJECT_WORDS:
        return item.what, False
    return " ".join(words[:_SUBJECT_WORDS]) + "\u2026", True


def _when(item: ActionItem) -> str | None:
    """Say when an item is due, or ``None`` when it has no day to name.

    A dated item says its day. A Do-this with none says it is owed now; a
    decision also says the day its action is due when it has one (#677).
    """
    context = Context.CARD
    if item.by is not None:
        return sentence("queue.when_by", context=context, date=item.by)
    if item.level is not Level.DO:
        return None
    if not item.needs_decision:
        return sentence("queue.when_do_now", context=context)
    if item.act_by is None:
        return sentence("queue.when_decide_now", context=context)
    return sentence(
        "queue.when_decide_now_act_by",
        context=context,
        date=item.act_by,
    )


def queue_line(item: ActionItem) -> tuple[str, str, bool]:
    """Say an item in one line, and name its link: ``(line, link, cut)``.

    ``<LEVEL> \u00b7 <subject> \u00b7 <when> \u00b7 <link>``: the level's
    word, the subject (at most twelve words), the day or "now", and where
    it goes. The pages and the digest's first zone both say it this way.
    """
    subject, cut = _subject(item)
    link = link_label(item)
    when = _when(item)
    if when is None:
        line = sentence(
            "queue.line_undated",
            context=Context.CARD,
            level=item.level,
            what=subject,
            link=link,
        )
    else:
        line = sentence(
            "queue.line",
            context=Context.CARD,
            level=item.level,
            what=subject,
            when=when,
            link=link,
        )
    return line, link, cut


def reading_cells(item: ActionItem) -> list[tuple[str, str, str, str]]:
    """Return an item's readings as table cells, one row per breach."""
    return [
        (
            reading.metric + (f" ({reading.run})" if reading.run else ""),
            reading.now,
            reading.policy,
            needs_word(reading),
        )
        for reading in item.readings
    ]


def reading_lines(item: ActionItem) -> list[str]:
    """Return an item's readings as lines, for a surface with no table."""
    return [
        f"{breach_line(reading)}, needs {needs_word(reading)}"
        for reading in item.readings
    ]


def _run_fact(item: ActionItem) -> str | None:
    """Say how long an item has stood, once, whatever the rows beneath say.

    An item with one reading says "Standing since <date>". With several, the
    rows either agree (the item says so for all of them) or differ, in which
    case each row says its own run and the item names the oldest, so a
    standing breach beside a new one never reads as both (B10 close-out).
    """
    if item.weeks is None or item.since is None:
        return None
    stood = stood_day(item.since, item.start)
    weeks = describe_weeks(
        item.weeks,
        item.unrecorded_weeks,
        start=item.start,
    )
    rows = item.readings
    if len(rows) < 2:
        return f"Standing since {stood} ({weeks})."
    if any(reading.run for reading in rows):
        return None
    which = "Both" if len(rows) == 2 else f"All {len(rows)}"
    return f"{which} readings have stood since {stood} ({weeks})."


def item_facts(item: ActionItem, stale_mark: str | None) -> list[str]:
    """Return an item's supporting facts, one short sentence each.

    The date it is due by, how long it has stood, what doing it looks like,
    and, when it rests on old prices, the mark saying so. The reason, the
    readings and the choices are laid out above and below them, in the same
    order, on every surface.
    """
    facts = []
    if item.by is not None:
        facts.append(sentence("queue.by", context=Context.CARD, date=item.by))
    elif item.level is Level.DO:
        # "Due now" also named a roll at ROLL NOW and a review never held;
        # an undated item owes its decision, or its task, now (#658).
        if item.needs_decision and item.act_by is not None:
            facts.append(
                sentence(
                    "queue.decide_now_act_by",
                    context=Context.CARD,
                    date=item.act_by,
                ),
            )
        else:
            key = "queue.decide_now" if item.needs_decision else "queue.do_now"
            facts.append(sentence(key, context=Context.CARD))
    run = _run_fact(item)
    if run is not None:
        facts.append(run)
    elif item.since is not None and not any(r.run for r in item.readings):
        facts.append(f"Since {format_date(item.since)}.")
    if item.how:
        facts.append(f"How: {item.how}")
    if item.stale and stale_mark is not None:
        facts.append(f"Read {stale_mark}.")
    return facts


def quiet_line(item: ActionItem, stale_mark: str | None) -> str:
    """Return an accepted breach's one line, marked when its prices are old."""
    if item.stale and stale_mark is not None:
        return f"{item.what} (read {stale_mark})"
    return item.what


def _stale_mark(outcome: QueueOutcome) -> str | None:
    """Return the words an item resting on old prices carries, if any."""
    return outcome.stale_mark if isinstance(outcome, ActionQueue) else None


def _notes_markdown(notes: Sequence[str]) -> list[str]:
    """Return what is said beside the queue, one caveat line each."""
    return [line for note in notes for line in (f"> ⚠ {note}", "")]


def _notes_html(notes: Sequence[str]) -> list[str]:
    """Return what is said beside the queue, one caveat block each."""
    return [
        f'<div class="caveat">&#9888;&#160;{escape(note)}</div>'
        for note in notes
    ]


def _unavailable_markdown(
    reason: str,
    notes: Sequence[str] = (),
    *,
    heading: str = "The action queue",
) -> list[str]:
    """Say the queue could not be built: static text, which cannot raise."""
    return [
        f"## {heading}",
        "",
        "> ⚠ " + _UNAVAILABLE_SENTENCE.format(reason=reason),
        "",
        *_notes_markdown(notes),
    ]


def _unavailable_html(
    reason: str,
    notes: Sequence[str] = (),
    *,
    heading: str = "The action queue",
) -> str:
    """Say the queue could not be built, as HTML: static, cannot raise."""
    said = _UNAVAILABLE_SENTENCE.format(reason=reason)
    return "\n".join(
        [
            (
                f"<h2>{escape(heading)}</h2>\n"
                '<div class="caveat">&#9888;&#160;'
                f"<strong>{escape(said)}</strong></div>"
            ),
            *_notes_html(notes),
        ],
    )


def _markdown_body(item: ActionItem, mark: str | None) -> list[str]:
    """Return the lines under an item's title, in every surface's order."""
    body = [item.why] if item.why else []
    body += reading_lines(item)
    body += item_facts(item, mark)
    if item.choices:
        body.append(f"{CHOICES_HEADING}:")
        body += [
            f"{number}. {choice.label}. {choice.detail}"
            for number, choice in enumerate(item.choices, start=1)
        ]
    if item.default:
        body.append(item.default)
    return body


def _html_body(item: ActionItem, mark: str | None) -> str:
    """Return the same, as HTML: the readings in a table, the choices listed."""
    parts = [f"<p>{escape(item.why)}</p>"] if item.why else []
    if item.readings:
        head = "".join(f"<th>{escape(c)}</th>" for c in READING_COLUMNS)
        rows = "".join(
            "<tr>" + "".join(f"<td>{escape(c)}</td>" for c in cells) + "</tr>"
            for cells in reading_cells(item)
        )
        parts.append(f"<table><tr>{head}</tr>{rows}</table>")
    facts = "".join(
        f"<li>{escape(fact)}</li>" for fact in item_facts(item, mark)
    )
    if facts:
        parts.append(f"<ul>{facts}</ul>")
    if item.choices:
        listed = "".join(
            f"<li><strong>{escape(c.label)}.</strong> {escape(c.detail)}</li>"
            for c in item.choices
        )
        parts.append(f"<p>{escape(CHOICES_HEADING)}</p><ol>{listed}</ol>")
    if item.default:
        parts.append(f"<p>{escape(item.default)}</p>")
    return "".join(parts)


def _markdown_items(outcome: QueueOutcome) -> list[str]:
    """Render the queue as markdown lines, headed "The action queue"."""
    lines = ["## The action queue", ""]
    if not isinstance(outcome, ActionQueue):
        return _unavailable_markdown(outcome.reason, outcome.notes)
    lines += _notes_markdown(outcome.notes)
    if not outcome.items:
        return [*lines, _NOTHING_SENTENCE, ""]
    if not outcome.asking():
        lines += [QUIET_SENTENCE, ""]
    mark = _stale_mark(outcome)
    for level in _ASKING:
        items = outcome.top(level)
        if not items:
            continue
        lines += [f"**{level.value}**", ""]
        for item in items:
            lines.append(f"- **{item.what}**")
            lines += [f"  - {line}" for line in _markdown_body(item, mark)]
        lines.append("")
    quiet = outcome.quiet()
    if quiet:
        lines += [f"**{QUIET_HEADING}**", ""]
        lines += [f"- {quiet_line(item, mark)}" for item in quiet]
        lines.append("")
    return lines


def _html_items(outcome: QueueOutcome) -> str:
    """Render the queue as HTML, headed "The action queue"."""
    head = "<h2>The action queue</h2>"
    if not isinstance(outcome, ActionQueue):
        return _unavailable_html(outcome.reason, outcome.notes)
    parts = [head, *_notes_html(outcome.notes)]
    if not outcome.items:
        parts.append(f"<p>{escape(_NOTHING_SENTENCE)}</p>")
        return "\n".join(parts)
    mark = _stale_mark(outcome)
    if not outcome.asking():
        parts.append(f"<p>{escape(QUIET_SENTENCE)}</p>")
    for level in _ASKING:
        items = outcome.top(level)
        if not items:
            continue
        parts.append(f"<p><strong>{escape(level.value)}</strong></p>")
        rows = [
            f"<li><strong>{escape(item.what)}</strong>"
            f"{_html_body(item, mark)}</li>"
            for item in items
        ]
        parts.append("<ul>\n" + "\n".join(rows) + "\n</ul>")
    quiet = outcome.quiet()
    if quiet:
        parts.append(f"<p><strong>{escape(QUIET_HEADING)}</strong></p>")
        rows = [f"<li>{escape(quiet_line(item, mark))}</li>" for item in quiet]
        parts.append("<ul>\n" + "\n".join(rows) + "\n</ul>")
    return "\n".join(parts)


def queue_markdown(outcome: QueueOutcome) -> list[str]:
    """Render the queue as markdown lines, headed "The action queue".

    Total: if drawing an item raises, the section says the queue could not be
    built, as the pages' block does, rather than costing the whole digest.
    """
    try:
        return _markdown_items(outcome)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _logger.exception("action queue: drawing it in the digest FAILED")
        return _unavailable_markdown(type(exc).__name__, outcome.notes)


def queue_html(outcome: QueueOutcome) -> str:
    """Render the queue as HTML, headed "The action queue".

    Total, for the reason :func:`queue_markdown` is.
    """
    try:
        return _html_items(outcome)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _logger.exception("action queue: drawing it in the digest FAILED")
        return _unavailable_html(type(exc).__name__, outcome.notes)


def _line_items(outcome: ActionQueue) -> list[str]:
    """Return the queue's lines, asked-for items first, then the quiet ones."""
    lines = [
        queue_line(item)[0] for level in _ASKING for item in outcome.top(level)
    ]
    mark = _stale_mark(outcome)
    return lines + [quiet_line(item, mark) for item in outcome.quiet()]


def _lines_markdown(outcome: QueueOutcome) -> list[str]:
    """Render zone 1 as markdown: one line per item, or one sentence."""
    if not isinstance(outcome, ActionQueue):
        return _unavailable_markdown(
            outcome.reason,
            outcome.notes,
            heading=QUEUE_QUESTION,
        )
    lines = [f"## {QUEUE_QUESTION}", "", *_notes_markdown(outcome.notes)]
    if not outcome.items:
        return [*lines, _NOTHING_SENTENCE, ""]
    if not outcome.asking():
        lines += [QUIET_SENTENCE, ""]
    return [*lines, *(f"- {line}" for line in _line_items(outcome)), ""]


def _lines_html(outcome: QueueOutcome) -> str:
    """Render zone 1 as HTML: one line per item, or one sentence."""
    if not isinstance(outcome, ActionQueue):
        return _unavailable_html(
            outcome.reason,
            outcome.notes,
            heading=QUEUE_QUESTION,
        )
    parts = [f"<h2>{escape(QUEUE_QUESTION)}</h2>", *_notes_html(outcome.notes)]
    if not outcome.items:
        parts.append(f"<p>{escape(_NOTHING_SENTENCE)}</p>")
        return "\n".join(parts)
    if not outcome.asking():
        parts.append(f"<p>{escape(QUIET_SENTENCE)}</p>")
    rows = "\n".join(
        f"<li>{escape(line)}</li>" for line in _line_items(outcome)
    )
    parts.append(f"<ul>\n{rows}\n</ul>")
    return "\n".join(parts)


def queue_lines_markdown(outcome: QueueOutcome) -> list[str]:
    """Render the digest's first zone: the queue, one line per item (12b.2).

    The full card for each item is in the full report. Total, for the reason
    :func:`queue_markdown` is: a raise drawing a line is said in the zone, and
    never costs the digest.
    """
    try:
        return _lines_markdown(outcome)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _logger.exception("action queue: its lines in the digest FAILED")
        return _unavailable_markdown(
            type(exc).__name__,
            outcome.notes,
            heading=QUEUE_QUESTION,
        )


def queue_lines_html(outcome: QueueOutcome) -> str:
    """Render the digest's first zone as HTML; total, like the markdown."""
    try:
        return _lines_html(outcome)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _logger.exception("action queue: its lines in the digest FAILED")
        return _unavailable_html(
            type(exc).__name__,
            outcome.notes,
            heading=QUEUE_QUESTION,
        )


def on_breach_sentence(
    legs: int,
    *,
    more: bool = False,
    waits_on: str | None = None,
) -> str:
    """Say how many legs roll only on adding convexity, for every surface.

    *waits_on* names the reading and the decision it waits for
    (:func:`~deltadewa.analysis.queue_items.convexity_waits_on`, #592).
    """
    verb = plural_phrase(legs, "reads", "read")
    extra = " more" if more else ""
    word = say(RollAction.ON_BREACH)
    waiting = "" if waits_on is None else f" {waits_on}"
    return (
        f"{format_count(legs, 'leg')}{extra} {verb} {word}: "
        f"roll only if you add crash convexity.{waiting}"
    )
