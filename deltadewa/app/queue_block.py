"""The action queue block both pages show (9c.4, B1).

``/monitor`` and ``/design`` open with the same block: one line answering
whether anything needs doing, then each item the queue holds, Do this
first. It is not a panel: it has no table-of-contents
entry and no zone, so neither page gains a panel for it.

The queue itself is :func:`~deltadewa.reporting.queue_inputs.assemble_queue`'s,
the function the digest calls too. This module only draws it. A queue that
could not be built is drawn as a named error, so a page is never blank and
never reads as quiet because the queue failed.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import TYPE_CHECKING, Any, Final

from dash import html

from deltadewa.analysis.convexity_band import NOT_MEASURED
from deltadewa.analysis.market_environment import assess_market_environment
from deltadewa.analysis.priced_book import lots_not_priced
from deltadewa.analysis.queue_items import (
    ActionQueue,
    ItemSource,
    Level,
    convexity_waits_on,
)
from deltadewa.analysis.sentences import Context, sentence
from deltadewa.analysis.vocabulary import PARTLY_UNMEASURED
from deltadewa.app.legend import legend_block
from deltadewa.app.panel_guard import NoticeKind, panel_notice, safe_render
from deltadewa.app.section_nav import SectionSpec
from deltadewa.clock import program_now, program_trading_date
from deltadewa.formatters.values import format_date
from deltadewa.reporting.page_readings import PageReadings
from deltadewa.reporting.queue_inputs import assemble_queue
from deltadewa.reporting.queue_render import (
    CHOICES_HEADING,
    QUIET_HEADING,
    READING_COLUMNS,
    item_facts,
    link_label,
    on_breach_sentence,
    quiet_line,
    reading_cells,
)
from deltadewa.reporting.weekly_snapshot import read_snapshot_history

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from dash.development.base_component import Component

    from deltadewa.analysis.market_environment import MarketEnvironment
    from deltadewa.analysis.queue_items import ActionItem, QueueOutcome
    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.ips_config import IpsConfig

__all__ = [
    "QUEUE_ANCHOR_ID",
    "QUEUE_BODY_ID",
    "QUEUE_SECTION",
    "accepted_marks",
    "build_queue",
    "page_readings",
    "queue_block",
    "queue_body",
    "queue_pointer",
    "roll_answer",
]

_logger = logging.getLogger(__name__)

#: The block's anchor, on both pages.
QUEUE_ANCHOR_ID: Final = "action-queue"
#: The queue's entry in each page's "Jump to" list.
QUEUE_SECTION: Final = SectionSpec(
    anchor_id=QUEUE_ANCHOR_ID,
    title="Action queue",
)
#: What a callback redraws inside it.
QUEUE_BODY_ID: Final = "action-queue-body"

_ASKING: Final = (Level.DO, Level.LOOK)
_DESIGN_PATH: Final = "/design"

_UNAVAILABLE: Final = (
    "The action queue could not be built ({reason}), so this page cannot "
    "tell you whether anything needs doing."
)
_UNAVAILABLE_DETAIL: Final = (
    "Read each panel below, and the server log for the cause."
)


def page_readings(
    app: ProgramDashApp,
    ips_config: IpsConfig,
    *,
    market_env: Callable[[], MarketEnvironment] | None = None,
) -> PageReadings:
    """Return a load's readings: read nothing yet, each part once when asked.

    Args:
        app: The running app: the shared state and the market-data provider.
        ips_config: The program's policy.
        market_env: The page's own market-environment assessment, when it
            has one to share; else one is made.

    Returns:
        The memo a surface hands to its queue, its cards and its panels.

    """
    timezone = ips_config.program.timezone
    return PageReadings(
        app.program_state,
        ips_config,
        market_env=(
            market_env
            if market_env is not None
            else lambda: assess_market_environment(
                app.market_data,
                ips_config.market_environment,
            )
        ),
        as_of=program_trading_date(timezone).date(),
        now=program_now(timezone),
    )


def build_queue(
    app: ProgramDashApp,
    ips_config: IpsConfig,
    *,
    readings: PageReadings | None = None,
    market_env: Callable[[], MarketEnvironment] | None = None,
) -> QueueOutcome:
    """Build the queue for the page's book, the way the digest does.

    Args:
        app: The running app: the shared state and the market-data provider.
        ips_config: The program's policy.
        readings: The page's own readings, when it holds them (``/monitor``
            does, so its cards and its queue read one assessment). A
            callback that has none makes its own, over *market_env*.
        market_env: The market-environment assessment to share when making
            them; else one is made.

    Returns:
        The queue, or why there is none.

    """
    snapshots = read_snapshot_history(
        app.program_state.state_path.parent,
        before=date.max,
    )
    return assemble_queue(
        (
            readings
            if readings is not None
            else page_readings(app, ips_config, market_env=market_env)
        ),
        history=snapshots.snapshots,
        skipped_snapshots=snapshots.skipped,
    )


def accepted_marks(
    queue: Callable[[], QueueOutcome],
) -> Mapping[str, date]:
    """Return the accepted breaches for a panel that marks them. Never raises.

    The compliance strip says "accepted" beside a FAIL; a queue that cannot
    be built must cost it that note only, never the strip.
    """
    try:
        return queue().accepted_on()
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception("reading the accepted breaches FAILED")
        return {}


def _data_key(item: ActionItem) -> dict[str, Any]:
    """Return the attribute naming an item's key in the page, for a test.

    The key is what the three surfaces are compared by: it is in the markup
    so that the rendered page, not a second reading of the queue, is what is
    checked.
    """
    return {"data-key": item.key}


def _readings_table(item: ActionItem) -> Component:
    """Draw each breached reading beside the policy it breaks."""
    return html.Table(
        [
            html.Thead(html.Tr([html.Th(c) for c in READING_COLUMNS])),
            html.Tbody(
                [
                    html.Tr([html.Td(cell) for cell in cells])
                    for cells in reading_cells(item)
                ],
            ),
        ],
        className="queue-readings",
    )


def _choices(item: ActionItem) -> list[Component]:
    """Draw what a decision offers, each with what it costs."""
    if not item.choices:
        return []
    return [
        html.P(CHOICES_HEADING, className="queue-item__choices-head"),
        html.Ol(
            [
                html.Li([html.Strong(f"{choice.label}. "), choice.detail])
                for choice in item.choices
            ],
            className="queue-item__choices",
        ),
    ]


#: The most words a line gives an item's subject; the card has the rest.
_SUBJECT_WORDS: Final = 12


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


def _line(item: ActionItem) -> tuple[str, str, bool]:
    """Say an item in one line, and name its link: ``(line, link, cut)``.

    ``<LEVEL> \u00b7 <subject> \u00b7 <when> \u00b7 <link>``: the level's
    word, the subject (at most twelve words), the day or "now", and where
    it goes.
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


