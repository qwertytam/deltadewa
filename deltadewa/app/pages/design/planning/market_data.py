"""PLANNING zone: the Market data panel (A4).

It replaces the Pricing inputs, Pricing input provenance and Liquidity check
panels with one: what the book is priced on, lot by lot, and where every
number came from (:mod:`deltadewa.app.market_data`).

It is also where you take control of a number:

- the **dividend yield**, the one typed input: confirm it still holds, or
  change it;
- the **emergency override**, closed by default: pin your own spot or one
  option's IV above the feed when the feed's number is wrong, or clear one.

Every change is review then confirm: the review says what confirming will do
and warns when your number is far from the feed's; nothing is written until
you confirm. ``/monitor`` shows the same view without the controls.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final

from dash import Input, Output, State, ctx, dcc, html, no_update

from deltadewa.analysis.market_environment import assess_market_environment
from deltadewa.analysis.pricing_resolution import newer_cached_session
from deltadewa.analysis.provenance import build_provenance_ledger
from deltadewa.app import input_overrides as io
from deltadewa.app.chrome import newer_close_notice
from deltadewa.app.market_data import build_market_data, lot_name
from deltadewa.app.panel_guard import safe_render as _safe_render
from deltadewa.app.panel_guard import status_message as _status
from deltadewa.app.section_nav import SectionSpec
from deltadewa.clock import program_now, program_trading_date

from ..book import BOOK_VERSION_STORE, MUTATION_STATUS, _guarded_mutation

if TYPE_CHECKING:
    from dash.development.base_component import Component

    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.ips_config import IpsConfig
    from deltadewa.state import ProgramState

_logger = logging.getLogger(__name__)

#: #357: this panel's TOC entry and heading id, from one source.
SECTION: Final[SectionSpec] = SectionSpec(
    anchor_id="section-market-data",
    title="Market data",
)

#: The override disclosure's summary: it is an emergency tool (decided).
OVERRIDE_SUMMARY: Final = (
    "Emergency override: use only when the feed's number is wrong"
)

_PANEL_ID = "plan-market-data-panel"
_TARGET = "market-data-target"
_ACTION = "market-data-action"
_VALUE = "market-data-value"
_REVIEW_BUTTON = "market-data-review"
_DIVIDEND_VALUE = "market-data-dividend-value"
_DIVIDEND_REVIEW = "market-data-dividend-review"
_DIVIDEND_CONFIRM = "market-data-dividend-confirm"
_REVIEW_TEXT = "market-data-review-text"
_CONFIRM_ROW = "market-data-confirm-row"
_CONFIRM_BUTTON = "market-data-apply"
_CANCEL_BUTTON = "market-data-cancel"
_PENDING = "market-data-pending"
_RELOAD = "market-data-reload"
_PAGE_PATH: Final = "/design"

_UNEXPECTED = "Something went wrong — see the server log."
#: The page's layout differs between a priced and an unpriced book, so a
#: change that moves between them is only shown by a reload.
_NOW_UNPRICED: Final = " The book is no longer priced: reloading the page."
_NOW_PRICED: Final = " The book is priced now: reloading the page."


def _view(app: ProgramDashApp, ips_config: IpsConfig) -> Component:
    state = app.program_state
    environment = assess_market_environment(
        app.market_data,
        ips_config.market_environment,
    )
    now = program_now(ips_config.program.timezone)
    ledger = build_provenance_ledger(
        environment,
        state.record,
        ips_config.review,
        resolution=state.resolution,
        as_of=program_trading_date(ips_config.program.timezone).date(),
        now=now,
    )
    view = build_market_data(
        state.record,
        state.resolution,
        ledger,
        ips_config,
        now=now,
    )
    newer = newer_cached_session(app.market_data, ips_config, state.resolution)
    if newer is None:
        return view
    return html.Div(
        [
            html.P(newer_close_notice(newer), className="env-verdict"),
            view,
        ],
    )


def render_panel_logic(
    *,
    app: ProgramDashApp,
    ips_config: IpsConfig,
) -> Component:
    """Render the Market data view for the current book."""
    return _safe_render(lambda: _view(app, ips_config))


# ── The controls: dividend, emergency override — review then confirm ────────


def target_options(state: ProgramState) -> list[dict[str, str]]:
    """List what can be overridden: spot, and each held lot's IV."""
    options = [{"label": "Spot", "value": io.TARGET_SPOT}]
    options.extend(
        {"label": f"IV: {lot_name(leg)}", "value": f"iv:{leg.position_id}"}
        for leg in state.record.legs
    )
    return options


def _review_children(review: io.Review) -> Component:
    parts: list[Component] = [html.P(review.summary, className="env-verdict")]
    parts.append(html.Ul([html.Li(line) for line in review.lines]))
    parts.extend(
        html.P(f"⚠ {warning}", className="field-hint trade-warning")
        for warning in review.warnings
    )
    return html.Div(parts)


