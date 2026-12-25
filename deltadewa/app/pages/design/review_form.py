"""The Quarterly review on `/design`: one form, one confirm (9c.6, B7).

A disclosure directly under the action queue, which the review item and every
decision-needed item link to. It is not a panel: it has no table-of-contents
entry and no zone. The logic is :mod:`deltadewa.app.review_entry`; this
module draws it and wires review, then confirm.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final

from dash import ALL, Input, Output, State, dcc, html, no_update

from deltadewa.analysis.queue_items import Where
from deltadewa.analysis.vocabulary import say
from deltadewa.app.panel_guard import safe_render
from deltadewa.app.queue_block import build_queue
from deltadewa.app.review_entry import (
    KEEP,
    LATER,
    ReviewEntryError,
    build_review_view,
    clearing_line,
    parse_review,
)
from deltadewa.app.section_nav import SectionSpec
from deltadewa.clock import program_trading_date
from deltadewa.formatters.values import format_date
from deltadewa.portfolio.decisions import BreachChoice

from .book import BOOK_VERSION_STORE, _guarded_mutation

if TYPE_CHECKING:
    from collections.abc import Callable

    from dash.development.base_component import Component

    from deltadewa.analysis.queue_items import QueueOutcome
    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.app.review_entry import BreachRow, ReviewView
    from deltadewa.ips_config import IpsConfig

__all__ = ["SECTION", "layout", "register"]

_logger = logging.getLogger(__name__)

#: The form's entry in the page's "Jump to" list.
SECTION: Final = SectionSpec(anchor_id=Where.REVIEW, title="Quarterly review")

_SUMMARY: Final = "review-summary"
_BODY: Final = "review-body"
_DIVIDEND: Final = "review-dividend"
_REVIEW_BUTTON: Final = "review-check"
_TEXT: Final = "review-text"
_CONFIRM_ROW: Final = "review-confirm-row"
_CONFIRM_BUTTON: Final = "review-confirm"
_CANCEL_BUTTON: Final = "review-cancel"
_STATUS: Final = "review-status"
_PENDING: Final = "review-pending"
_RELOAD: Final = "review-reload"
# Pattern-matched ids: one per override and per breach.
_OVERRIDE: Final = "review-override"
_CHOICE: Final = "review-choice"
_REASON: Final = "review-reason"
_REVISIT: Final = "review-revisit"
_ACT_BY: Final = "review-act-by"

_PAGE_PATH: Final = "/design"
_YIELD_SOURCE: Final = (
    "Check it against the S&P 500 dividend yield S&P Dow Jones Indices "
    "publishes (spglobal.com/spdji, the S&P 500 index page and its "
    "factsheet) before confirming."
)
_UNREADABLE: Final = "The review could not be drawn ({reason})."
_CHOICE_HELP: Final = (
    "Keep renews the decision already recorded, for another review period. "
    "Leave it, not renewed, records nothing: the held decision keeps its "
    "place until its date, then it lapses. Decide later records nothing: "
    "the breach stays open and is asked again. Revisit if is the condition, "
    "in your words, under which you would look at it again."
)


def _field(label: str, control: Component) -> html.Div:
    return html.Div([html.Label(label), control], className="editor-field")


def _override_part(view: ReviewView) -> list[Component]:
    if not view.overrides:
        return [html.P("None active.", className="plain-language")]
    return [
        html.Div(
            [
                html.P(override.sentence, className="plain-language"),
                dcc.RadioItems(
                    id={"type": _OVERRIDE, "key": override.key},
                    options=[
                        {"label": "Keep it", "value": KEEP},
                        {"label": "Clear it", "value": "clear"},
                    ],
                    inline=True,
                ),
            ],
        )
        for override in view.overrides
    ]


def _choices(breach: BreachRow) -> list[dict[str, str]]:
    held = breach.held
    kept = (
        []
        if held is None
        else [{"label": f"Keep '{say(held.choice)}'", "value": KEEP}]
    )
    return [
        *kept,
        *(
            {"label": say(choice), "value": choice.value}
            for choice in BreachChoice
        ),
        {
            "label": (
                "Decide later" if held is None else "Leave it, not renewed"
            ),
            "value": LATER,
        },
    ]


def _breach(breach: BreachRow) -> html.Div:
    """Draw one breach: its figure, the choice, and what a choice needs."""
    held = breach.held
    metric = breach.metric
    before = (
        breach.lapsed
        if held is None
        else (
            f"Decided {format_date(held.decided_at)}: "
            f"'{say(held.choice)}'. {breach.holds_until}"
        )
    )
    decided = (
        [] if before is None else [html.P(before, className="plain-language")]
    )
    return html.Div(
        [
            html.H5(f"{metric}: {breach.reading}"),
            *decided,
            dcc.RadioItems(
                id={"type": _CHOICE, "metric": metric},
                options=_choices(breach),
                value=None if held is None else KEEP,
                inline=True,
            ),
            html.Div(
                [
                    _field(
                        "Reason",
                        dcc.Input(
                            id={"type": _REASON, "metric": metric},
                            type="text",
                            value="" if held is None else held.reason,
                        ),
                    ),
                    _field(
                        "Revisit if",
                        dcc.Input(
                            id={"type": _REVISIT, "metric": metric},
                            type="text",
                            value="" if held is None else held.revisit_if,
                        ),
                    ),
                    _field(
                        "Act by (YYYY-MM-DD, for Act only; at the next "
                        "roll, the next roll's date, shown above)",
                        dcc.Input(
                            id={"type": _ACT_BY, "metric": metric},
                            type="text",
                            value=(
                                ""
                                if held is None or held.act_by is None
                                else held.act_by.isoformat()
                            ),
                        ),
                    ),
                ],
                className="editor-row",
            ),
        ],
        className="review-breach",
    )


def _next_roll_help(view: ReviewView) -> list[Component]:
    """Say which roll "at the next roll" means, or that none is scheduled."""
    if not view.next_roll:
        return [
            html.P(
                "No roll is scheduled: where a choice is 'at the next roll', "
                "give your own act-by date.",
                className="plain-language",
            ),
        ]
    return [
        html.P(
            f"The next roll{view.next_roll}. Where a choice is 'at the next "
            "roll', "
            + (
                "that roll is now: give an act-by date from today."
                if view.next_roll_due_now
                else "act by that date."
            ),
            className="plain-language",
        ),
    ]


def _form(view: ReviewView) -> html.Div:
    breaches: list[Component] = (
        [_breach(b) for b in view.breaches]
        if view.breaches
        else [
            html.P(
                "No breach is asking for a decision or following one. That is "
                "not the same as none: the Compliance panel lists every "
                "breach.",
                className="plain-language",
            ),
        ]
    )
    return html.Div(
        [
            html.H4("1. Dividend yield"),
            html.P(
                f"{view.dividend_words} {_YIELD_SOURCE}",
                className="plain-language",
            ),
            _field(
                "Yield (%)",
                dcc.Input(
                    id=_DIVIDEND,
                    type="text",
                    value=view.dividend_pct,
                ),
            ),
            html.H4("2. Active overrides"),
            *_override_part(view),
            html.H4("3. Breaches"),
            *(_next_roll_help(view) if view.breaches else []),
            *(
                [html.P(_CHOICE_HELP, className="plain-language")]
                if view.breaches
                else []
            ),
            *breaches,
            html.P(
                "Review shows what will be recorded. Only Confirm review "
                "writes it.",
                className="plain-language",
            ),
            html.Button("Review", id=_REVIEW_BUTTON, n_clicks=0),
        ],
    )


def _view(app: ProgramDashApp, queue: QueueOutcome) -> ReviewView:
    return build_review_view(app.program_state.record, queue)


def _contents(
    app: ProgramDashApp,
    queue: Callable[[], QueueOutcome],
) -> tuple[str, Component]:
    """Return the disclosure's title and form, degrading to a named line."""
    if app.program_state.history is None:
        return SECTION.title, html.P(
            "This program keeps no history, so a review cannot be recorded.",
            className="plain-language",
        )
    try:
        view = _view(app, queue())
        return view.title, _form(view)
    except Exception as exc:  # pylint: disable=broad-exception-caught  # contained: said in place of the form
        _logger.exception("drawing the quarterly review FAILED")
        reason = (
            str(exc)
            if isinstance(exc, ReviewEntryError)
            else (type(exc).__name__)
        )
        return SECTION.title, html.P(
            _UNREADABLE.format(reason=reason),
            className="env-verdict env-verdict--warn",
        )