def _item(item: ActionItem, stale_mark: str | None) -> Component:
    """Draw one item as a line, with the whole card under it.

    The line is what a reader scans; under it, closed, is everything the
    item said before: why, the readings table, the facts, the choices and
    what happens if nothing is chosen. A subject cut for the line is said
    whole on the card, and only then.
    """
    facts = item_facts(item, stale_mark)
    line, link, cut = _line(item)
    return html.Li(
        html.Details(
            [
                html.Summary(
                    [
                        line.removesuffix(link),
                        html.A(
                            link,
                            href=f"{_DESIGN_PATH}#{item.where}",
                            className="queue-item__link",
                        ),
                    ],
                    className="queue-item__line",
                ),
                *([html.Strong(item.what)] if cut else []),
                *([html.P(item.why)] if item.why else []),
                *([_readings_table(item)] if item.readings else []),
                *(
                    [html.Ul([html.Li(fact) for fact in facts])]
                    if facts
                    else []
                ),
                *_choices(item),
                *([html.P(item.default)] if item.default else []),
            ],
        ),
        className=f"queue-item queue-item--{item.level.name.lower()}",
        **_data_key(item),
    )


def _note(note: str) -> Component:
    """Draw what is said beside the queue (a snapshot that was unreadable)."""
    return html.P(f"⚠ {note}", className="queue-note")


def render_queue(outcome: QueueOutcome) -> Component:
    """Draw a queue, or the named line saying there is none."""
    if not isinstance(outcome, ActionQueue):
        return panel_notice(
            _UNAVAILABLE.format(reason=outcome.reason),
            kind=NoticeKind.ERROR,
            detail=_UNAVAILABLE_DETAIL,
            body=[_note(note) for note in outcome.notes],
        )
    mark = outcome.stale_mark
    groups: list[Component] = [_note(note) for note in outcome.notes]
    for level in _ASKING:
        items = outcome.top(level)
        if items:
            groups.append(
                html.Div(
                    [
                        html.H3(level.value),
                        html.Ul([_item(item, mark) for item in items]),
                    ],
                    className=f"queue-group queue-group--{level.name.lower()}",
                ),
            )
    quiet = outcome.quiet()
    if quiet:
        groups.append(
            html.Div(
                [
                    html.H3(QUIET_HEADING),
                    html.Ul(
                        [
                            html.Li(
                                quiet_line(item, mark),
                                **_data_key(item),
                            )
                            for item in quiet
                        ],
                    ),
                ],
                className="queue-group queue-group--nothing",
            ),
        )
    return html.Div(
        [html.P(outcome.summary(), className="queue-headline"), *groups],
    )