def review_override(
    raw: dict[str, Any],
    state: ProgramState,
) -> tuple[Any, bool, Component | list[Any], Component]:
    """Validate the form and say what confirming would do. Writes nothing.

    Directly callable from tests, like the BOOK zone's other ``_..._logic``
    functions.

    Returns:
        ``(pending, confirm_row_hidden, review_text, status)``: the raw
        values to replay on confirm (``None`` when refused), whether the
        confirm row stays hidden, the review text, and a status line.

    """
    try:
        entry = io.parse_entry(raw, state)
        review = io.review_entry(entry, state)
    except io.InputEntryError as exc:
        return None, True, [], _status(str(exc), error=True)
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception("Unexpected error reviewing a pricing-input change")
        return None, True, [], _status(_UNEXPECTED, error=True)
    return (
        dict(raw),
        False,
        _review_children(review),
        _status("Review the change below, then confirm it.", error=False),
    )


def confirm_override(
    pending: dict[str, Any] | None,
    version: int,
    state: ProgramState,
) -> tuple[Any, Component, bool, Any]:
    """Record the reviewed change.

    Returns:
        ``(book_version, status, recorded, reload_to)``. The version is
        ``no_update`` unless it was recorded: a refused write never bumps it.
        When the change moves the book between priced and unpriced, the
        page's layout is the wrong one, so ``reload_to`` is the page to load
        and the version is left alone: redrawing the open panels would ask
        them for a book that is not there.

    """
    if not pending:
        return (
            no_update,
            _status("Review the change first, then confirm it.", error=True),
            False,
            no_update,
        )
    said: list[str] = []
    was_priced = state.priced

    def _record() -> None:
        entry = io.parse_entry(pending, state)
        said.append(io.review_entry(entry, state).summary)
        io.record_entry(entry, state)

    error = _guarded_mutation(_record)
    if error is not None:
        return no_update, _status(error, error=True), False, no_update
    message = f"Done: {said[0]}"
    if state.priced != was_priced:
        message += _NOW_PRICED if state.priced else _NOW_UNPRICED
        return no_update, _status(message, error=False), True, _PAGE_PATH
    return version + 1, _status(message, error=False), True, no_update


def confirm_dividend(
    version: int,
    state: ProgramState,
) -> tuple[Any, Component]:
    """Record the dividend yield as checked; the browser already confirmed."""
    error = _guarded_mutation(
        lambda: state.confirm_dividend_yield(confirm=True),
    )
    if error is not None:
        return no_update, _status(error, error=True)
    return version + 1, _status(
        "Dividend yield recorded as confirmed today.",
        error=False,
    )


def _dividend_controls() -> html.Div:
    return html.Div(
        [
            html.H4("Dividend yield"),
            html.Div(
                [
                    dcc.ConfirmDialogProvider(
                        id=_DIVIDEND_CONFIRM,
                        message=(
                            "Record the dividend yield as checked today? It "
                            "does not change the value. Check it against the "
                            "published yield first."
                        ),
                        children=html.Button(
                            "Confirm dividend yield",
                            className="btn btn-secondary",
                        ),
                    ),
                    html.Div(
                        [
                            html.Label("Or a new yield (%)"),
                            dcc.Input(
                                id=_DIVIDEND_VALUE,
                                type="text",
                                debounce=False,
                            ),
                        ],
                        className="editor-field",
                    ),
                    html.Button(
                        "Review yield",
                        id=_DIVIDEND_REVIEW,
                        n_clicks=0,
                    ),
                ],
                className="editor-row",
            ),
        ],
    )


def _override_controls() -> html.Details:
    return html.Details(
        [
            html.Summary(OVERRIDE_SUMMARY),
            html.P(
                "An override prices the book on your value until you clear "
                "it, and every page and the digest list it until then. Review "
                "shows exactly what confirming will do; nothing is written "
                "until you confirm.",
                className="plain-language",
            ),
            html.Div(
                [
                    html.Div(
                        [
                            html.Label("Input"),
                            dcc.Dropdown(
                                id=_TARGET,
                                options=[],
                                placeholder="Spot, or one option's IV",
                                clearable=False,
                            ),
                        ],
                        className="editor-field",
                    ),
                    html.Div(
                        [
                            html.Label("Action"),
                            dcc.RadioItems(
                                id=_ACTION,
                                options=[
                                    {
                                        "label": "Set my value",
                                        "value": "set",
                                    },
                                    {
                                        "label": "Clear my override",
                                        "value": "clear",
                                    },
                                ],
                                value="set",
                                inline=True,
                            ),
                        ],
                        className="editor-field",
                    ),
                    html.Div(
                        [
                            html.Label("Value (spot level; IV in %)"),
                            dcc.Input(id=_VALUE, type="text", debounce=False),
                        ],
                        className="editor-field",
                    ),
                    html.Button("Review", id=_REVIEW_BUTTON, n_clicks=0),
                ],
                className="editor-row",
            ),
        ],
        className="market-data-override-controls",
    )