def layout(
    *,
    app: ProgramDashApp,
    queue: Callable[[], QueueOutcome],
) -> html.Details:
    """Build the disclosure. It starts closed; a queue link opens it."""
    title, form = _contents(app, queue)
    return html.Details(
        [
            html.Summary(title, id=_SUMMARY),
            safe_render(lambda: html.Div(form, id=_BODY)),
            html.Div(id=_TEXT),
            html.Div(
                [
                    html.Button(
                        "Confirm review",
                        id=_CONFIRM_BUTTON,
                        n_clicks=0,
                    ),
                    html.Button("Cancel", id=_CANCEL_BUTTON, n_clicks=0),
                ],
                id=_CONFIRM_ROW,
                hidden=True,
            ),
            html.Div(id=_STATUS),
            dcc.Store(id=_PENDING, data=None),
            dcc.Location(id=_RELOAD, refresh=True),
        ],
        id=Where.REVIEW,
        className="review-form",
    )


def _said(message: str, *, error: bool) -> html.P:
    return html.P(
        message,
        className=(
            "env-verdict env-verdict--warn" if error else "plain-language"
        ),
    )


def _raw(
    dividend: str | None,
    overrides: tuple[list[Any], list[dict[str, str]]],
    breaches: list[tuple[list[Any], list[dict[str, str]]]],
) -> dict[str, Any]:
    """Gather the pattern-matched values into what the parser reads."""
    values, ids = overrides
    raw: dict[str, Any] = {
        "dividend": dividend,
        "overrides": {
            i["key"]: value for i, value in zip(ids, values, strict=True)
        },
        "breaches": {},
    }
    for field, (field_values, field_ids) in zip(
        ("choice", "reason", "revisit", "act_by"),
        breaches,
        strict=True,
    ):
        for i, value in zip(field_ids, field_values, strict=True):
            raw["breaches"].setdefault(i["metric"], {})[field] = value
    return raw