def roll_answer(
    outcome: QueueOutcome,
    *,
    unpriced_lots: int,
    on_breach_legs: int = 0,
    unchecked: str | None = None,
) -> str:
    """Answer "do any legs need rolling?" from the queue's own roll items.

    Read off the queue, not off the roll records, so a panel's first line
    cannot disagree with the one place that says "do this".

    Args:
        outcome: The queue, or why there is none.
        unpriced_lots: Held lots with no roll action. With any, the answer
            is never "no".
        on_breach_legs: Legs reading ROLL IF ADDING. They are not roll
            items, and with any the answer is not a bare "no" either.
        unchecked: A trigger that could not be read and why
            (:func:`~deltadewa.analysis.roll_status.convexity_unchecked`).
            With one, the answer is never "no".

    Returns:
        The answer.

    """
    if not isinstance(outcome, ActionQueue):
        return "Could not be read: the action queue could not be built."
    rolls = [
        item
        for item in outcome.items
        if item.source in {ItemSource.ROLL, ItemSource.EXPIRY}
    ]
    if not rolls:
        if on_breach_legs:
            unchecked = (
                f" {lots_not_priced(unpriced_lots)}: not checked."
                if unpriced_lots
                else ""
            )
            waiting = on_breach_sentence(
                on_breach_legs,
                waits_on=convexity_waits_on(outcome),
            )
            return f"Not on their own triggers. {waiting}{unchecked}"
        if unpriced_lots:
            why = lots_not_priced(unpriced_lots)
            return f"{NOT_MEASURED.capitalize()}: {why}."
        if unchecked:
            return f"{NOT_MEASURED.capitalize()}: {unchecked}."
        return "No."
    first = rolls[0]
    by = "" if first.by is None else f", by {format_date(first.by)}"
    more = f" (+{len(rolls) - 1} more above)" if len(rolls) > 1 else ""
    # A dated roll is a yes with its date (B4); a deferral or a check with
    # no date is not yet.
    asked = first.level is Level.DO or first.by is not None
    lead = "Yes" if asked else "Not yet, but watch"
    unread = (
        f" {lots_not_priced(unpriced_lots)}: not checked."
        if unpriced_lots
        else ""
    )
    if unchecked:
        unread = f" {PARTLY_UNMEASURED.capitalize()}: {unchecked}."
    acting = (
        " "
        + on_breach_sentence(
            on_breach_legs,
            more=True,
            waits_on=convexity_waits_on(outcome),
        )
        if on_breach_legs
        else ""
    )
    return f"{lead}: {first.what}{by}{more}.{acting}{unread}"


def _pointer_key(key: str) -> dict[str, Any]:
    """Name the item a pointer points at, apart from the item's own key."""
    return {"data-queue-key": key}


def queue_pointer(
    outcome: QueueOutcome,
    keys: Sequence[str],
) -> Component | str:
    """Point from a table row to the queue items that act on its reading.

    A table says a reading and its band; only the queue says how urgent
    anything is (#583). So the cell is that item's level and title, linking to
    the queue above, or says that nothing is queued.
    """
    if not isinstance(outcome, ActionQueue):
        return "The action queue could not be built."
    found = [item for item in outcome.items if item.key in keys]
    if not found:
        return "Not queued."
    return html.Div(
        [
            html.A(
                f"{item.level.value}: {item.what}",
                href=f"#{QUEUE_ANCHOR_ID}",
                className="queue-pointer",
                **_pointer_key(item.key),
            )
            for item in found
        ],
    )


def queue_body(
    app: ProgramDashApp,
    ips_config: IpsConfig,
    *,
    outcome: Callable[[], QueueOutcome] | None = None,
    market_env: Callable[[], MarketEnvironment] | None = None,
) -> Component:
    """Return what the block shows, degrading to a named error.

    Both the building and the drawing are inside one guard
    (:func:`~deltadewa.app.panel_guard.safe_render`), so nothing in the
    queue can take the page down: the rest of the page renders, and this
    says what went wrong. It is also what ``/design`` redraws after an edit,
    so the queue does not go on saying "settle this lot" once it is settled.
    """

    def _build() -> Component:
        return render_queue(
            outcome()
            if outcome is not None
            else build_queue(app, ips_config, market_env=market_env),
        )

    return safe_render(_build)


def queue_block(
    app: ProgramDashApp,
    ips_config: IpsConfig,
    *,
    outcome: Callable[[], QueueOutcome] | None = None,
    market_env: Callable[[], MarketEnvironment] | None = None,
) -> Component:
    """Return the block a page opens with, and the legend under it.

    The heading and anchor sit outside the guard, as every /monitor panel's
    do: a block built inside it loses its whole markup on a degrade, and the
    reader is left with a notice under no heading.

    The legend is a sibling of the block, not part of it: it is the key to
    the three levels, and inside the block its "Nothing needs you" would
    read as the answer, even under a queue that could not be built.
    """
    block = html.Div(
        [
            html.H2("Does anything need doing?"),
            html.Div(
                queue_body(
                    app,
                    ips_config,
                    outcome=outcome,
                    market_env=market_env,
                ),
                id=QUEUE_BODY_ID,
            ),
        ],
        id=QUEUE_ANCHOR_ID,
        className="action-queue",
    )
    return html.Div([block, legend_block()], className="queue-area")
