"""The `/design` page's BOOK zone: add/remove positions, import/export.

Every mutating callback routes through a module-level ``_..._logic``
function that is directly callable from tests (the ``@app.callback``-
decorated function is a thin wrapper reading Dash-specific context, e.g.
``dash.ctx``, and handing plain values to it). Failures are contained by
:func:`_guarded_mutation` — except :func:`_import_logic`, which needs to
tell a policy refusal apart from any other failure and so handles its
own try/except — so nothing here ever leaks a traceback to the browser,
and a failed mutation never bumps ``book-version``: the single
``dcc.Store`` every read-only panel on the page (this zone's own
position table, and every PLANNING/EXPLORATION panel) watches for "the
book changed, re-read it." Those other zones' reads have no mutator to
guard, so they use ``panel_guard.safe_render`` instead — the same
no-leaked-traceback discipline, applied to an engine ``ValueError`` (a
structurally missing input) rather than a failed mutation.

``BOOK_VERSION_STORE`` and ``MUTATION_STATUS`` are exported because
every other panel module watches the former, and the PLANNING zone's
Market data panel writes into both (#308's cross-zone id straddler: its
override and dividend controls change what prices the book).
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import yaml
from dash import ALL, Input, Output, State, ctx, dcc, html, no_update
from dash.development.base_component import Component

from deltadewa.analysis.convexity_band import NOT_MEASURED
from deltadewa.analysis.crash_repricing import is_expiry_reached
from deltadewa.app import trade_entry as te
from deltadewa.app.panel_guard import safe_render as _safe_render
from deltadewa.app.panel_guard import safe_value
from deltadewa.app.panel_guard import status_message as _status
from deltadewa.app.section_nav import SectionSpec, back_to_top_link
from deltadewa.app.unpriced import names_unpriced_in_totals
from deltadewa.clock import describe_stamp, program_now
from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.formatters.values import (
    format_count,
    format_date,
    format_index,
    format_money,
    format_number,
    format_price,
    format_strike,
)
from deltadewa.persistence import PortfolioSerializer
from deltadewa.state import ConfirmationRequiredError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import tzinfo

    from deltadewa.app.factory import ProgramDashApp
    from deltadewa.portfolio.book_record import LegRecord
    from deltadewa.portfolio.core import OptionPortfolio
    from deltadewa.state import ImportCandidate, ProgramState

_logger = logging.getLogger(__name__)

# #325: what a pending (refused, awaiting confirm) import remembers about
# its source — a server-side path, or an upload's filename + data-URI
# contents. JSON-serializable, so it round-trips through the
# "import-pending-path" dcc.Store unchanged.
_ImportSource = dict[str, str | None]


# The two ids every other zone/panel module needs: every PLANNING and
# EXPLORATION panel watches BOOK_VERSION_STORE as its re-render trigger,
# and the Market data panel's dividend and override controls write both.
BOOK_VERSION_STORE = "book-version"
MUTATION_STATUS = "mutation-status"
#: Where Import and Export report, beside their own buttons (#499, #503).
IMPORT_STATUS = "import-status"
#: Which file Import will read, under the two controls that choose it (#502).
IMPORT_SELECTED = "import-selected"
#: The ``type`` of each Positions row's tick box, which ``grouping`` reads.
GROUP_SELECT = "group-select"

#: #357: this zone's TOC entries and heading ids, in render order. The
#: trade forms (``trades.SECTIONS``, #446) sit between the two groups: they
#: act on the lots the table lists, and the page composes the TOC around
#: them because ``trades`` imports this module and not the reverse.
SECTIONS_BEFORE_TRADES: Final[tuple[SectionSpec, ...]] = (
    SectionSpec(anchor_id="section-add-position", title="Add a position"),
    SectionSpec(anchor_id="section-positions", title="Positions"),
)
SECTIONS_AFTER_TRADES: Final[tuple[SectionSpec, ...]] = (
    SectionSpec(anchor_id="section-import-export", title="Import / export"),
)
SECTIONS: Final[tuple[SectionSpec, ...]] = (
    *SECTIONS_BEFORE_TRADES,
    *SECTIONS_AFTER_TRADES,
)

#: #357: this zone's own TOC group heading id — the anchor a "Book" link
#: in the page-level TOC's group label jumps to.
ZONE_ANCHOR: Final[str] = "zone-book"


def _guarded_mutation(action: Callable[[], None]) -> str | None:
    """Run a ``ProgramState`` mutator; never let it leak a traceback.

    Args:
        action: A zero-argument callable performing exactly one
            ``ProgramState`` mutation. Its return value is ignored — the
            caller supplies its own success message, since this only
            ever reports failure.

    Returns:
        ``None`` on success, or a clean, user-facing message on failure.

    """
    try:
        action()
    except ConfirmationRequiredError as exc:
        return str(exc)
    except (ValueError, IndexError) as exc:
        return str(exc)
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception("Unexpected error applying a /design mutation")
        return "Something went wrong — see the server log."
    return None


def _position_row(
    index: int,
    position: LegRecord,
    *,
    priced: bool,
) -> html.Tr:
    """Build one editable <tr>: the position, plus a confirm-gated remove."""
    entry_premium_text = (
        format_price(position.entry_premium)
        if position.entry_premium is not None
        else "—"
    )
    confirm_message = (
        f"Remove position {index}: "
        f"{format_count(position.quantity, 'contract')} of "
        f"{position.option_type.value} "
        f"{format_strike(position.strike_price)} exp "
        f"{format_date(position.expiry)}? This "
        "records a deletion with no cash, so the period it falls in "
        "cannot be reconciled, and it cannot be turned into a close "
        "later. A lot entered with Add keeps its opening fill in the "
        "history, so re-adding it would record the purchase twice. Use "
        "Remove only for a lot that should never have been in the book; to "
        "book a trade, cancel and use Record a trade."
    )
    return html.Tr(
        [
            html.Td(
                dcc.Checklist(
                    id={"type": GROUP_SELECT, "lot": position.position_id},
                    options=[{"label": "", "value": "on"}],
                    value=[],
                ),
            ),
            html.Td(
                format_strike(position.strike_price)
                + ("" if priced else f" ({NOT_MEASURED})"),
            ),
            html.Td(position.option_type.value),
            html.Td(position.exercise_style.value),
            html.Td(format_date(position.expiry)),
            html.Td(format_number(position.quantity)),
            html.Td(entry_premium_text),
            # Legs sharing a tag roll as one (#505).
            html.Td(position.structure_id or ""),
            html.Td(
                dcc.ConfirmDialogProvider(
                    id={"type": "remove-confirm", "index": index},
                    message=confirm_message,
                    children=html.Button(
                        "Remove",
                        className="btn btn-remove",
                    ),
                ),
            ),
        ],
    )


@names_unpriced_in_totals
def _net_delta_readout(*, portfolio: OptionPortfolio) -> Component:
    """Render Part X #10's scalar: net delta, right now.

    The grid form survived the Dash rebuild (``net_delta`` is one of the
    EXPLORATION heatmaps' metric options); the scalar the notebooks' Net
    Hedge Summary showed did not. It belongs beside the underlying quantity
    because that input is the other half of the same sentence — how much
    equity is held, and how much of it the options actually offset.
    """
    stats = portfolio.summary_stats()
    net_delta = stats.get("net_delta")
    if net_delta is None:
        return html.P(
            (
                "Net delta is unavailable — "
                "the book's Greeks could not be computed."
            ),
            className="plain-language",
        )
    exposure = (
        "the directional exposure of the priced lots and the equity"
        if portfolio.unpriced_legs
        else "the book's total directional exposure, options and equity "
        "combined"
    )
    return html.P(
        f"Net delta {format_count(net_delta, 'share')} against "
        f"{format_count(portfolio.underlying_quantity, 'share')} of "
        "underlying — "
        f"{exposure}.",
        className="plain-language",
    )


def _total_underlying_value_readout(portfolio: OptionPortfolio) -> Component:
    """Render #324: underlying quantity x spot, read off the domain layer.

    Reuses ``OptionPortfolio.total_underlying_value()`` rather than
    multiplying the two BOOK-zone inputs together here — the page stays
    a thin read of the number the carry budget and strike ladder are
    already sizing against, not a second copy of the computation.
    """
    return html.P(
        f"Total underlying value: "
        f"{format_money(portfolio.total_underlying_value())} — "
        f"{format_count(portfolio.underlying_quantity, 'share')} at SPX "
        f"{format_index(portfolio.spot_price, places=2)}.",
        className="plain-language",
    )


def _render_position_table_logic(
    *,
    positions: Sequence[LegRecord],
    unpriced: frozenset[str] = frozenset(),
) -> Component:
    """Build the position table wholesale from the saved book's lots.

    Always a full rebuild, never a ``Patch()`` — removing a position
    shifts every later index, so every remove button's id must be
    recomputed from the current list, not patched in place.

    Takes the lots (``ProgramState.record.legs``, immutable, so safe to
    iterate while another thread edits, #299), not the priced book, so a
    lot nothing prices is listed and can be removed. *unpriced* names those.
    """
    if not positions:
        return html.P("No positions in the book yet.")

    header = html.Tr(
        [
            html.Th("Group"),
            html.Th("Strike"),
            html.Th("Type"),
            html.Th("Exercise"),
            html.Th("Expiry"),
            html.Th("Contracts"),
            html.Th("Entry premium, per share"),
            html.Th("Structure"),
            html.Th(""),
        ],
    )
    rows = [
        _position_row(
            index,
            position,
            priced=position.position_id not in unpriced,
        )
        for index, position in enumerate(positions)
    ]
    return html.Table(
        [html.Thead(header), html.Tbody(rows)],
        className="position-table",
    )


def _add_position_logic(  # pylint: disable=too-many-arguments
    *,
    strike: float | None,
    maturity: str | None,
    quantity: float | None,
    option_type: str,
    exercise_style: str,
    entry_premium: float | None,
    fees: float | None,
    trade_date: str | None,
    structure_id: str | None,
    version: int,
    state: ProgramState,
) -> tuple[Any, ...]:
    """Add a position from the BOOK zone's add-form, as an opening fill.

    The form records a trade: the premium and the fees are required, and
    the lot goes in through ``ProgramState.open_position`` so the history
    holds an ``OPEN`` fill with its price and fees rather than one with the
    fees not captured (#446). ``0`` is a legal fee; blank is refused.

    Returns:
        A tuple matching the callback's Outputs: the new ``book-version``
        (or ``no_update`` on failure), a status message, the form's fields
        — freshly built on success (so the operator isn't typing over stale
        values on the next add, and no input remembers the last one) and
        ``no_update`` on failure (so a typo can be fixed and resubmitted
        rather than retyped from scratch) — and finally ``False`` for the
        ``add-form-fieldset``'s ``disabled``, on every branch: a
        clientside callback (see :func:`register`) sets it ``True`` the
        instant the button is clicked, closing the window #387 reported
        (typing a new entry while a submission is in flight, only to have
        this response's field-clear silently overwrite it) by disabling
        every field in the form, not just the button — nothing can be
        typed into it until the response has landed. This is what
        re-opens the form once the response — success or failure — has
        actually been applied.

    """
    raw = {
        "strike": strike,
        "maturity": maturity,
        "quantity": quantity,
        "option_type": option_type,
        "exercise_style": exercise_style,
        "price": entry_premium,
        "fees": fees,
        "date": trade_date,
        "structure_id": structure_id,
    }

    warned: list[str] = []

    def _do_add() -> None:
        # A plain def, not a lambda: _guarded_mutation's Callable[[], None]
        # discards a def's return value more predictably under mypy than a
        # lambda's inferred return type does. Parsing happens in here so a
        # refused form and a refused write read the same to the operator.
        order, traded = te.parse_open(raw, today=te.program_today(state))
        # Add records on submit, so it cannot warn in a review the way the
        # trade forms do: it says so beside "Added." instead. Read before
        # the write, so a history that cannot be read refuses the add
        # rather than recording it unwarned.
        warned.extend(te.back_dating_warnings(state, traded))
        state.open_position(order, trade_date=traded)

    error = _guarded_mutation(_do_add)
    if error is not None:
        return no_update, _status(error, error=True), no_update, False

    # Reset the exercise-style field back to the IPS default rather than
    # whatever was just submitted — ips_config is guaranteed non-None in
    # practice (the page is gated on it), the None branch only exists so
    # this stays type-safe without a runtime assertion.
    reset_style = (
        state.ips_config.pricing.exercise_style.value
        if state.ips_config is not None
        else exercise_style
    )
    # The lot is already recorded: a rebuild that raises must not strand the
    # form (no version bump, no "Added.", the fieldset left locked), so the
    # fields are left as they were and the form re-opens.
    fields: Any = no_update
    try:
        fields = _add_form_fields(reset_style)
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception("Could not rebuild the add-position form")
    message = " ".join(("Added.", *(f"⚠ {text}" for text in warned)))
    return version + 1, _status(message, error=False), fields, False


def _remove_position_logic(
    *,
    index: int,
    version: int,
    state: ProgramState,
) -> tuple[Any, Component]:
    """Remove position *index* — the browser's confirm already happened.

    ``ConfirmDialogProvider``'s ``submit_n_clicks`` only increments once
    the native confirm dialog is accepted, so ``confirm=True`` is always
    correct here; the confirm gate lives client-side, not as a second
    Python-level check.
    """
    error = _guarded_mutation(
        lambda: state.remove_position(index, confirm=True),
    )
    if error is not None:
        return no_update, _status(error, error=True)
    return version + 1, _status("Removed.", error=False)


def _set_underlying_quantity_logic(
    *,
    value: float | None,
    version: int,
    state: ProgramState,
) -> tuple[Any, Component]:
    """Set the underlying notional being hedged."""
    if value is None:
        return no_update, _status(
            "Underlying quantity cannot be blank.",
            error=True,
        )
    error = _guarded_mutation(lambda: state.set_underlying_quantity(value))
    if error is not None:
        return no_update, _status(error, error=True)
    return version + 1, _status("Underlying quantity updated.", error=False)


def _guarded_position_table(state: ProgramState) -> Component:
    """Render the position table, or a notice in its place (#489).

    Both the page and the refresh callback come through here. A refresh that
    raised would otherwise leave the old rows on screen, and each row's Remove
    button carries a position's index: after an edit, a stale row could remove
    a different leg from the one it shows.
    """
    return _safe_render(
        lambda: _render_position_table_logic(
            positions=state.record.legs,
            unpriced=state.resolution.unmeasured_legs,
        ),
    )


def _import_picker_field(state: ProgramState) -> html.Div:
    """Build the server-file picker; uploading works even if listing fails."""
    unlisted: list[dict[str, str]] = []
    options, notice = safe_value(
        lambda: _import_picker_options(
            state.list_import_candidates(),
            state.program_timezone,
        ),
        unlisted,
        failed=(
            "The files on the server could not be listed. Uploading one "
            "still works — see the server log."
        ),
    )
    children: list[Component] = [
        html.Label("Choose a file on the server"),
        dcc.Dropdown(
            id="import-source-picker",
            options=options,
            placeholder="Choose a file…",
        ),
    ]
    if notice is not None:
        children.append(notice)
    return html.Div(children, className="editor-field")


def _decode_upload_contents(contents: str) -> bytes:
    """Decode a ``dcc.Upload`` data URI (``data:<mime>;base64,<data>``).

    Raises:
        ValueError: *contents* isn't a base64 data URI, or its payload
            isn't valid base64 — both surfaced as the one "couldn't be
            read" message #325's malformed-file acceptance criterion asks
            for, rather than a raw ``binascii.Error``.

    """
    _prefix, separator, encoded = contents.partition("base64,")
    if not separator:
        raise ValueError("The uploaded file could not be read.")
    try:
        return base64.b64decode(encoded, validate=True)
    except binascii.Error as exc:
        raise ValueError("The uploaded file could not be read.") from exc


class _ImportedUnsavedError(ValueError):
    """The book was replaced, and saving it afterwards failed."""


def _import_message(
    exc: Exception,
    *,
    path: Path,
    name: str,
    export_dir: Path,
) -> str:
    """Say why an import failed: the file's name, never a server path (#503).

    A parse error is cut down to what was wrong and the line; the parser's
    full text goes to the log. Any other message keeps its words, with
    *path* named as *name* and paths under *export_dir* made relative.
    """
    for error in (exc, exc.__cause__):
        if isinstance(error, yaml.MarkedYAMLError) and error.problem_mark:
            return (
                f"{name} is not valid YAML: {error.problem} at line "
                f"{error.problem_mark.line + 1}."
            )
        if isinstance(error, json.JSONDecodeError):
            return (
                f"{name} is not valid JSON: {error.msg} at line {error.lineno}."
            )
    if isinstance(exc, OSError):
        if exc.filename is not None and Path(exc.filename) == path:
            return f"{name} could not be read."
        why = exc.strerror or "a file could not be written"
        return f"{name} was not imported: {why}."
    said = str(exc).replace(str(path), name)
    for folder in (export_dir, path.parent):
        if str(folder) != ".":
            said = said.replace(f"{folder}{os.sep}", "")
    return said


def _import_file(
    path: Path,
    *,
    name: str,
    confirm: bool,
    state: ProgramState,
) -> None:
    """Import *path*, reporting a failure under the file's *name*."""
    before = state.record
    try:
        state.import_portfolio(path, confirm=confirm)
    except (ValueError, OSError) as exc:
        _logger.warning("importing %s failed", name, exc_info=True)
        if state.record is not before:
            raise _ImportedUnsavedError(
                f"{name} was imported but could not be saved: the book on "
                "screen holds changes that are not on disk. Check Positions "
                "and Book changes before importing again.",
            ) from exc
        raise ValueError(
            _import_message(
                exc,
                path=path,
                name=name,
                export_dir=state.state_path.parent,
            ),
        ) from exc


def _apply_import(
    source: _ImportSource,
    *,
    confirm: bool,
    state: ProgramState,
) -> None:
    """Replace the live portfolio from *source* — a path or an upload.

    Both origins funnel into the same ``ProgramState.import_portfolio``
    call, so the confirm gate and the format-detecting importer behave
    identically either way. An upload has no server path yet, so it's
    decoded and written to a temp file under the state's own export
    directory first — removed again in ``finally``, success or failure
    alike, since a refused (dirty, unconfirmed) import is retried from the
    *cached* upload contents (see :func:`_import_logic`), never from this
    temp file.
    """
    if source["kind"] == "upload":
        contents = source["contents"]
        filename = source["filename"] or "upload"
        if not contents:
            raise ValueError("The uploaded file could not be read.")
        if PortfolioSerializer.detect_file_format(filename) is None:
            raise ValueError(f"Unsupported file format: {filename}")
        payload = _decode_upload_contents(contents)
        suffix = Path(filename).suffix
        with tempfile.NamedTemporaryFile(
            dir=state.state_path.parent,
            suffix=suffix,
            delete=False,
        ) as handle:
            handle.write(payload)
        temp_path = Path(handle.name)
        try:
            _import_file(
                temp_path,
                name=Path(filename).name,
                confirm=confirm,
                state=state,
            )
        finally:
            temp_path.unlink(missing_ok=True)
        return

    value = source["value"]
    if not value:
        raise ValueError("An import path is required.")
    path = Path(value)
    _import_file(path, name=path.name, confirm=confirm, state=state)


def _source_name(source: _ImportSource) -> str:
    """Return the file's name, never a server path."""
    if source["kind"] == "upload":
        return Path(source["filename"] or "upload").name
    return Path(source["value"] or "").name


def _choose_logic(
    *,
    chose_upload: bool,
    picked: str | None,
    filename: str | None,
) -> tuple[Any, Any, Any, Any]:
    """Keep one pending import source, the last chosen, and name it (#501).

    ``dcc.Upload`` holds its file until it is cleared, so a server file
    chosen after an upload was silently beaten by it. Choosing either now
    empties the other.

    Args:
        chose_upload: Whether the upload is what just changed.
        picked: The server picker's value.
        filename: The upload's file name.

    Returns:
        ``(picker value, upload contents, upload filename, label)``.

    """
    if chose_upload and filename:
        name = Path(filename).name
        if PortfolioSerializer.detect_file_format(name) is None:
            refusal = _status(
                f"{name} cannot be imported: choose a .yaml, .yml or .json "
                "file.",
                error=True,
            )
            return None, None, None, refusal
        return None, no_update, no_update, f"Selected: {name} (uploaded)"
    if not chose_upload and picked:
        label = f"Selected: {Path(picked).name} (on the server)"
        return no_update, None, None, label
    # One was emptied: say what is still held.
    if filename:
        label = f"Selected: {Path(filename).name} (uploaded)"
    elif picked:
        label = f"Selected: {Path(picked).name} (on the server)"
    else:
        label = ""
    return no_update, no_update, no_update, label


def _import_logic(
    *,
    confirm: bool,
    source_path: str | None,
    upload_contents: str | None,
    upload_filename: str | None,
    pending_source: _ImportSource | None,
    version: int,
    state: ProgramState,
) -> tuple[Any, Component, Any, Any]:
    """Import a portfolio export, refusing over unsaved changes.

    Two ways in (#325): *source_path*, chosen from the server-side file
    picker, or *upload_contents*/*upload_filename*, from the operator's own
    machine. Only one is held at a time, the last chosen
    (:func:`_choose_logic`, #501). On confirm, *pending_source* (not the
    controls' current values) is replayed, so a confirm-retry imports exactly
    what was refused; choosing another file withdraws the offer.

    Doesn't route through :func:`_guarded_mutation` — unlike the other
    mutators, this needs to tell a policy refusal
    (``ConfirmationRequiredError``) apart from any other failure, since
    only a refusal should remember the source and reveal the confirm row;
    any other failure (a bad path, a malformed file) should not offer
    "confirm and retry," since retrying would just fail again the same way.

    Returns:
        ``(book_version, status, pending_source, confirm_row_hidden)``.

    """
    source: _ImportSource | None
    if confirm:
        source = pending_source
    elif upload_contents:
        source = {
            "kind": "upload",
            "filename": upload_filename,
            "contents": upload_contents,
        }
    elif source_path:
        source = {"kind": "path", "value": source_path}
    else:
        source = None

    if not source:
        # Unrelated to the confirm flow — leave any existing pending
        # source/reveal state exactly as it was.
        return (
            no_update,
            _status("Choose a file to import.", error=True),
            no_update,
            no_update,
        )

    try:
        _apply_import(source, confirm=confirm, state=state)
    except ConfirmationRequiredError:
        refusal = (
            f"{_source_name(source)} was not imported: unsaved changes would "
            "be discarded. Confirm & import below replaces them."
        )
        return no_update, _status(refusal, error=True), source, False
    except _ImportedUnsavedError as exc:
        # The book did change, so the tables have to be redrawn.
        return version + 1, _status(str(exc), error=True), None, True
    except (ValueError, OSError) as exc:
        return no_update, _status(str(exc), error=True), no_update, True
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception("Unexpected error importing a /design portfolio")
        return (
            no_update,
            _status("Something went wrong — see the server log.", error=True),
            no_update,
            True,
        )

    # #365: an imported book may legitimately hold a leg that expired
    # after being added (persistence.py's importers pass
    # reject_expired=False) — the CLI importer prints a leg-by-leg
    # breakdown (app/import_portfolio.py's _warn_if_expired_legs); the
    # status-message plumbing here only carries one line, so a summary
    # count is the equivalent advisory for this surface.
    expired_count = sum(
        1
        for lot in state.record.legs
        if is_expiry_reached(lot.expiry, valuation_date=state.valuation_date)
    )
    count = len(state.record.legs)
    lots = format_count(count, "lot")
    message = f"Imported {_source_name(source)}: {lots}."
    if expired_count:
        expired = format_count(expired_count, "already-expired leg")
        message += f" Imported with {expired}; see position detail."
    return version + 1, _status(message, error=False), None, True


def _export_logic(
    *,
    state: ProgramState,
    export_format: str,
) -> tuple[Any, Component]:
    """Snapshot the live book and package it for browser download.

    Read-only — doesn't touch ``book-version``, correctly outside the
    "failed mutation" concern entirely. *export_format* (#325) is
    ``"yaml"`` or ``"json"``, from the export-format control; it decides
    both the written format and the downloaded file's extension.
    """
    # Stamped in the program's timezone: the file name is what a human
    # sorts and cites, so it should read as the desk's clock, not UTC.
    stamp = program_now(
        state.ips_config.program.timezone
        if state.ips_config is not None
        else None,
    )
    filename = f"design-export-{stamp:%Y%m%dT%H%M%S}.{export_format}"
    try:
        path = state.export_snapshot(filename, fmt=export_format)
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception("Unexpected error exporting the /design book")
        return no_update, _status(
            "Something went wrong — see the server log.",
            error=True,
        )
    # dash has no stub for dcc.send_file.
    download = dcc.send_file(  # type: ignore[attr-defined,no-untyped-call]
        str(path),
    )
    return download, _status(f"Exported to {filename}.", error=False)


def _import_picker_options(
    candidates: Sequence[ImportCandidate],
    zone: tzinfo,
) -> list[dict[str, str]]:
    """Format :meth:`ProgramState.list_import_candidates` for a Dropdown.

    Filename plus modified time, per #325's acceptance criteria — enough
    to tell two files apart without opening either.
    """
    return [
        {
            "label": (
                f"{candidate.path.name} — modified "
                f"{describe_stamp(candidate.modified_at, zone)}"
            ),
            "value": str(candidate.path),
        }
        for candidate in candidates
    ]


def _add_form_fields(default_style: str) -> list[Component]:
    """Build the add-position form's fields, fresh.

    Rebuilt rather than cleared after a successful add (see
    :func:`_add_position_logic`): a ``dcc.Input`` the server blanks by
    setting ``value`` to ``None`` keeps the last value the operator typed
    and ignores the next entry if it is the same, so adding two lots with
    the same quantity, or the same ``0`` fees, in a row read as blank. A
    new component has no such memory.
    """
    return [
        html.Div(
            [
                html.Label("Strike"),
                dcc.Input(id="add-strike", type="number"),
            ],
            className="editor-field",
        ),
        html.Div(
            [
                html.Label("Maturity"),
                dcc.DatePickerSingle(id="add-maturity"),
            ],
            className="editor-field",
        ),
        html.Div(
            [
                html.Label("Quantity"),
                dcc.Input(id="add-quantity", type="number"),
            ],
            className="editor-field",
        ),
        html.Div(
            [
                html.Label("Type"),
                dcc.RadioItems(
                    id="add-option-type",
                    options=[
                        OptionType.PUT.value,
                        OptionType.CALL.value,
                    ],
                    value=OptionType.PUT.value,
                ),
            ],
            className="editor-field",
        ),
        html.Div(
            [
                html.Label("Exercise style"),
                dcc.RadioItems(
                    id="add-exercise-style",
                    options=[
                        ExerciseStyle.EUROPEAN.value,
                        ExerciseStyle.AMERICAN.value,
                    ],
                    value=default_style,
                ),
            ],
            className="editor-field",
        ),
        html.Div(
            [
                html.Label("Entry premium per share"),
                dcc.Input(
                    id="add-entry-premium",
                    type="number",
                ),
            ],
            className="editor-field",
        ),
        html.Div(
            [
                html.Label("Fees (enter 0 if none)"),
                dcc.Input(id="add-fees", type="number"),
            ],
            className="editor-field",
        ),
        html.Div(
            [
                html.Label("Trade date"),
                dcc.DatePickerSingle(id="add-trade-date"),
                html.Small(
                    "Blank means today (the program's date).",
                    className="field-hint",
                ),
            ],
            className="editor-field",
        ),
        html.Div(
            [
                html.Label("Structure (optional)"),
                dcc.Input(
                    id="add-structure-id",
                    type="text",
                    placeholder="e.g. collar-2027",
                ),
                html.Small(
                    "Same tag on both legs of a spread — the "
                    "roll planner then moves them together "
                    "and nets their cost. Blank = standalone.",
                    className="field-hint",
                ),
            ],
            className="editor-field",
        ),
    ]


def layout(
    *,
    app: ProgramDashApp,
    portfolio: OptionPortfolio,
    default_style: str,
    grouping_form: Component,
    trade_forms: Component,
) -> html.Div:
    """Build the BOOK zone: add form, positions, trade forms, import/export.

    *grouping_form* and *trade_forms* are ``grouping.layout()`` and
    ``trades.layout()``, handed in by the page: both modules import this one
    for the ids it shares, so this module cannot import them back.
    """
    return html.Div(
        [
            html.Div(
                [
                    html.Label("Underlying quantity"),
                    dcc.Input(
                        id="underlying-qty",
                        type="number",
                        value=portfolio.underlying_quantity,
                        debounce=True,
                    ),
                ],
                className="editor-field",
            ),
            html.Div(
                _safe_render(
                    lambda: _net_delta_readout(portfolio=portfolio),
                ),
                id="net-delta-readout",
            ),
            html.Div(
                _safe_render(
                    lambda: _total_underlying_value_readout(portfolio),
                ),
                id="book-total-underlying-value",
            ),
            html.H3(
                SECTIONS_BEFORE_TRADES[0].title,
                id=SECTIONS_BEFORE_TRADES[0].anchor_id,
            ),
            html.P(
                "Adding a position records the trade: the premium and the "
                "fees are both required (enter 0 for no fees), and it is "
                "written to the history as an opening fill. A lot you "
                "already hold comes in through an import, not here. To fix "
                "a mistyped trade, use Correct a recorded trade under Book "
                "changes, not Remove and Add. To record a close, a "
                "settlement or a roll, use Record a trade below, not "
                "Remove.",
                className="plain-language",
            ),
            html.Fieldset(
                [
                    # ``display: contents`` keeps the fields laid out as
                    # direct flex children of the fieldset.
                    html.Div(
                        _add_form_fields(default_style),
                        id="add-form-fields",
                        style={"display": "contents"},
                    ),
                    html.Button(
                        "Add position",
                        id="add-submit",
                        className="btn btn-primary",
                    ),
                ],
                id="add-form-fieldset",
                className="editor-form",
                disabled=False,
            ),
            html.Div(id=MUTATION_STATUS),
            html.H3(
                SECTIONS_BEFORE_TRADES[1].title,
                id=SECTIONS_BEFORE_TRADES[1].anchor_id,
            ),
            html.Div(
                _guarded_position_table(app.program_state),
                id="position-table",
            ),
            grouping_form,
            trade_forms,
            html.H3(
                SECTIONS_AFTER_TRADES[0].title,
                id=SECTIONS_AFTER_TRADES[0].anchor_id,
            ),
            html.Div(
                [
                    _import_picker_field(app.program_state),
                    html.Div(
                        [
                            html.Label("...or upload one"),
                            dcc.Upload(
                                id="import-upload",
                                children=html.Button(
                                    "Choose file to upload",
                                    className="btn",
                                ),
                            ),
                        ],
                        className="editor-field",
                    ),
                    html.Div(id=IMPORT_SELECTED, className="field-hint--wide"),
                    html.Button(
                        "Import",
                        id="import-submit",
                        className="btn btn-primary",
                    ),
                    html.Div(id=IMPORT_STATUS, className="field-hint--wide"),
                    html.Div(
                        [
                            html.Label("Export format"),
                            dcc.RadioItems(
                                id="export-format",
                                options=["yaml", "json"],
                                value="yaml",
                            ),
                        ],
                        className="editor-field",
                    ),
                    html.Button(
                        "Export",
                        id="export-submit",
                        className="btn btn-primary",
                    ),
                ],
                className="editor-form",
            ),
            html.Div(
                [
                    html.P(
                        "Unsaved changes would be discarded by this import.",
                    ),
                    html.Button(
                        "Confirm & import",
                        id="import-confirm-submit",
                        className="btn btn-primary",
                    ),
                ],
                id="import-confirm-row",
                className="import-confirm-row",
                hidden=True,
            ),
            back_to_top_link(),
            dcc.Download(id="export-download"),
            dcc.Store(id=BOOK_VERSION_STORE, data=0),
            dcc.Store(id="import-pending-path", data=None),
        ],
        className="zone-book",
    )


def register(app: ProgramDashApp) -> None:
    """Wire the BOOK zone's mutating callbacks and its own read-only reads.

    Called only from :func:`deltadewa.app.pages.design.page.register_callbacks`
    after that function's own ``app.ips_config is None`` guard — none of
    the callbacks below read ``ips_config``, so this needs no guard or
    capture of its own.
    """
    # #387: the add-position form race. A plain (server) callback reads
    # AND clears the form in one round trip, with nothing disabling the
    # fields while a submission is in flight — typing a new entry then
    # gets wiped by the previous submission's response landing on top of
    # it. This clientside callback locks the *whole form* (every field,
    # not just the button) the instant "Add position" is clicked, with no
    # server round trip — a disabled <fieldset> natively disables every
    # descendant control, including dcc.DatePickerSingle's plain <input>,
    # so there is no window at all where a keystroke could land in it
    # while a response is pending. The server callback below re-enables
    # it once the response has actually been applied (every branch of
    # `_add_position_logic` returns `False` for this Output — success and
    # failure alike, so a rejected submission's fields stay editable
    # rather than trapped behind a stuck-disabled form).
    # dash has no stub for clientside_callback.
    app.clientside_callback(  # type: ignore[no-untyped-call]
        "function(n_clicks) { return true; }",
        Output("add-form-fieldset", "disabled", allow_duplicate=True),
        Input("add-submit", "n_clicks"),
        prevent_initial_call=True,
    )

    @app.callback(
        Output(BOOK_VERSION_STORE, "data", allow_duplicate=True),
        Output(MUTATION_STATUS, "children", allow_duplicate=True),
        Output("add-form-fields", "children"),
        Output("add-form-fieldset", "disabled", allow_duplicate=True),
        Input("add-submit", "n_clicks"),
        State("add-strike", "value"),
        State("add-maturity", "date"),
        State("add-quantity", "value"),
        State("add-option-type", "value"),
        State("add-exercise-style", "value"),
        State("add-entry-premium", "value"),
        State("add-fees", "value"),
        State("add-trade-date", "date"),
        State("add-structure-id", "value"),
        State(BOOK_VERSION_STORE, "data"),
        prevent_initial_call=True,
    )
    def _add_position(  # pylint: disable=too-many-arguments
        _n_clicks: int,
        strike: float | None,
        maturity: str | None,
        quantity: float | None,
        option_type: str,
        exercise_style: str,
        entry_premium: float | None,
        fees: float | None,
        trade_date: str | None,
        structure_id: str | None,
        version: int,
    ) -> tuple[Any, ...]:
        return _add_position_logic(
            strike=strike,
            maturity=maturity,
            quantity=quantity,
            option_type=option_type,
            exercise_style=exercise_style,
            entry_premium=entry_premium,
            fees=fees,
            trade_date=trade_date,
            structure_id=structure_id,
            version=version,
            state=app.program_state,
        )

    @app.callback(
        Output(BOOK_VERSION_STORE, "data", allow_duplicate=True),
        Output(MUTATION_STATUS, "children", allow_duplicate=True),
        Input({"type": "remove-confirm", "index": ALL}, "submit_n_clicks"),
        State(BOOK_VERSION_STORE, "data"),
        prevent_initial_call=True,
    )
    def _remove_position(
        _all_submit_clicks: list[int | None],
        version: int,
    ) -> tuple[Any, Any]:
        triggered = ctx.triggered_id
        if not isinstance(triggered, dict):
            # Defensive only — prevent_initial_call=True already keeps
            # this from firing without a real click.
            return no_update, no_update
        # A pattern-matching ALL input fires once, with submit_n_clicks
        # still None, the moment a *new* matching component first
        # appears in the DOM (e.g. the position table's first render) —
        # not just on an actual confirmed click. prevent_initial_call
        # only suppresses the callback's own initial dispatch, not this;
        # ctx.triggered[0]["value"] is the real click count, so a falsy
        # value here means "just appeared," not "confirmed."
        if not ctx.triggered[0]["value"]:
            return no_update, no_update
        return _remove_position_logic(
            index=triggered["index"],
            version=version,
            state=app.program_state,
        )

    @app.callback(
        Output(BOOK_VERSION_STORE, "data", allow_duplicate=True),
        Output(MUTATION_STATUS, "children", allow_duplicate=True),
        Input("underlying-qty", "value"),
        State(BOOK_VERSION_STORE, "data"),
        prevent_initial_call=True,
    )
    def _set_underlying_quantity(
        value: float | None,
        version: int,
    ) -> tuple[Any, Component]:
        return _set_underlying_quantity_logic(
            value=value,
            version=version,
            state=app.program_state,
        )

    @app.callback(
        Output("import-source-picker", "value"),
        Output("import-upload", "contents"),
        Output("import-upload", "filename"),
        Output(IMPORT_SELECTED, "children"),
        Output("import-pending-path", "data", allow_duplicate=True),
        Output("import-confirm-row", "hidden", allow_duplicate=True),
        Input("import-source-picker", "value"),
        Input("import-upload", "filename"),
        # Until this lands the browser may still hold both choices, and Dash
        # holds a callback back for a pending input, not a pending state, so
        # a quick click would import the earlier one (#501).
        running=[
            (Output("import-submit", "disabled"), True, False),
            (Output("import-confirm-submit", "disabled"), True, False),
        ],
        prevent_initial_call=True,
    )
    def _choose_source(
        picked: str | None,
        filename: str | None,
    ) -> tuple[Any, Any, Any, Any, Any, Any]:
        chose_upload = ctx.triggered_id == "import-upload"
        controls = _choose_logic(
            chose_upload=chose_upload,
            picked=picked,
            filename=filename,
        )
        # A new choice withdraws an offer to confirm the one before it.
        chosen = filename if chose_upload else picked
        pending: Any = None if chosen else no_update
        hidden: Any = True if chosen else no_update
        return (*controls, pending, hidden)

    @app.callback(
        Output(BOOK_VERSION_STORE, "data", allow_duplicate=True),
        Output(IMPORT_STATUS, "children", allow_duplicate=True),
        Output("import-pending-path", "data"),
        Output("import-confirm-row", "hidden"),
        Output("import-source-picker", "value", allow_duplicate=True),
        Output("import-upload", "contents", allow_duplicate=True),
        Output("import-upload", "filename", allow_duplicate=True),
        Input("import-submit", "n_clicks"),
        Input("import-confirm-submit", "n_clicks"),
        State("import-source-picker", "value"),
        State("import-upload", "contents"),
        State("import-upload", "filename"),
        State("import-pending-path", "data"),
        State(BOOK_VERSION_STORE, "data"),
        prevent_initial_call=True,
    )
    def _import(  # pylint: disable=too-many-arguments
        _submit_clicks: int | None,
        _confirm_clicks: int | None,
        source_path: str | None,
        upload_contents: str | None,
        upload_filename: str | None,
        pending_source: _ImportSource | None,
        version: int,
    ) -> tuple[Any, ...]:
        confirm = ctx.triggered_id == "import-confirm-submit"
        outcome = _import_logic(
            confirm=confirm,
            source_path=source_path,
            upload_contents=upload_contents,
            upload_filename=upload_filename,
            pending_source=pending_source,
            version=version,
            state=app.program_state,
        )
        # The book was replaced: nothing is pending any more, and a label
        # left behind would name a file that no longer is.
        cleared = no_update if outcome[0] is no_update else None
        return (*outcome, cleared, cleared, cleared)

    @app.callback(
        Output("export-download", "data"),
        Output(IMPORT_STATUS, "children", allow_duplicate=True),
        Input("export-submit", "n_clicks"),
        State("export-format", "value"),
        prevent_initial_call=True,
    )
    def _export(_n_clicks: int, export_format: str) -> tuple[Any, Component]:
        return _export_logic(
            state=app.program_state,
            export_format=export_format,
        )

    @app.callback(
        Output("position-table", "children"),
        Input(BOOK_VERSION_STORE, "data"),
    )
    def _render_position_table(_version: int) -> Component:
        return _guarded_position_table(app.program_state)

    @app.callback(
        Output("net-delta-readout", "children"),
        Input(BOOK_VERSION_STORE, "data"),
    )
    def _render_net_delta(_version: int) -> Component:
        portfolio = app.program_state.portfolio
        return _safe_render(
            lambda: _net_delta_readout(portfolio=portfolio),
        )

    @app.callback(
        Output("book-total-underlying-value", "children"),
        Input(BOOK_VERSION_STORE, "data"),
    )
    def _render_total_underlying_value(_version: int) -> Component:
        portfolio = app.program_state.portfolio
        return _safe_render(
            lambda: _total_underlying_value_readout(portfolio),
        )
