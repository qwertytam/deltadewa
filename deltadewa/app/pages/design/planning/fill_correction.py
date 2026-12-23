"""The Book changes panel's "Correct a recorded trade" form (#487).

``trades``' review-then-confirm shape over ``app/correction_entry.py``. The
fields are built for the fill picked and start at what was recorded, which is
a stored fact and not a suggestion. Strike, expiry and quantity are offered
only while they can still be fixed, and the form says why when they cannot.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final

from dash import ALL, Input, Output, State, ctx, dcc, html

from deltadewa.app import correction_entry as ce
from deltadewa.app import trade_entry as te
from deltadewa.app.panel_guard import status_message as _status
from deltadewa.formatters.values import plural_phrase
from deltadewa.history_store import DECISIONS_FILENAME
from deltadewa.portfolio.history import CloseReason, FillKind

from ..book import BOOK_VERSION_STORE
from ..trades import TradeForm, Wiring, confirm_row, register_form

if TYPE_CHECKING:
    from dash.development.base_component import Component

    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.state import ProgramState

_logger = logging.getLogger(__name__)

_FIELD: Final = "correct-field"
_DATE: Final = "correct-date"
_PICK_ONE: Final = "Pick a recorded trade to correct."


def _unlisted(state: ProgramState) -> str:
    """Say which file stopped the recorded trades being listed (#595)."""
    try:
        history = state.history
        errors = () if history is None else history.inspect().errors
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception("Could not inspect the position history")
        errors = ()
    # Only the files a trade is listed from: a torn review stops nothing here.
    names = [name for name, _ in errors if name != DECISIONS_FILENAME]
    if not names:
        return "Could not list the recorded trades; see the server log."
    unreadable = " and ".join(dict.fromkeys(names))
    verb = plural_phrase(len(set(names)), "is", "are")
    return (
        f"Could not list the recorded trades: {unreadable} {verb} "
        "unreadable; see /health."
    )


def recorded_trades(
    state: ProgramState,
) -> tuple[list[dict[str, str]], Component | None]:
    """Return the dropdown's trades, or why there are none to show.

    An empty list means no trade is recorded. A list that could not be
    built comes with the reason (#595).
    """
    try:
        history = state.history
        options = [] if history is None else ce.fill_options(history.load())
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception("Could not list the recorded trades")
        return [], _status(_unlisted(state), error=True)
    return options, None


def _boxed(label: str, control: Component) -> Component:
    return html.Div([html.Label(label), control], className="editor-field")


def _number(name: str, label: str, value: float | None) -> Component:
    return _boxed(
        label,
        dcc.Input(
            id={"type": _FIELD, "name": name},
            type="number",
            value=value,
        ),
    )


def _dated(name: str, label: str, iso: str) -> Component:
    return _boxed(
        label,
        dcc.DatePickerSingle(id={"type": _DATE, "name": name}, date=iso),
    )


def correction_inputs(state: ProgramState, event_id: str | None) -> Component:
    """Build the fields for the fill picked, filled with what was recorded."""
    if not event_id:
        return html.P(_PICK_ONE, className="plain-language")
    try:
        form = ce.correction_form(state, event_id)
    except te.TradeEntryError as exc:
        return _status(str(exc), error=True)
    fill = form.fill
    fields: list[Component] = [
        _dated("date", "Trade date", fill.trade_date.isoformat()),
        _number(
            "price",
            "Settlement value per share"
            if fill.kind is FillKind.SETTLE
            else "Price per share",
            fill.price_per_share,
        ),
        _number("fees", "Fees (enter 0 if none)", fill.fees),
    ]
    if fill.kind is FillKind.CLOSE:
        fields.append(
            _boxed(
                "Reason",
                dcc.RadioItems(
                    id={"type": _FIELD, "name": "reason"},
                    options=[reason.value for reason in CloseReason],
                    value=fill.reason.value if fill.reason else None,
                ),
            ),
        )
    if form.contract_refusal is None:
        fields.extend(
            [
                _number("strike", "Strike", fill.terms.strike),
                _dated("expiry", "Expiry", fill.terms.expiry.isoformat()),
                _number("quantity", "Quantity (signed)", fill.quantity),
            ],
        )
    fields.append(
        _boxed(
            "Note (optional)",
            dcc.Input(
                id={"type": _FIELD, "name": "note"},
                type="text",
                value=fill.note or "",
            ),
        ),
    )
    if form.contract_refusal is not None and fill.kind is FillKind.OPEN:
        fields.append(
            html.P(
                "Strike, expiry and quantity cannot be corrected: "
                f"{form.contract_refusal}.",
                className="field-hint field-hint--wide",
            ),
        )
    return html.Fieldset(fields, className="editor-form")


def _fields() -> Component:
    return html.Div(
        [
            html.Fieldset(
                [
                    _boxed(
                        "Recorded trade",
                        dcc.Dropdown(
                            id="correct-fill",
                            options=[],
                            placeholder="Choose a recorded trade…",
                        ),
                    ),
                ],
                className="editor-form",
            ),
            html.Div(id="correct-list-status"),
            html.Div(
                html.P(_PICK_ONE, className="plain-language"),
                id="correct-inputs",
            ),
            html.Button(
                "Review correction",
                id="correct-review",
                className="btn btn-primary",
            ),
        ],
    )


def layout() -> html.Div:
    """Build the correction form, which holds no data until asked."""
    return html.Div(
        [
            html.H4("Correct a recorded trade", id="section-correct"),
            html.P(
                "Fix a mistyped price, fee, date or reason. The original "
                "stays in the history, shown as superseded. An opening "
                "trade's strike, expiry and quantity can be fixed only until "
                "the next weekly mark, and while the lot has no later "
                "trade. A lot removed with Remove cannot be "
                "turned into a close.",
                className="plain-language",
            ),
            html.Div(_fields(), id="correct-fields"),
            html.Div(id="correct-status"),
            confirm_row("correct", "correction"),
            dcc.Store(id="correct-pending", data=None),
        ],
        className="trade-form",
    )


def _raw(values: tuple[object, ...]) -> dict[str, Any]:
    """Gather the form's values by field name."""
    raw: dict[str, Any] = {"event_id": values[0]}
    for item in [*ctx.states_list[1], *ctx.states_list[2]]:
        raw[item["id"]["name"]] = item.get("value")
    return raw


def _form(app: ProgramDashApp) -> TradeForm:
    return TradeForm(
        prefix="correct",
        parse=lambda raw, today: ce.parse_correction(raw, today=today),
        review=lambda entry, _held, _today, _mark: ce.review_correction(
            entry,
            app.program_state,
        ),
        record=ce.record_correction,
    )


def register(app: ProgramDashApp) -> None:
    """Wire the correction form's callbacks."""
    named = {"type": _FIELD, "name": ALL}
    dated = {"type": _DATE, "name": ALL}
    register_form(
        app,
        _form(app),
        Wiring(
            states=[
                State("correct-fill", "value"),
                State(named, "value"),
                State(dated, "date"),
            ],
            read_raw=_raw,
            edit_inputs=[
                Input("correct-fill", "value"),
                Input(named, "value"),
                Input(dated, "date"),
            ],
            rebuild=_fields,
        ),
    )

    @app.callback(
        Output("correct-fill", "options"),
        Output("correct-fill", "value"),
        Output("correct-list-status", "children"),
        Input(BOOK_VERSION_STORE, "data"),
        State("correct-fill", "value"),
    )
    def _options(_version: int, value: str | None) -> tuple[Any, ...]:
        options, why = recorded_trades(app.program_state)
        kept = value if any(o["value"] == value for o in options) else None
        return options, kept, why

    @app.callback(
        Output("correct-inputs", "children"),
        Input("correct-fill", "value"),
        prevent_initial_call=True,
    )
    def _inputs(event_id: str | None) -> Component:
        try:
            return correction_inputs(app.program_state, event_id)
        except Exception:  # pylint: disable=broad-exception-caught
            _logger.exception("Could not build the correction fields")
            return _status(
                "Something went wrong — see the server log.", error=True
            )
