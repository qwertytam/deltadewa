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
from typing import TYPE_CHECKING

from deltadewa.analysis.queue_items import ActionQueue, Level
from deltadewa.analysis.runs import describe_weeks

if TYPE_CHECKING:
    from collections.abc import Sequence

    from deltadewa.analysis.queue_items import ActionItem, QueueOutcome

__all__ = [
    "QUIET_HEADING",
    "QUIET_SENTENCE",
    "item_facts",
    "queue_html",
    "queue_markdown",
    "quiet_line",
]

_logger = logging.getLogger(__name__)

#: The levels that ask something, in the order they are listed.
_ASKING = (Level.DO, Level.LOOK)

_NOTHING_SENTENCE = (
    "Nothing needs you: every IPS band the program checks is met, and nothing "
    "else is due."
)
#: Over the quiet lines, and in place of the sentence above when the only
#: items are quiet ones: a breach is then standing, so "every band is met"
#: would be untrue.
QUIET_HEADING = "Accepted: nothing to do before the review"
QUIET_SENTENCE = (
    "Nothing needs you. What you have accepted is listed below; each is still "
    "outside policy."
)
_UNAVAILABLE_SENTENCE = (
    "The action queue could not be built ({reason}), so this report cannot "
    "tell you whether anything needs doing. Check /monitor and the server log."
)


def item_facts(item: ActionItem, stale_mark: str | None) -> list[str]:
    """Return an item's supporting facts, one short sentence each.

    The reason, the date it is due by, how long it has stood, what doing it
    looks like, and, when it rests on old prices, the mark saying so. The
    same facts, in the same order, on every surface.
    """
    facts = [item.why]
    if item.by is not None:
        facts.append(f"Due by {item.by.isoformat()}.")
    if item.weeks is not None and item.since is not None:
        facts.append(
            f"Standing since {item.since.isoformat()} "
            f"({describe_weeks(item.weeks, item.unrecorded_weeks)}).",
        )
    elif item.since is not None:
        facts.append(f"Since {item.since.isoformat()}.")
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


def _unavailable_markdown(reason: str, notes: Sequence[str] = ()) -> list[str]:
    """Say the queue could not be built: static text, which cannot raise."""
    return [
        "## The action queue",
        "",
        "> ⚠ " + _UNAVAILABLE_SENTENCE.format(reason=reason),
        "",
        *_notes_markdown(notes),
    ]


def _unavailable_html(reason: str, notes: Sequence[str] = ()) -> str:
    """Say the queue could not be built, as HTML: static, cannot raise."""
    sentence = _UNAVAILABLE_SENTENCE.format(reason=reason)
    return "\n".join(
        [
            (
                '<h2>The action queue</h2>\n<div class="caveat">&#9888;&#160;'
                f"<strong>{escape(sentence)}</strong></div>"
            ),
            *_notes_html(notes),
        ],
    )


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
            lines += [f"  - {fact}" for fact in item_facts(item, mark)]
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
        rows = []
        for item in items:
            facts = "".join(
                f"<li>{escape(fact)}</li>" for fact in item_facts(item, mark)
            )
            rows.append(
                f"<li><strong>{escape(item.what)}</strong><ul>{facts}</ul></li>",
            )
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