def _controls() -> html.Div:
    """Build the dividend and override forms: a skeleton, no data."""
    return html.Div(
        [
            _dividend_controls(),
            _override_controls(),
            html.Div(id=_REVIEW_TEXT),
            html.Div(
                [
                    html.Button("Confirm", id=_CONFIRM_BUTTON, n_clicks=0),
                    html.Button("Cancel", id=_CANCEL_BUTTON, n_clicks=0),
                ],
                id=_CONFIRM_ROW,
                hidden=True,
            ),
            dcc.Store(id=_PENDING, data=None),
            dcc.Location(id=_RELOAD, refresh=True),
        ],
        className="pricing-controls",
    )


def layout(*, app: ProgramDashApp, ips_config: IpsConfig) -> html.Div:
    """Build the panel: heading, the guarded view, then the controls."""
    return html.Div(
        [
            html.H3(SECTION.title, id=SECTION.anchor_id),
            html.Div(
                render_panel_logic(app=app, ips_config=ips_config),
                id=_PANEL_ID,
            ),
            _controls(),
        ],
        className="panel",
    )


def register(app: ProgramDashApp, *, ips_config: IpsConfig) -> None:
    """Wire the panel's callbacks: re-render, options, review, confirm."""

    @app.callback(
        Output(_PANEL_ID, "children"),
        Input(BOOK_VERSION_STORE, "data"),
    )
    def _render_panel(_version: int) -> Component:
        return render_panel_logic(app=app, ips_config=ips_config)

    @app.callback(
        Output(_TARGET, "options"),
        Input(BOOK_VERSION_STORE, "data"),
    )
    def _refresh_targets(_version: int) -> list[dict[str, str]]:
        # A failed refresh empties the list (#489): old options would offer
        # an override on a lot that has gone.
        try:
            return target_options(app.program_state)
        except Exception:  # pylint: disable=broad-exception-caught
            _logger.exception("Could not list the override targets")
            return []

    @app.callback(
        Output(_PENDING, "data"),
        Output(_CONFIRM_ROW, "hidden"),
        Output(_REVIEW_TEXT, "children"),
        Output(MUTATION_STATUS, "children", allow_duplicate=True),
        Input(_REVIEW_BUTTON, "n_clicks"),
        Input(_DIVIDEND_REVIEW, "n_clicks"),
        State(_TARGET, "value"),
        State(_ACTION, "value"),
        State(_VALUE, "value"),
        State(_DIVIDEND_VALUE, "value"),
        prevent_initial_call=True,
    )
    def _review(
        override_clicks: int | None,
        dividend_clicks: int | None,
        target: str | None,
        action: str | None,
        value: str | None,
        dividend: str | None,
    ) -> tuple[Any, ...]:
        if not (override_clicks or dividend_clicks):
            return no_update, no_update, no_update, no_update
        raw: dict[str, Any] = (
            {"target": io.TARGET_DIVIDEND, "action": "set", "value": dividend}
            if ctx.triggered_id == _DIVIDEND_REVIEW
            else {"target": target, "action": action, "value": value}
        )
        return review_override(raw, app.program_state)

    @app.callback(
        Output(BOOK_VERSION_STORE, "data", allow_duplicate=True),
        Output(MUTATION_STATUS, "children", allow_duplicate=True),
        Output(_PENDING, "data", allow_duplicate=True),
        Output(_CONFIRM_ROW, "hidden", allow_duplicate=True),
        Output(_REVIEW_TEXT, "children", allow_duplicate=True),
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
        if not n_clicks:
            return (no_update,) * 6
        new_version, status, recorded, reload_to = confirm_override(
            pending,
            version,
            app.program_state,
        )
        if not recorded:
            return (new_version, status, *(no_update,) * 4)
        return new_version, status, None, True, [], reload_to

    @app.callback(
        Output(BOOK_VERSION_STORE, "data", allow_duplicate=True),
        Output(MUTATION_STATUS, "children", allow_duplicate=True),
        Input(_DIVIDEND_CONFIRM, "submit_n_clicks"),
        State(BOOK_VERSION_STORE, "data"),
        prevent_initial_call=True,
    )
    def _confirm_dividend(
        submit_n_clicks: int | None,
        version: int,
    ) -> tuple[Any, Any]:
        if not submit_n_clicks:
            return no_update, no_update
        return confirm_dividend(version, app.program_state)

    @app.callback(
        Output(_PENDING, "data", allow_duplicate=True),
        Output(_CONFIRM_ROW, "hidden", allow_duplicate=True),
        Output(_REVIEW_TEXT, "children", allow_duplicate=True),
        Input(_CANCEL_BUTTON, "n_clicks"),
        prevent_initial_call=True,
    )
    def _cancel(n_clicks: int | None) -> tuple[Any, ...]:
        if not n_clicks:
            return no_update, no_update, no_update
        return None, True, []