def _parse(
    app: ProgramDashApp,
    ips_config: IpsConfig,
    raw: dict[str, Any],
) -> tuple[Any, tuple[str, ...]]:
    state = app.program_state
    return parse_review(
        raw,
        _view(app, build_queue(app, ips_config)),
        current_yield=state.record.dividend_yield.value,
        today=program_trading_date(ips_config.program.timezone).date(),
    )


def register(app: ProgramDashApp, *, ips_config: IpsConfig) -> None:
    """Wire the review's redraw, review, confirm and cancel."""

    @app.callback(
        Output(_SUMMARY, "children"),
        Output(_BODY, "children"),
        Input(BOOK_VERSION_STORE, "data"),
        prevent_initial_call=True,
    )
    def _redraw(_version: int) -> tuple[str, Component]:
        # A trade, an override or the review itself changes what there is to
        # confirm.
        return _contents(app, lambda: build_queue(app, ips_config))

    @app.callback(
        Output(_PENDING, "data"),
        Output(_CONFIRM_ROW, "hidden"),
        Output(_TEXT, "children"),
        Output(_STATUS, "children"),
        Input(_REVIEW_BUTTON, "n_clicks"),
        State(_DIVIDEND, "value"),
        State({"type": _OVERRIDE, "key": ALL}, "value"),
        State({"type": _OVERRIDE, "key": ALL}, "id"),
        State({"type": _CHOICE, "metric": ALL}, "value"),
        State({"type": _CHOICE, "metric": ALL}, "id"),
        State({"type": _REASON, "metric": ALL}, "value"),
        State({"type": _REASON, "metric": ALL}, "id"),
        State({"type": _REVISIT, "metric": ALL}, "value"),
        State({"type": _REVISIT, "metric": ALL}, "id"),
        State({"type": _ACT_BY, "metric": ALL}, "value"),
        State({"type": _ACT_BY, "metric": ALL}, "id"),
        prevent_initial_call=True,
    )
    def _review(  # pylint: disable=too-many-arguments  # Dash passes one per State
        n_clicks: int | None,
        dividend: str | None,
        override_values: list[Any],
        override_ids: list[dict[str, str]],
        choice_values: list[Any],
        choice_ids: list[dict[str, str]],
        reason_values: list[Any],
        reason_ids: list[dict[str, str]],
        revisit_values: list[Any],
        revisit_ids: list[dict[str, str]],
        act_values: list[Any],
        act_ids: list[dict[str, str]],
    ) -> tuple[Any, ...]:
        if not n_clicks:
            return no_update, no_update, no_update, no_update
        raw = _raw(
            dividend,
            (override_values, override_ids),
            [
                (choice_values, choice_ids),
                (reason_values, reason_ids),
                (revisit_values, revisit_ids),
                (act_values, act_ids),
            ],
        )
        said: list[str] = []

        def _check() -> None:
            submission, lines = _parse(app, ips_config, raw)
            said.extend(lines)
            if submission.clear_overrides and app.program_state.priced:
                state = app.program_state
                said.append(
                    clearing_line(
                        state.portfolio,
                        state.priced_after_review(submission),
                        ips_config,
                    ),
                )

        error = _guarded_mutation(_check)
        if error is not None:
            return None, True, [], _said(error, error=True)
        review = html.Div(
            [
                html.P("Confirming will record:"),
                html.Ul([html.Li(line) for line in said]),
            ],
        )
        return raw, False, review, []

    @app.callback(
        Output(BOOK_VERSION_STORE, "data", allow_duplicate=True),
        Output(_STATUS, "children", allow_duplicate=True),
        Output(_PENDING, "data", allow_duplicate=True),
        Output(_CONFIRM_ROW, "hidden", allow_duplicate=True),
        Output(_TEXT, "children", allow_duplicate=True),
        Output(_RELOAD, "href"),
        Input(_CONFIRM_BUTTON, "n_clicks"),
        State(_PENDING, "data"),
        State(BOOK_VERSION_STORE, "data"),
        prevent_initial_call=True,
    )
    def _confirm(
        n_clicks: int | None,
        pending: dict[str, Any] | None,
        version: int,
    ) -> tuple[Any, ...]:
        if not n_clicks or not pending:
            return (no_update,) * 6
        state = app.program_state
        was_priced = state.priced

        cleared: list[str] = []

        def _record() -> None:
            submission, _lines = _parse(app, ips_config, pending)
            state.record_review(submission, confirm=True)
            cleared.extend(sorted(submission.clear_overrides))

        error = _guarded_mutation(_record)
        if error is not None:
            return (
                no_update,
                _said(error, error=True),
                *(no_update,) * 4,
            )
        done = _said(
            " ".join(
                [
                    "Review recorded.",
                    *(
                        "Override cleared: the book is priced on the feed "
                        "again."
                        if state.priced
                        else "Override cleared: the feed cannot price the "
                        "book, so it is unpriced."
                        for _ in cleared
                    ),
                ],
            ),
            error=False,
        )
        if state.priced != was_priced:
            return no_update, done, None, True, [], _PAGE_PATH
        return version + 1, done, None, True, [], no_update

    @app.callback(
        Output(_PENDING, "data", allow_duplicate=True),
        Output(_CONFIRM_ROW, "hidden", allow_duplicate=True),
        Output(_TEXT, "children", allow_duplicate=True),
        Input(_CANCEL_BUTTON, "n_clicks"),
        prevent_initial_call=True,
    )
    def _cancel(n_clicks: int | None) -> tuple[Any, ...]:
        if not n_clicks:
            return no_update, no_update, no_update
        return None, True, []
