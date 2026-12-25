"""Tests for the real /design page: gate, editor, and guarded import/export.

Two tiers. Most tests call the module-level ``_..._logic`` functions
directly — no server or browser needed, since ``design.py`` routes every
mutating callback's real behaviour through one of those, keeping the
``@app.callback``-decorated wrapper a thin ``dash.ctx`` reader (see that
module's docstring). Only what genuinely needs a browser — the native
confirm-dialog gate, and a full client-side render — uses the
``werkzeug.serving.make_server`` + Playwright pattern from
``conftest.py``/``test_monitor.py``, via a function-scoped fixture (unlike
``test_monitor.py``'s module-scoped one: `/design`'s callbacks mutate, so
sharing a book across tests in this module would leak state between them).
"""

from __future__ import annotations

import base64
import contextlib
import json
import threading
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from dash import dcc, html, no_update
from dash.development.base_component import Component
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from werkzeug.serving import make_server

from deltadewa import __version__
from deltadewa.analysis.base import PortfolioAnalyzer
from deltadewa.analysis.candidate import CandidateMetrics
from deltadewa.analysis.convexity_band import (
    ConvexityGrade,
    ConvexityGrading,
)
from deltadewa.analysis.crash_repricing import (
    CrashShock,
    crash_hedge_value,
    hedge_value,
)
from deltadewa.analysis.hedge_triggers import (
    DELTA_TRIGGER_LABEL,
    HedgeTriggerReason,
    HedgeTriggerResult,
    HedgeTriggerSet,
    TriggerStatus,
)
from deltadewa.analysis.market_environment import (
    DataQuality,
    HedgeCostVerdict,
    MarketEnvironment,
    TermShape,
    VixBand,
)
from deltadewa.analysis.monetization import build_monetization_plan
from deltadewa.analysis.position_aging import (
    BUCKET_ORDER,
    ExpiryBucketLabel,
    ExpiryCalendarEntry,
    ExpiryWindows,
    SignedTotals,
    expiry_windows,
)
from deltadewa.analysis.queue_items import ActionQueue
from deltadewa.analysis.roll_planner import RollAction, build_roll_plan
from deltadewa.analysis.roll_status import evaluate_roll_status
from deltadewa.analysis.sizing import size_hedge
from deltadewa.analysis.strike_ladder import GridCell
from deltadewa.app.compliance import (
    compliance_sections_at_ips_anchor,
    compliance_strip,
)
from deltadewa.app.factory import ProgramDashApp, create_app
from deltadewa.app.pages import design
from deltadewa.app.pages.design.planning import compliance as compliance_panel
from deltadewa.app.pages.design.planning import (
    hedge_triggers as hedge_triggers_panel,
)
from deltadewa.app.pages.design.planning import ladder_composer
from deltadewa.app.pages.design.planning.market_env import (
    _forward_variance_row,
)
from deltadewa.app.queue_block import build_queue
from deltadewa.constants import (
    MEAN_DAYS_PER_MONTH,
    ExerciseStyle,
    OptionType,
)
from deltadewa.formatters.values import (
    format_band_edge,
    format_date,
    format_day_range,
    format_days,
    format_money,
)
from deltadewa.marketdata import StaticProvider
from deltadewa.persistence import PortfolioSerializer
from deltadewa.portfolio.book_record import BookRecord, LegRecord
from deltadewa.reporting.program_report import build_ips_compliance
from deltadewa.state import ProgramState
from tests.clock_helpers import days_from_today
from tests.queue_helpers import NO_QUEUE
from tests.state_helpers import FlatFeedState

from .conftest import open_sections, wait_until_usable

if TYPE_CHECKING:
    from collections.abc import Iterator

    from playwright.sync_api import Page, Route

    from deltadewa.ips_config import IpsConfig
    from deltadewa.portfolio.core import OptionPortfolio

_PAGE_LOAD_TIMEOUT_MS = 10_000
_EXAMPLE_IPS_YAML = (
    Path(__file__).parent.parent.parent / "config" / "ips.example.yaml"
)  # #245: real config/ips.yaml is gitignored; use the tracked example.
# Seeded off the program clock, not pinned: a fixed literal drifts into
# the past under the clock-shift probe and expires the book (#365 rejects
# an add_position() whose maturity is at/before valuation_date).
_MATURITY = days_from_today(365)
_MATURITY_STR = _MATURITY.strftime("%Y-%m-%d")


def _app_with_ips(tmp_path: Path) -> ProgramDashApp:
    """Boot a /design app against a real IPS config."""
    state = FlatFeedState.load(
        tmp_path,
        ips_path=_EXAMPLE_IPS_YAML,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    market_data = StaticProvider(spot_prices={"SPX": 5000.0}, vix=18.0)
    return create_app(
        state=state,
        market_data=market_data,
        ips_config=state.ips_config,
    )


def _app_without_ips(tmp_path: Path) -> ProgramDashApp:
    """Boot a /design app whose IPS path deliberately doesn't resolve."""
    state = FlatFeedState.load(
        tmp_path,
        ips_path=tmp_path / "does-not-exist-ips.yaml",
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    market_data = StaticProvider(spot_prices={"SPX": 5000.0}, vix=18.0)
    return create_app(state=state, market_data=market_data)


def _find_component(node: object, component_id: str) -> Component | None:
    """Recursively find a Dash component by *component_id* in a layout tree."""
    if isinstance(node, Component):
        if getattr(node, "id", None) == component_id:
            return node
        return _find_component(getattr(node, "children", None), component_id)
    if isinstance(node, (list, tuple)):
        for child in node:
            found = _find_component(child, component_id)
            if found is not None:
                return found
    return None


def _find_by_class(node: object, class_name: str) -> Component | None:
    """Recursively find the first component whose ``className`` matches."""
    if isinstance(node, Component):
        if getattr(node, "className", None) == class_name:
            return node
        return _find_by_class(getattr(node, "children", None), class_name)
    if isinstance(node, (list, tuple)):
        for child in node:
            found = _find_by_class(child, class_name)
            if found is not None:
                return found
    return None


def _find_all_by_class(node: object, class_name: str) -> list[Component]:
    """Recursively find every component whose ``className`` matches."""
    found: list[Component] = []
    if isinstance(node, Component):
        if getattr(node, "className", None) == class_name:
            found.append(node)
        found.extend(
            _find_all_by_class(getattr(node, "children", None), class_name),
        )
    elif isinstance(node, (list, tuple)):
        for child in node:
            found.extend(_find_all_by_class(child, class_name))
    return found


def _collect_text(node: object) -> str:
    """Recursively concatenate every string leaf under a component tree.

    Used to assert on a PLANNING panel's rendered content without pinning
    to exact markup — a rung's unsolvable reason, a trigger's reason
    string, or a formatted dollar figure just has to appear *somewhere*
    under the returned component.
    """
    if isinstance(node, str):
        return node
    if isinstance(node, Component):
        return _collect_text(getattr(node, "children", None))
    if isinstance(node, (list, tuple)):
        return " ".join(_collect_text(child) for child in node)
    return ""


def _ladder_row_texts(panel: Component) -> list[list[str]]:
    """Every ``<Tr>`` in the ladder's ``<Tbody>``, as a list of cell strings.

    Used only to confirm *rendered row order* — per-column sort
    correctness itself is pinned directly on ``_sort_rungs`` in
    :class:`TestLadderSortCorrectness`, not by re-deriving it from
    formatted table text here.
    """
    table = _find_by_class(panel, "planning-table")
    assert table is not None
    tbody = next(
        child for child in table.children if isinstance(child, html.Tbody)
    )
    return [
        [_collect_text(cell) for cell in row.children] for row in tbody.children
    ]


def _unwrap_graph(component: Component) -> dcc.Graph:
    """Return *component* itself, or the first ``dcc.Graph`` beneath it.

    #329: the pnl/value heatmap panels now wrap their ``dcc.Graph`` in an
    ``html.Div`` alongside a plain-language baseline note, while every
    other metric still returns the bare ``Graph`` — this normalises both
    shapes for tests that only care about the figure.
    """
    if isinstance(component, dcc.Graph):
        return component
    children = getattr(component, "children", None)
    if isinstance(children, (list, tuple)):
        for child in children:
            if isinstance(child, dcc.Graph):
                return child
    msg = f"No dcc.Graph found under {component!r}"
    raise AssertionError(msg)


def _write_other_export(tmp_path: Path) -> Path:
    """Write a standalone book export, independent of any ProgramState."""
    record = BookRecord(
        symbol="OTHER",
        legs=(
            LegRecord(
                position_id="other-lot",
                option_type=OptionType.CALL,
                strike_price=190.0,
                maturity_date=_MATURITY,
                quantity=3,
                contract_size=100,
                exercise_style=ExerciseStyle.EUROPEAN,
            ),
        ),
    )
    serializer = PortfolioSerializer(export_dir=tmp_path)
    return serializer.export_to_json(record, filename="import_me.json")


def _raise_mid_write(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("simulated crash mid-write")


def _force_dirty_via_failed_autosave(
    state: ProgramState,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Make one mutation's autosave fail, leaving ``state.dirty`` True.

    Mirrors ``tests/test_state.py``'s identically-named helper — the
    dirty-over-import refusal path is otherwise unreachable in normal
    operation (every mutator autosaves itself immediately), so this is
    how that branch is actually exercised.
    """
    with monkeypatch.context() as patch:
        patch.setattr("deltadewa.persistence.json.dump", _raise_mid_write)
        with pytest.raises(RuntimeError, match="simulated crash"):
            state.add_position(
                strike_price=100.0,
                maturity_date=_MATURITY,
                quantity=1,
                option_type=OptionType.PUT,
            )


class TestPageGate:
    """Page-level IPS gate: the whole page, editor included."""

    def test_render_with_no_ips_shows_gate_only(self, tmp_path: Path) -> None:
        app = _app_without_ips(tmp_path)

        layout = design.render(app)

        assert _find_component(layout, "add-submit") is None
        assert _find_component(layout, "position-table") is None
        assert _find_component(layout, "book-version") is None
        assert "no ips policy" in str(layout).lower()

    def test_register_callbacks_with_no_ips_wires_nothing(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_without_ips(tmp_path)

        assert not any("book-version" in key for key in app.callback_map)


class TestMutationsPersist:
    """Unlike /monitor's dials, /design's mutators are supposed to persist."""

    def test_add_position_persists(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state

        version, _status, *_rest = design._add_position_logic(
            strike=100.0,
            maturity=_MATURITY_STR,
            quantity=5,
            option_type=OptionType.CALL.value,
            exercise_style=ExerciseStyle.EUROPEAN.value,
            entry_premium=50.0,
            fees=0.0,
            trade_date=None,
            structure_id=None,
            version=0,
            state=state,
        )

        assert version == 1
        assert state.dirty is False
        reloaded = FlatFeedState.load(
            tmp_path,
            ips_path=_EXAMPLE_IPS_YAML,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )
        assert len(reloaded.portfolio.positions) == 1
        assert reloaded.portfolio.positions[0].quantity == 5

    def test_remove_position_persists(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.add_position(
            strike_price=100.0,
            maturity_date=_MATURITY,
            quantity=1,
            option_type=OptionType.CALL,
        )

        version, _status = design._remove_position_logic(
            index=0,
            version=0,
            state=state,
        )

        assert version == 1
        assert state.portfolio.positions == []
        assert state.dirty is False

    def test_set_underlying_quantity_persists(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state

        version, _status = design._set_underlying_quantity_logic(
            value=500.0,
            version=0,
            state=state,
        )

        assert version == 1
        assert state.portfolio.underlying_quantity == pytest.approx(500.0)
        assert state.dirty is False


class TestExerciseStyleDefault:
    """C2: the add-form's exercise style always sources from the IPS."""

    def test_new_position_carries_ips_exercise_style(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        assert state.ips_config is not None
        ips_style = state.ips_config.pricing.exercise_style

        design._add_position_logic(
            strike=100.0,
            maturity=_MATURITY_STR,
            quantity=1,
            option_type=OptionType.PUT.value,
            exercise_style=ips_style.value,
            entry_premium=50.0,
            fees=0.0,
            trade_date=None,
            structure_id=None,
            version=0,
            state=state,
        )

        assert state.portfolio.positions[-1].exercise_style == ips_style


class TestGuardMechanism:
    """A refused mutation never bumps book-version; a successful one does."""

    def test_successful_add_bumps_book_version(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)

        version, *_rest = design._add_position_logic(
            strike=100.0,
            maturity=_MATURITY_STR,
            quantity=1,
            option_type=OptionType.CALL.value,
            exercise_style=ExerciseStyle.EUROPEAN.value,
            entry_premium=50.0,
            fees=0.0,
            trade_date=None,
            structure_id=None,
            version=7,
            state=app.program_state,
        )

        assert version == 8

    def test_forced_failure_does_not_bump_book_version(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        monkeypatch.setattr(state, "open_position", _raise_mid_write)

        version, status, *_rest = design._add_position_logic(
            strike=100.0,
            maturity=_MATURITY_STR,
            quantity=1,
            option_type=OptionType.CALL.value,
            exercise_style=ExerciseStyle.EUROPEAN.value,
            entry_premium=50.0,
            fees=0.0,
            trade_date=None,
            structure_id=None,
            version=7,
            state=state,
        )

        assert version is no_update
        assert "went wrong" in status.children
        assert state.portfolio.positions == []


class TestAddWhoseFormCannotBeRebuilt:
    """The lot is recorded; a failed rebuild must not strand the form."""

    def test_the_add_still_reports_and_the_form_reopens(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state

        def _broken(_style: str) -> object:
            raise RuntimeError("cannot build the fields")

        monkeypatch.setattr(
            "deltadewa.app.pages.design.book._add_form_fields", _broken
        )

        version, status, fields, form_disabled = design._add_position_logic(
            strike=100.0,
            maturity=_MATURITY_STR,
            quantity=5,
            option_type=OptionType.CALL.value,
            exercise_style=ExerciseStyle.EUROPEAN.value,
            entry_premium=50.0,
            fees=0.0,
            trade_date=None,
            structure_id=None,
            version=7,
            state=state,
        )

        assert version == 8
        assert status.children == "Added."
        assert fields is no_update
        assert form_disabled is False
        assert len(state.portfolio.positions) == 1


class TestAddPositionRejectsExpiredMaturity:
    """#365: the add-form surfaces add_position()'s new expired-maturity
    guard as a status-message error, without clearing the typed fields.
    """

    def test_expired_maturity_produces_an_error_status(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state

        result = design._add_position_logic(
            strike=100.0,
            maturity="2020-01-01",
            quantity=1,
            option_type=OptionType.CALL.value,
            exercise_style=ExerciseStyle.EUROPEAN.value,
            entry_premium=50.0,
            fees=0.0,
            trade_date=None,
            structure_id=None,
            version=0,
            state=state,
        )

        version, status, *_rest = result
        assert version is no_update
        assert "already-expired" in status.children
        assert state.portfolio.positions == []

    def test_expired_maturity_does_not_clear_the_typed_fields(
        self,
        tmp_path: Path,
    ) -> None:
        """The existing no-clear-on-failure UX (_guarded_mutation) holds."""
        app = _app_with_ips(tmp_path)
        state = app.program_state

        result = design._add_position_logic(
            strike=100.0,
            maturity="2020-01-01",
            quantity=1,
            option_type=OptionType.CALL.value,
            exercise_style=ExerciseStyle.EUROPEAN.value,
            entry_premium=50.0,
            fees=0.0,
            trade_date=None,
            structure_id=None,
            version=0,
            state=state,
        )

        _version, _status, *form_fields, form_disabled = result
        assert all(field is no_update for field in form_fields)
        # #387: the form re-opens on failure too, so a typo can be fixed
        # and resubmitted rather than left stuck behind a disabled form.
        assert form_disabled is False


class TestImportRefusal:
    """import over dirty state without confirm is refused."""

    def test_import_over_dirty_state_is_refused(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        _force_dirty_via_failed_autosave(state, monkeypatch)
        assert state.dirty is True

        version, status, pending, hidden = design._import_logic(
            confirm=False,
            source_path=str(tmp_path / "whatever.json"),
            upload_contents=None,
            upload_filename=None,
            pending_source=None,
            version=3,
            state=state,
        )

        assert version is no_update
        assert "confirm" in status.children.lower()
        assert pending == {
            "kind": "path",
            "value": str(tmp_path / "whatever.json"),
        }
        assert hidden is False
        # The one position the forced-failure helper added is still
        # there — the refused import didn't touch the live book.
        assert len(state.portfolio.positions) == 1

    def test_import_with_confirm_succeeds_when_dirty(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        _force_dirty_via_failed_autosave(state, monkeypatch)
        import_source = _write_other_export(tmp_path)

        version, _status, pending, hidden = design._import_logic(
            confirm=True,
            source_path=None,
            upload_contents=None,
            upload_filename=None,
            pending_source={"kind": "path", "value": str(import_source)},
            version=3,
            state=state,
        )

        assert version == 4
        assert pending is None
        assert hidden is True
        assert state.portfolio.symbol == "OTHER"
        assert state.dirty is False


def _as_upload_data_uri(path: Path, *, mime: str = "application/json") -> str:
    """Encode a file's bytes as a ``dcc.Upload``-shaped data URI."""
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


class TestImportSourcesAndExportFormat:
    """#325: the server-side picker, the upload path, and export format."""

    def test_import_from_a_dropdown_selected_path_succeeds(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        import_source = _write_other_export(tmp_path)

        version, status, pending, hidden = design._import_logic(
            confirm=False,
            source_path=str(import_source),
            upload_contents=None,
            upload_filename=None,
            pending_source=None,
            version=3,
            state=state,
        )

        assert version == 4
        assert "imported" in status.children.lower()
        assert pending is None
        assert hidden is True
        assert state.portfolio.symbol == "OTHER"

    def test_import_from_an_uploaded_file_succeeds(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        import_source = _write_other_export(tmp_path)

        version, status, _pending, hidden = design._import_logic(
            confirm=False,
            source_path=None,
            upload_contents=_as_upload_data_uri(import_source),
            upload_filename="import_me.json",
            pending_source=None,
            version=3,
            state=state,
        )

        assert version == 4
        assert "imported" in status.children.lower()
        assert hidden is True
        assert state.portfolio.symbol == "OTHER"

    def test_upload_takes_priority_over_a_dropdown_selection(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        upload_source = _write_other_export(tmp_path)
        # A dropdown selection is also present, but must be ignored — an
        # upload is the more deliberate act.
        stale_path = str(tmp_path / "does-not-exist.json")

        design._import_logic(
            confirm=False,
            source_path=stale_path,
            upload_contents=_as_upload_data_uri(upload_source),
            upload_filename="import_me.json",
            pending_source=None,
            version=3,
            state=state,
        )

        assert state.portfolio.symbol == "OTHER"

    def test_malformed_upload_gets_a_legible_message(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state

        version, status, pending, hidden = design._import_logic(
            confirm=False,
            source_path=None,
            upload_contents="data:application/json;base64,not-valid-base64!!!",
            upload_filename="broken.json",
            pending_source=None,
            version=3,
            state=state,
        )

        assert version is no_update
        assert "could not be read" in status.children.lower()
        # Not the broad_exception_caught fallback — a specific message.
        assert "something went wrong" not in status.children.lower()
        assert pending is no_update
        assert hidden is True

    def test_a_book_missing_a_key_names_it_and_changes_nothing(
        self,
        tmp_path: Path,
    ) -> None:
        """#527: a JSON book from 1.x is refused with the key and the fix."""
        app = _app_with_ips(tmp_path)
        state = app.program_state
        symbol = state.portfolio.symbol
        source = _write_other_export(tmp_path)
        data = json.loads(source.read_text())
        del data["positions"][0]["volatility_override"]
        source.write_text(json.dumps(data))

        version, status, pending, hidden = design._import_logic(
            confirm=False,
            source_path=None,
            upload_contents=_as_upload_data_uri(source),
            upload_filename="old_book.json",
            pending_source=None,
            version=3,
            state=state,
        )

        assert version is no_update
        assert "positions[0].volatility_override" in status.children
        assert "tag v2.0.1" in status.children
        assert "something went wrong" not in status.children.lower()
        assert pending is no_update
        assert hidden is True
        assert state.portfolio.symbol == symbol

    def test_unsupported_upload_extension_gets_a_legible_message(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        contents = "data:text/plain;base64," + base64.b64encode(
            b"not a portfolio",
        ).decode("ascii")

        version, status, _pending, _hidden = design._import_logic(
            confirm=False,
            source_path=None,
            upload_contents=contents,
            upload_filename="notes.txt",
            pending_source=None,
            version=3,
            state=state,
        )

        assert version is no_update
        assert "unsupported file format" in status.children.lower()

    def test_no_source_chosen_prompts_to_choose_a_file(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state

        version, status, pending, hidden = design._import_logic(
            confirm=False,
            source_path=None,
            upload_contents=None,
            upload_filename=None,
            pending_source=None,
            version=3,
            state=state,
        )

        assert version is no_update
        assert "choose a file" in status.children.lower()
        assert pending is no_update
        assert hidden is no_update

    def test_export_format_choice_controls_extension_and_reimports(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        _add_starter_position(state)

        for export_format in ("json", "yaml"):
            download, status = design._export_logic(
                state=state,
                export_format=export_format,
            )

            assert download["filename"].endswith(f".{export_format}")
            assert "exported" in status.children.lower()
            exported_path = state.state_path.parent / download["filename"]
            reimported = PortfolioSerializer(
                export_dir=tmp_path,
            ).import_portfolio(exported_path)
            assert reimported["record"] == state.record


class TestBasisChip:
    """Main plan mechanism 3: one basis chip, shared by /monitor and design."""

    def test_chip_appears_on_every_planning_panel(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        app.program_state.set_underlying_quantity(1_000.0)

        text = str(design.render(app))

        # Zone header + sizing + strike candidates + ladder composer (8d) +
        # roll plan + roll status + monetization.
        assert text.count(design._BASIS_CRASH_SKEW) == 6


class TestSizingLadderMaturityDefaults:
    """#316: the maturity dials teach the IPS's own tenor, not 0.5y."""

    def test_an_unstated_rung_maturity_comes_from_the_ips_entry_tenor(
        self,
        tmp_path: Path,
    ) -> None:
        """#316: never a hardcoded tenor."""
        app = _app_with_ips(tmp_path)
        ips_config = app.ips_config
        assert ips_config is not None
        tenor = ips_config.maturity_selection.entry_tenor_years

        ladder, error = ladder_composer._parse_rungs(
            "20",
            default_tenor=tenor,
        )

        assert error is None
        assert ladder is not None
        assert ladder.rungs[0].maturity_years == pytest.approx(tenor)
        assert tenor != pytest.approx(0.5)

    def test_ladder_maturities_default_comes_from_the_ips_range(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        ips_config = app.ips_config
        assert ips_config is not None
        selection = ips_config.maturity_selection

        layout = design.render(app)

        dial = _find_component(layout, "ladder-maturities-years")
        assert dial is not None
        assert dial.value == design._ladder_maturities_text(selection)
        assert dial.value != "0.25, 0.5, 1.0"


class TestShapeNotice:
    """#261: the shape guard, restored — quiet unless the book is off-shape."""

    def test_conforming_book_is_quiet_on_initial_render(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        app.program_state.set_underlying_quantity(1_000.0)
        _add_starter_position(app.program_state)

        layout = design.render(app)

        notice = _find_component(layout, "shape-notice")
        assert notice is not None
        assert notice.children is None

    def test_empty_book_is_quiet_on_initial_render(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)

        layout = design.render(app)

        notice = _find_component(layout, "shape-notice")
        assert notice is not None
        assert notice.children is None

    def test_non_conforming_book_shows_the_notice_on_initial_render(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        # A long put with no underlying set — non-conforming.
        _add_starter_position(app.program_state)

        layout = design.render(app)

        notice = _find_component(layout, "shape-notice")
        assert notice is not None
        assert "No underlying position to protect" in _collect_text(notice)

    def test_book_version_callback_is_wired(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)

        assert any("shape-notice" in key for key in app.callback_map)


def _sized(
    portfolio: OptionPortfolio,
    ips_config: IpsConfig,
    rungs: str,
) -> Component:
    """Render the ladder composer for *rungs*; one rung is a sized candidate."""
    return ladder_composer._render_composer_logic(
        portfolio=portfolio,
        ips_config=ips_config,
        rungs_raw=rungs,
    )


class TestOneRungSizesACandidate:
    """#440: what the Sizing workbench answered, the composer answers."""

    @staticmethod
    def _sizing_app(tmp_path: Path) -> tuple[ProgramState, IpsConfig]:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.set_underlying_quantity(1_000.0)
        ips_config = state.ips_config
        assert ips_config is not None
        return state, ips_config

    def test_recomputes_on_input_change(self, tmp_path: Path) -> None:
        state, ips = self._sizing_app(tmp_path)

        narrow = _sized(state.portfolio, ips, "5@0.5")
        wide = _sized(state.portfolio, ips, "30@0.5")

        assert _collect_text(narrow) != _collect_text(wide)

    def test_a_blank_input_shows_no_zeros(self, tmp_path: Path) -> None:
        state, ips = self._sizing_app(tmp_path)

        text = _collect_text(_sized(state.portfolio, ips, ""))

        assert "No rungs yet." in text
        assert "contracts needed" not in text
        assert "$0" not in text

    def test_no_underlying_position_shows_engine_message_not_traceback(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        ips_config = app.program_state.ips_config
        assert ips_config is not None

        panel = _sized(app.program_state.portfolio, ips_config, "20@0.5")

        text = _collect_text(panel).lower()
        assert "underlying position" in text
        assert "traceback" not in text

    def test_matches_size_hedge_on_a_fixture(self, tmp_path: Path) -> None:
        state, ips = self._sizing_app(tmp_path)
        expected = size_hedge(
            state.portfolio,
            ips,
            candidate_pct_otm=20.0,
            candidate_maturity_years=0.5,
        )

        text = _collect_text(_sized(state.portfolio, ips, "20@0.5"))

        assert f"{expected.contracts_needed:,} contracts needed" in text
        assert f"max affordable {expected.max_affordable_contracts:,}" in text
        assert format_money(expected.carry_headroom, signed=True) in text
        assert format_money(expected.per_contract_payoff, places=2) in text
        assert format_money(expected.per_contract_carry, places=2) in text
        assert "beta-adjusted notional" in text

    def test_intrinsic_floor_shown_when_the_ips_opts_in(
        self,
        tmp_path: Path,
    ) -> None:
        """#273: ``convexity.crash_floor_reported`` true surfaces the floor."""
        state, ips = self._sizing_app(tmp_path)
        assert ips.convexity.crash_floor_reported is True
        expected = size_hedge(
            state.portfolio,
            ips,
            candidate_pct_otm=20.0,
            candidate_maturity_years=0.5,
        )

        text = _collect_text(_sized(state.portfolio, ips, "20@0.5"))

        assert "Intrinsic floor / contract" in text
        assert (
            format_money(expected.per_contract_intrinsic_floor, places=2)
            in text
        )

    def test_intrinsic_floor_hidden_when_the_ips_opts_out(
        self,
        tmp_path: Path,
    ) -> None:
        """#273: setting the key false must actually hide the floor."""
        state, ips = self._sizing_app(tmp_path)
        opted_out = replace(
            ips,
            convexity=replace(ips.convexity, crash_floor_reported=False),
        )
        expected = size_hedge(
            state.portfolio,
            opted_out,
            candidate_pct_otm=20.0,
            candidate_maturity_years=0.5,
        )

        text = _collect_text(_sized(state.portfolio, opted_out, "20@0.5"))

        assert "Intrinsic floor" not in text
        # Only the floor goes: the rest of the candidate still renders.
        assert f"{expected.contracts_needed:,} contracts needed" in text
        assert format_money(expected.per_contract_payoff, places=2) in text


class TestCandidateGridPanelContract:
    """#410: the panel is a candidate browser -- its name and ids are pinned.

    ``ladder-target-deltas``, ``plan-ladder-panel`` and ``ladder-sort-state``
    had no test naming them (a one-sided rename would only have surfaced in
    a live app). The anchor id deliberately did *not* follow the title.
    """

    def test_layout_carries_the_pinned_ids_and_new_title(
        self,
        tmp_path: Path,
    ) -> None:
        from deltadewa.app.pages.design.planning import ladder

        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.set_underlying_quantity(1_000.0)
        ips_config = state.ips_config
        assert ips_config is not None

        layout = ladder.layout(
            portfolio=state.portfolio,
            ips_config=ips_config,
            basis_crash_skew="basis: test",
        )

        for component_id in (
            "ladder-target-deltas",
            "ladder-maturities-years",
            "plan-ladder-panel",
            "ladder-sort-state",
            "section-strike-ladder",
        ):
            assert _find_component(layout, component_id) is not None, (
                component_id
            )
        heading = _find_component(layout, "section-strike-ladder")
        assert heading is not None
        assert "Strike candidates" in _collect_text(heading)
        assert "Strike ladder" not in _collect_text(heading)

    def test_table_says_its_figures_are_for_the_strike_alone(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.set_underlying_quantity(1_000.0)
        ips_config = state.ips_config
        assert ips_config is not None

        panel = design._render_ladder_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            target_deltas_raw="0.10",
            maturities_years_raw="0.5",
        )

        text = _collect_text(panel)
        assert "bought alone" in text
        for label in (
            "Contracts (alone)",
            "Convexity (alone)",
            "Budget + band (alone)",
        ):
            assert label in text


class TestCandidateGridPanel:
    """Ladder: unsolvable rungs shown explicitly, reacts to input.

    Not "Mi5" — that finding ID already belongs to the unrelated
    ``include_underlying`` scalar/vectorized default (M1.3/M1.4). The
    unsolvable-rungs gap is M1.4's strike-ladder bullet's third clause,
    which was never given its own number in the finding index.
    """

    def test_unsolvable_rung_reason_is_shown(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.set_underlying_quantity(1_000.0)
        ips_config = state.ips_config
        assert ips_config is not None

        panel = design._render_ladder_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            target_deltas_raw="0.10, 0.60",
            maturities_years_raw="0.5",
        )

        text = _collect_text(panel).lower()
        assert "unsolvable" in text
        assert "0.60" in text
        assert "outside the solvable" in text

    def test_malformed_dial_text_shows_incomplete_message(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.set_underlying_quantity(1_000.0)
        ips_config = state.ips_config
        assert ips_config is not None

        panel = design._render_ladder_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            target_deltas_raw="abc",
            maturities_years_raw="0.5",
        )

        assert "comma-separated" in _collect_text(panel).lower()

    def test_recomputes_on_input_change(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.set_underlying_quantity(1_000.0)
        ips_config = state.ips_config
        assert ips_config is not None

        narrow = design._render_ladder_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            target_deltas_raw="0.05",
            maturities_years_raw="0.25",
        )
        wide = design._render_ladder_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            target_deltas_raw="0.10, 0.20",
            maturities_years_raw="0.5, 1.0",
        )

        assert _collect_text(narrow) != _collect_text(wide)


class TestLadderPanelThreeDeadEnds:
    """#326: INPUT, BLOCKED and EMPTY are three distinct notices, never
    the same grey ``.plain-language`` paragraph the panel reported as
    indistinguishable from "still to build".
    """

    def test_unparseable_dials_render_the_input_kind(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.set_underlying_quantity(1_000.0)
        ips_config = state.ips_config
        assert ips_config is not None

        panel = design._render_ladder_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            target_deltas_raw="abc",
            maturities_years_raw="0.5",
        )

        assert getattr(panel, "className", None) == (
            "panel-notice panel-notice--input"
        )

    def test_no_underlying_position_renders_the_blocked_kind_with_hint(
        self,
        tmp_path: Path,
    ) -> None:
        """A fresh book (underlying_quantity == 0) hits
        build_candidate_grid's structural ValueError -- BLOCKED, with the
        BOOK-zone remediation pointer as the detail line.
        """
        app = _app_with_ips(tmp_path)
        ips_config = app.program_state.ips_config
        assert ips_config is not None

        panel = design._render_ladder_panel_logic(
            portfolio=app.program_state.portfolio,
            ips_config=ips_config,
            target_deltas_raw="0.10",
            maturities_years_raw="0.5",
        )

        assert getattr(panel, "className", None) == (
            "panel-notice panel-notice--blocked"
        )
        text = _collect_text(panel).lower()
        assert "book zone" in text

    def test_every_rung_unsolvable_renders_the_empty_kind_no_table(
        self,
        tmp_path: Path,
    ) -> None:
        """Every cell fails to solve (delta >= 0.5 is off the solver
        bracket) -- EMPTY, and no <table> at all, not just an
        "Unsolvable" heading with nothing above it.
        """
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.set_underlying_quantity(1_000.0)
        ips_config = state.ips_config
        assert ips_config is not None

        panel = design._render_ladder_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            target_deltas_raw="0.60, 0.70",
            maturities_years_raw="1.0",
        )

        assert getattr(panel, "className", None) == (
            "panel-notice panel-notice--empty"
        )
        assert "Table(" not in repr(panel)
        text = _collect_text(panel).lower()
        assert "no rung solves" in text
        assert "outside the solvable" in text

    def test_partial_solve_keeps_the_table_not_a_notice(
        self,
        tmp_path: Path,
    ) -> None:
        """A mix of solvable and unsolvable rungs is a partial answer,
        not an empty one -- the table renders, unflagged.
        """
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.set_underlying_quantity(1_000.0)
        ips_config = state.ips_config
        assert ips_config is not None

        panel = design._render_ladder_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            target_deltas_raw="0.10, 0.60",
            maturities_years_raw="0.5",
        )

        assert getattr(panel, "className", None) != (
            "panel-notice panel-notice--empty"
        )
        assert "Table(" in repr(panel)
        assert "Unsolvable" in _collect_text(panel)


def _rung(  # pylint: disable=too-many-arguments
    *,
    target_delta: float = 0.10,
    maturity_years: float = 0.5,
    strike: float = 4500.0,
    pct_otm: float = 10.0,
    put_delta: float = -0.10,
    premium: float = 100.0,
    per_contract_payoff: float = 500.0,
    contracts_needed: int = 10,
    achieved_convexity_pct: float = 4.0,
    meets_target_within_budget: bool = True,
) -> GridCell:
    """Build one ``GridCell`` directly, bypassing the pricing engine.

    #358's sort correctness is a pure function of these field values, not
    of any real crash/candidate pricing — every field the sort touches
    is set explicitly here so a test can craft exact ties, negative
    values (``put_delta``), and orderings a real solve would be slow and
    fragile to engineer.
    """
    metrics = CandidateMetrics(
        strike=strike,
        pct_otm=pct_otm,
        put_delta=put_delta,
        premium=premium,
        per_contract_payoff=per_contract_payoff,
        per_contract_intrinsic_floor=0.0,
        per_contract_carry=0.0,
        per_contract_convexity_pct=0.0,
    )
    return GridCell(
        target_delta=target_delta,
        maturity_years=maturity_years,
        metrics=metrics,
        portfolio_beta=1.0,
        beta_adjusted_notional=1_000_000.0,
        required_crash_offset=50_000.0,
        contracts_needed=contracts_needed,
        implied_annual_carry=1_000.0,
        carry_budget=2_000.0,
        # The cell's "meets target within budget" is derived (#434): it is
        # the carry budget and the convexity band both holding, and the
        # band holds here, so the flag is carried by ``within_budget``.
        within_budget=meets_target_within_budget,
        carry_headroom=1_000.0,
        max_affordable_contracts=20,
        achieved_convexity_pct=achieved_convexity_pct,
        achieved_convexity=ConvexityGrading(
            value_pct=achieved_convexity_pct,
            min_pct=0.0,
            max_pct=100.0,
            shock_pct=-25.0,
            grade=ConvexityGrade.WITHIN,
        ),
    )


class TestLadderSortCorrectness:
    """#358: the strike-ladder table's columns are click-to-sort.

    Every case here goes through :func:`design._sort_rungs` directly —
    the pure function the panel's rendering calls, not the rendered
    HTML — so each assertion is about the *data* ordering the issue
    actually asked for ("sort the data, not the rendered strings"), not
    about incidental markup.
    """

    def test_none_sort_state_returns_the_original_order(self) -> None:
        rungs = [_rung(premium=300.0), _rung(premium=100.0)]

        assert design._sort_rungs(rungs, None) == rungs

    def test_cheapest_by_premium_ascending(self) -> None:
        """The issue's own first example: find the cheapest rung."""
        expensive = _rung(premium=300.0)
        cheap = _rung(premium=50.0)
        mid = _rung(premium=150.0)

        sorted_rungs = design._sort_rungs(
            [expensive, cheap, mid],
            {"column": "premium", "direction": "asc"},
        )

        assert [r.metrics.premium for r in sorted_rungs] == [50.0, 150.0, 300.0]

    def test_highest_achieved_convexity_descending(self) -> None:
        """The issue's own second example: find the highest convexity."""
        low = _rung(achieved_convexity_pct=2.0)
        high = _rung(achieved_convexity_pct=9.0)
        mid = _rung(achieved_convexity_pct=5.0)

        sorted_rungs = design._sort_rungs(
            [low, high, mid],
            {"column": "achieved_convexity", "direction": "desc"},
        )

        assert [r.achieved_convexity_pct for r in sorted_rungs] == [
            9.0,
            5.0,
            2.0,
        ]

    def test_integer_column_sorts_numerically_not_lexicographically(
        self,
    ) -> None:
        """The classic string-sort trap: "10" < "100" < "2" as text.

        ``contracts_needed`` is an int; a sort over its *formatted*
        string ("2" vs "10" vs "100") would put 100 before 2. This
        confirms the numeric value is what's compared.
        """
        two = _rung(contracts_needed=2)
        ten = _rung(contracts_needed=10)
        hundred = _rung(contracts_needed=100)

        sorted_rungs = design._sort_rungs(
            [hundred, two, ten],
            {"column": "contracts", "direction": "asc"},
        )

        assert [r.contracts_needed for r in sorted_rungs] == [2, 10, 100]

    def test_negative_put_delta_sorts_by_signed_value(self) -> None:
        """put_delta is always negative -- -0.15 is *less than* -0.05."""
        shallow = _rung(put_delta=-0.05)
        deep = _rung(put_delta=-0.15)

        sorted_rungs = design._sort_rungs(
            [shallow, deep],
            {"column": "put_delta", "direction": "asc"},
        )

        assert [r.metrics.put_delta for r in sorted_rungs] == [-0.15, -0.05]

    def test_boolean_budget_column_false_sorts_before_true(self) -> None:
        over_budget = _rung(meets_target_within_budget=False)
        within_budget = _rung(meets_target_within_budget=True)

        sorted_rungs = design._sort_rungs(
            [within_budget, over_budget],
            {"column": "budget", "direction": "asc"},
        )

        assert [r.meets_target_within_budget for r in sorted_rungs] == [
            False,
            True,
        ]

    def test_descending_reverses_the_same_column(self) -> None:
        rungs = [
            _rung(premium=50.0),
            _rung(premium=300.0),
            _rung(premium=150.0),
        ]

        sorted_rungs = design._sort_rungs(
            rungs,
            {"column": "premium", "direction": "desc"},
        )

        assert [r.metrics.premium for r in sorted_rungs] == [300.0, 150.0, 50.0]

    def test_ties_keep_their_original_relative_order(self) -> None:
        """Ties are broken deterministically -- Python's sort is stable.

        Two rungs tied on the sort column (premium) must not reorder
        between an identical pair of calls -- distinguished here by
        maturity_years, which is not the sort column.
        """
        first = _rung(premium=100.0, maturity_years=0.25)
        second = _rung(premium=100.0, maturity_years=1.0)

        sorted_once = design._sort_rungs(
            [first, second],
            {"column": "premium", "direction": "asc"},
        )
        sorted_again = design._sort_rungs(
            [first, second],
            {"column": "premium", "direction": "asc"},
        )

        assert [r.maturity_years for r in sorted_once] == [0.25, 1.0]
        assert sorted_once == sorted_again

    def test_unknown_column_degrades_to_the_original_order(self) -> None:
        """A schema drift (a renamed column) must not raise mid-render."""
        rungs = [_rung(premium=300.0), _rung(premium=100.0)]

        sorted_rungs = design._sort_rungs(
            rungs,
            {"column": "not-a-real-column", "direction": "asc"},
        )

        assert sorted_rungs == rungs


class TestLadderSortToggle:
    """#358: clicking a header toggles that column's sort direction."""

    def test_a_new_column_starts_ascending(self) -> None:
        next_state = design._toggle_sort_state(None, "premium")

        assert next_state == {"column": "premium", "direction": "asc"}

    def test_clicking_the_same_column_again_flips_to_descending(self) -> None:
        first_click = design._toggle_sort_state(None, "premium")

        second_click = design._toggle_sort_state(first_click, "premium")

        assert second_click == {"column": "premium", "direction": "desc"}

    def test_a_third_click_flips_back_to_ascending(self) -> None:
        state = design._toggle_sort_state(None, "premium")
        state = design._toggle_sort_state(state, "premium")

        state = design._toggle_sort_state(state, "premium")

        assert state == {"column": "premium", "direction": "asc"}

    def test_clicking_a_different_column_resets_to_ascending(self) -> None:
        """Switching columns doesn't carry the old column's direction."""
        # A premium sort already toggled to descending -- constructed
        # directly rather than via another _toggle_sort_state call,
        # since clicking "premium" again would itself flip it back.
        premium_desc = {"column": "premium", "direction": "desc"}

        switched = design._toggle_sort_state(premium_desc, "achieved_convexity")

        assert switched == {
            "column": "achieved_convexity",
            "direction": "asc",
        }


class TestLadderSortRendering:
    """#358, end to end: a real (engine-priced) ladder, sorted by dial."""

    def test_every_column_header_is_a_pattern_matched_sort_button(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.set_underlying_quantity(1_000.0)
        ips_config = state.ips_config
        assert ips_config is not None

        panel = design._render_ladder_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            target_deltas_raw="0.10",
            maturities_years_raw="0.5",
        )

        buttons = _find_all_by_class(panel, "sort-header")
        assert len(buttons) == 10  # one per column, per the issue's list
        ids = {button.id["column"] for button in buttons}
        assert ids == {
            "delta",
            "maturity",
            "strike",
            "pct_otm",
            "put_delta",
            "premium",
            "crash_payoff",
            "contracts",
            "achieved_convexity",
            "budget",
        }

    def test_sort_state_reorders_the_real_rendered_table(
        self,
        tmp_path: Path,
    ) -> None:
        """Maturities requested out of order render out of order — until
        a sort_state is applied, at which point the *real*, engine-priced
        table reorders to match it. Proves the wiring end to end, not
        just ``_sort_rungs`` in isolation.
        """
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.set_underlying_quantity(1_000.0)
        ips_config = state.ips_config
        assert ips_config is not None

        unsorted_panel = design._render_ladder_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            target_deltas_raw="0.10",
            maturities_years_raw="1.0, 0.25, 0.5",
        )
        # Column 1 is Maturity ("Xy" text); confirm the natural
        # (delta-major, request order) order is indeed out of sequence
        # before asserting the sort actually changed anything.
        unsorted_maturities = [
            row[1] for row in _ladder_row_texts(unsorted_panel)
        ]
        assert unsorted_maturities == ["1.00", "0.25", "0.50"]
        # The cell is a bare number: its header says the unit.
        assert "Maturity, years" in _collect_text(unsorted_panel)

        sorted_panel = design._render_ladder_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            target_deltas_raw="0.10",
            maturities_years_raw="1.0, 0.25, 0.5",
            sort_state={"column": "maturity", "direction": "asc"},
        )
        sorted_maturities = [row[1] for row in _ladder_row_texts(sorted_panel)]

        assert sorted_maturities == ["0.25", "0.50", "1.00"]


class TestRollStatusTable:
    """Roll status: all three per-trigger reasons (G3), not the summary.

    The evidence table, distinct from the roll *plan* panel above it
    (see :class:`TestRollPlanPanel`).
    """

    def test_the_legs_own_trigger_reasons_appear(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.add_position(
            strike_price=4500.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=180),
            quantity=10,
            option_type=OptionType.PUT,
        )
        ips_config = state.ips_config
        assert ips_config is not None
        expected = evaluate_roll_status(state.portfolio, ips_config)[0]

        panel = design._render_roll_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            queue=lambda: NO_QUEUE,
        )

        text = _collect_text(panel)
        assert expected.time_trigger.reason in text
        assert expected.rally_trigger.reason in text
        # #583: the book's convexity is checked once, under Compliance, and
        # a cost is the roll plan's to say.
        assert expected.convexity_trigger.reason not in text
        assert "Est. roll-up cost" not in text

    def test_crash_valuation_matches_engine_on_mixed_leg_book(
        self,
        tmp_path: Path,
    ) -> None:
        """Roll's crash basis == crash_hedge_value, to the cent, mixed book.

        test_crash_single_source.py's existing pin
        (``TestPlanningZoneAgreesWithMonitor``) uses a single-leg (all-put)
        book, so a leg-selection bug (e.g. dropping the short call, or
        mangling its sign) would pass unnoticed -- there's nothing else to
        select. This mirrors test_monitor.py's
        test_hedge_value_shocked_matches_crash_hedge_value on a book with
        both a long put and a short call, so that failure mode is actually
        reachable. ``evaluate_roll_status`` is the one PLANNING-zone
        computation that reprices every leg (not just a candidate put) via
        ``crash_convexity_pct``'s ``crash_hedge_value(portfolio,
        shock=shock)`` call with no ``positions=`` override -- so its
        ``crash_convexity_pct`` is inverted back to a dollar figure and
        checked against an independent ``crash_hedge_value`` call.
        """
        app = _app_with_ips(tmp_path)
        state = app.program_state
        # Nonzero book notional: crash_convexity_pct short-circuits to 0.0
        # on an empty book, which would make the inversion below vacuously
        # true.
        state.set_underlying_quantity(1_000.0)
        state.add_position(
            strike_price=4500.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=180),
            quantity=10,
            option_type=OptionType.PUT,
        )
        state.add_position(
            strike_price=5500.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=90),
            quantity=-5,
            option_type=OptionType.CALL,
        )
        ips_config = state.ips_config
        assert ips_config is not None

        # Also exercise the actual PLANNING-zone panel on this book -- this
        # is pinning the zone, not just the bare engine call.
        panel = design._render_roll_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            queue=lambda: NO_QUEUE,
        )
        assert "traceback" not in _collect_text(panel).lower()

        book_notional = abs(
            state.portfolio.underlying_quantity * state.portfolio.spot_price,
        )
        v_today = hedge_value(state.portfolio)
        expected_v_crash = crash_hedge_value(
            state.portfolio,
            shock=CrashShock.from_ips(ips_config.convexity),
        )

        record = evaluate_roll_status(state.portfolio, ips_config)[0]
        implied_v_crash = (
            record.crash_convexity_pct / 100.0 * book_notional + v_today
        )

        assert implied_v_crash == pytest.approx(expected_v_crash, abs=0.01)

    def test_empty_book_shows_no_positions_message(
        self, tmp_path: Path
    ) -> None:
        app = _app_with_ips(tmp_path)
        ips_config = app.program_state.ips_config
        assert ips_config is not None

        panel = design._render_roll_panel_logic(
            portfolio=app.program_state.portfolio,
            ips_config=ips_config,
            queue=lambda: NO_QUEUE,
        )

        assert "no positions in the book yet" in _collect_text(panel).lower()


class TestRollPlanPanel:
    """#258 — the decision layer over the roll status table.

    The table says a tranche is triggered; the plan says what to do
    about it, what to roll to, and what that costs. These pin that the
    three things ``build_roll_plan`` adds actually reach the page, and
    that the panel says how it relates to the table beneath it.
    """

    def _app_with_put(
        self,
        tmp_path: Path,
        *,
        strike_price: float = 4500.0,
        days: int = 180,
    ) -> ProgramDashApp:
        app = _app_with_ips(tmp_path)
        app.program_state.set_underlying_quantity(1_000.0)
        app.program_state.add_position(
            strike_price=strike_price,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=days),
            quantity=10,
            option_type=OptionType.PUT,
        )
        return app

    def _panel(self, app: ProgramDashApp) -> Component:
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        return design._render_roll_plan_panel_logic(
            portfolio=app.program_state.portfolio,
            ips_config=ips_config,
            queue=lambda: NO_QUEUE,
        )

    def test_a_lone_leg_says_what_its_figures_assume(
        self,
        tmp_path: Path,
    ) -> None:
        """#556: which expiry and how many contracts.

        A leg its time trigger has not flagged: a flagged one moves out
        (#585, ``test_roll_target.py``).
        """
        app = self._app_with_put(tmp_path, days=400)
        (lot,) = app.program_state.record.legs

        text = _collect_text(self._panel(app))

        assert (
            "Re-strike at the held expiry, same contracts: "
            f"{format_date(lot.expiry)} x +10." in text
        )
        assert "the time trigger does not ask for a later one" in text

    def test_action_target_strike_and_cost_all_render(
        self,
        tmp_path: Path,
    ) -> None:
        """The three things the roll table cannot show."""
        app = self._app_with_put(tmp_path)
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        expected = build_roll_plan(app.program_state.portfolio, ips_config)[0]

        text = _collect_text(self._panel(app))

        assert expected.action.value.replace("_", " ") in text
        assert expected.rationale in text
        if expected.target_strike is not None:
            assert f"{expected.target_strike:,.0f}" in text
        if expected.roll_up_cost is not None:
            assert format_money(expected.roll_up_cost, signed=True) in text

    def test_states_its_relationship_to_the_roll_table(
        self,
        tmp_path: Path,
    ) -> None:
        """Two adjacent verdict tables must not read as one.

        The plan is a layer *over* the status table's grades, not a
        second opinion on them.
        """
        text = _collect_text(self._panel(self._app_with_put(tmp_path)))

        assert "roll status table below" in text

    def test_no_action_is_a_bare_verdict_word(self, tmp_path: Path) -> None:
        """Every row carries its reasoning — the zone's convention."""
        app = self._app_with_put(tmp_path)
        ips_config = app.program_state.ips_config
        assert ips_config is not None

        text = _collect_text(self._panel(app))

        for record in build_roll_plan(app.program_state.portfolio, ips_config):
            assert record.rationale in text
            assert len(record.rationale) > len(record.action.value)

    def test_delay_row_renders_its_reasoning_and_own_badge(
        self,
        tmp_path: Path,
    ) -> None:
        """DELAY is a recommendation to sit on a fired trigger.

        Unexplained it is indistinguishable from the tool dropping the
        signal, so the row must carry the rationale text. The badge also
        has to be its own class rather than falling back to the roll
        table's HOLD styling — a deferral is not an all-clear. The
        rationale's *content* is pinned in
        ``tests/test_analysis/test_roll_planner.py``; this pins that the
        view renders it.
        """
        app = self._app_with_put(tmp_path)
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        base = build_roll_plan(app.program_state.portfolio, ips_config)[0]
        deferred = replace(
            base,
            action=RollAction.DELAY,
            rationale="Roll warranted (ROLL) but deferring: gaining gamma.",
        )

        row = design._roll_plan_row(deferred)
        markup = str(row)

        assert deferred.rationale in _collect_text(row)
        assert "verdict-badge--delay" in markup
        assert "DELAY" in _collect_text(row)

    def test_empty_book_says_no_positions(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)

        text = _collect_text(self._panel(app)).lower()

        assert "no positions in the book yet" in text

    def test_panel_renders_without_error_on_mixed_book(
        self,
        tmp_path: Path,
    ) -> None:
        """A short call in the book must not break the put-only plan."""
        app = self._app_with_put(tmp_path)
        app.program_state.add_position(
            strike_price=5500.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=90),
            quantity=-5,
            option_type=OptionType.CALL,
        )

        text = _collect_text(self._panel(app))

        assert "traceback" not in text.lower()

    def test_spread_legs_render_under_one_group_header(
        self,
        tmp_path: Path,
    ) -> None:
        """#333: a display-only grouping, not a position merge.

        Two legs sharing a ``structure_id`` roll together and net to one
        cost (built earlier in #333); this pins that the *table* now
        clusters them under one header row instead of repeating the tag
        on every flat row (the field-test gap the header row fixes).
        """
        app = self._app_with_put(tmp_path, days=400)
        app.program_state.set_underlying_quantity(1_000.0)
        app.program_state.add_position(
            strike_price=4500.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=400),
            quantity=10,
            option_type=OptionType.PUT,
            structure_id="test-spread",
        )
        app.program_state.add_position(
            strike_price=4000.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=400),
            quantity=-10,
            option_type=OptionType.PUT,
            structure_id="test-spread",
        )

        text = _collect_text(self._panel(app))

        assert "test-spread" in text
        assert "2 legs" in text
        # #556: what the netted cost assumes, leg by leg.
        assert "Each leg re-struck at its held expiry" in text
        assert "x +10" in text
        assert "x -10" in text
        # Each leg's own new strike, the short's too.
        assert text.count(" to ") >= 2
        assert "the time trigger does not ask for a later one" in text
        # 9c.7: the target and cost are shown whether or not a roll is asked,
        # so the header says they are what a roll today would be.
        assert "which roll together (if rolled today:" in text
        # The per-leg "(structure_id)" suffix is redundant once the group
        # header already names it — it would otherwise be said twice.
        assert "(test-spread)" not in text

    def test_untagged_leg_carries_no_group_header(
        self,
        tmp_path: Path,
    ) -> None:
        """A pre-existing, untagged book renders exactly as before #333."""
        app = self._app_with_put(tmp_path)

        markup = str(self._panel(app))

        assert "plan-group-header" not in markup


class TestPositionAgingPanel:
    """#259 — per-leg expiry buckets and the expiration calendar.

    Sits beside the roll planner because it reads the same roll-timing IPS
    keys. The assertions below deliberately pin that the *windows* are
    rendered from the IPS rather than from a literal in the view.
    """

    @staticmethod
    def _panel(app: ProgramDashApp) -> Component:
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        return design._render_position_aging_panel_logic(
            portfolio=app.program_state.portfolio,
            ips_config=ips_config,
        )

    def test_empty_book_shows_incomplete_message(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)

        assert "add a position" in _collect_text(self._panel(app)).lower()

    def test_renders_every_bucket_and_the_calendar(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        app.program_state.add_position(
            strike_price=4500.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=180),
            quantity=10,
            option_type=OptionType.PUT,
        )

        text = _collect_text(self._panel(app))

        for words in (
            "expired",
            "inside the roll window",
            "approaching the roll window",
            "beyond the roll window",
        ):
            assert words in text
        # The enum's names are not printed: two of them read as the roll
        # verdict and the cliff grade (9c.5, B3).
        for label in BUCKET_ORDER:
            assert label.value not in text
        assert "Expiration calendar" in text
        assert "Theta/day" in text

    def test_windows_come_from_the_ips_not_a_literal(
        self,
        tmp_path: Path,
    ) -> None:
        """The printed windows must track the loaded IPS's own boundaries."""
        app = _app_with_ips(tmp_path)
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        app.program_state.add_position(
            strike_price=4500.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=180),
            quantity=10,
            option_type=OptionType.PUT,
        )
        windows = expiry_windows(ips_config.triggers)

        text = _collect_text(self._panel(app))

        roll_days = round(windows.roll_months * MEAN_DAYS_PER_MONTH)
        review_days = round(
            windows.roll_months * MEAN_DAYS_PER_MONTH * windows.review_buffer,
        )
        assert f"under {windows.urgent_days} days to expiry" in text
        # One unit down the column: calendar days, "about" for a mean month.
        assert f"about {format_day_range(windows.soon_days, roll_days)}" in text
        assert f"about {format_day_range(roll_days + 1, review_days)}" in text
        assert f"over about {format_days(review_days)}" in text
        assert "calendar days to expiry" in text

    def test_collapsed_window_reads_as_unreachable_not_inverted(self) -> None:
        """A degenerate-but-legal IPS must not print an inverted range.

        A ``roll_review_buffer`` of 1.0 leaves ROLL REVIEW with no days in it.
        """
        windows = ExpiryWindows(
            urgent_days=7,
            soon_days=21,
            roll_months=9.0,
            review_buffer=1.0,
        )

        text = design._expiry_window_text(
            ExpiryBucketLabel.ROLL_REVIEW,
            windows,
        )

        assert text == "none (IPS windows meet)"

    def test_a_window_a_long_month_reaches_is_not_called_empty(self) -> None:
        """#660: "none" is said only if no calendar month could fill it.

        A mean month puts 0.68 months at 20.7 days, under the 21-day soon
        window, but a leg whose months run 31 days has a 21.1-day window.
        """
        windows = ExpiryWindows(
            urgent_days=7,
            soon_days=21,
            roll_months=0.68,
            review_buffer=1.0,
        )

        text = design._expiry_window_text(ExpiryBucketLabel.ROLL_DUE, windows)

        assert text.startswith("about ")
        assert design._expiry_window_text(
            ExpiryBucketLabel.ROLL_DUE,
            replace(windows, roll_months=0.5),
        ) == ("none (IPS windows meet)")

    def test_calendar_groups_legs_sharing_an_expiry(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        maturity = datetime.now(tz=UTC) + timedelta(days=180)
        app.program_state.add_position(
            strike_price=4500.0,
            maturity_date=maturity,
            quantity=10,
            option_type=OptionType.PUT,
        )
        app.program_state.add_position(
            strike_price=4150.0,
            maturity_date=maturity,
            quantity=-4,
            option_type=OptionType.PUT,
        )

        text = _collect_text(self._panel(app))

        assert text.count(format_date(maturity.date())) == 1
        assert "+6" in text

    def test_recomputes_after_book_edit(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        app.program_state.add_position(
            strike_price=4500.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=180),
            quantity=10,
            option_type=OptionType.PUT,
        )

        before = _collect_text(self._panel(app))

        app.program_state.add_position(
            strike_price=4300.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=400),
            quantity=5,
            option_type=OptionType.PUT,
        )

        assert _collect_text(self._panel(app)) != before


_BOUNDARIES = ExpiryWindows(
    urgent_days=30,
    soon_days=90,
    roll_months=9.0,
    review_buffer=1.5,
)


class TestExpirationCalendarNetVsGross:
    """#334: netting long against short must not read as an empty row."""

    def test_offsetting_pair_row_shows_gross_and_is_flagged(self) -> None:
        """A same-strike offsetting pair nets to $0 -- the row must say
        so is a cancellation, not an absence.
        """
        totals = SignedTotals(
            long_contracts=10,
            short_contracts=-10,
            long_value=11_073.0,
            short_value=-11_073.0,
            long_theta=-68.3,
            short_theta=68.3,
        )
        entry = ExpiryCalendarEntry(
            maturity_date=datetime(2027, 1, 1, tzinfo=UTC),
            days_to_expiry=120,
            bucket=ExpiryBucketLabel.LONG_TERM,
            legs=2,
            totals=totals,
        )

        row = design._aging_calendar_row(entry, _BOUNDARIES)

        assert getattr(row, "className", None) == "aging-row--offsetting"
        text = _collect_text(row)
        assert "$0" in text
        assert "long +$11,073" in text
        assert "short -$11,073" in text

    def test_different_strike_pair_shows_gross_without_the_flag(
        self,
    ) -> None:
        """The issue's own case: different strikes net to a real,
        non-zero mark and need no cancellation flag -- just the gross
        breakdown a mixed row always carries.
        """
        totals = SignedTotals(
            long_contracts=10,
            short_contracts=-10,
            long_value=51_134.0,
            short_value=-11_073.0,
            long_theta=-182.1,
            short_theta=68.3,
        )
        entry = ExpiryCalendarEntry(
            maturity_date=datetime(2027, 1, 1, tzinfo=UTC),
            days_to_expiry=120,
            bucket=ExpiryBucketLabel.LONG_TERM,
            legs=2,
            totals=totals,
        )

        row = design._aging_calendar_row(entry, _BOUNDARIES)

        assert getattr(row, "className", None) is None
        text = _collect_text(row)
        assert "$40,061" in text
        assert "long +$51,134" in text
        assert "short -$11,073" in text

    def test_pure_long_row_shows_no_gross_breakdown(self) -> None:
        """A single-direction row has nothing to break down (#334)."""
        totals = SignedTotals(
            long_contracts=10,
            short_contracts=0,
            long_value=51_134.0,
            short_value=0.0,
            long_theta=-182.1,
            short_theta=0.0,
        )
        entry = ExpiryCalendarEntry(
            maturity_date=datetime(2027, 1, 1, tzinfo=UTC),
            days_to_expiry=120,
            bucket=ExpiryBucketLabel.LONG_TERM,
            legs=1,
            totals=totals,
        )

        row = design._aging_calendar_row(entry, _BOUNDARIES)

        text = _collect_text(row)
        assert "L " not in text
        assert "S " not in text

    def test_live_offsetting_pair_flagged_in_the_full_panel(
        self,
        tmp_path: Path,
    ) -> None:
        """End-to-end: a live book with a same-strike offsetting pair
        renders the flagged row and an explanatory legend.
        """
        app = _app_with_ips(tmp_path)
        maturity = datetime.now(tz=UTC) + timedelta(days=180)
        app.program_state.add_position(
            strike_price=4500.0,
            maturity_date=maturity,
            quantity=10,
            option_type=OptionType.PUT,
        )
        app.program_state.add_position(
            strike_price=4500.0,
            maturity_date=maturity,
            quantity=-10,
            option_type=OptionType.PUT,
        )
        ips_config = app.program_state.ips_config
        assert ips_config is not None

        panel = design._render_position_aging_panel_logic(
            portfolio=app.program_state.portfolio,
            ips_config=ips_config,
        )

        text = _collect_text(panel).lower()
        assert "not an empty" in text
        assert "long +$" in text
        assert "short -$" in text


class TestMonetizationPanel:
    """Monetization: entry_premium (B0) flips gain_basis; reacts to the book."""

    def test_unknown_gain_basis_shows_explicit_message(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.add_position(
            strike_price=4500.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=180),
            quantity=10,
            option_type=OptionType.PUT,
        )
        ips_config = state.ips_config
        assert ips_config is not None

        panel = design._render_monetization_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            market_env=None,
        )

        assert "no entry price is recorded" in _collect_text(panel).lower()

    def test_entry_premium_flips_to_paid_gain_basis(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.add_position(
            strike_price=4500.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=180),
            quantity=10,
            option_type=OptionType.PUT,
            entry_premium=50.0,
        )
        ips_config = state.ips_config
        assert ips_config is not None

        panel = design._render_monetization_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            market_env=None,
        )

        text = _collect_text(panel).lower()
        assert "no entry price is recorded" not in text
        assert "current hedge gain" in text

    def test_cumulative_value_column_reconciles_with_plan(
        self,
        tmp_path: Path,
    ) -> None:
        """#327: the rendered per-step dollars match the analysis layer's."""
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.add_position(
            strike_price=4500.0,
            maturity_date=days_from_today(180),
            quantity=10,
            option_type=OptionType.PUT,
            entry_premium=1.0,  # far below mark -> every step triggers
        )
        ips_config = state.ips_config
        assert ips_config is not None

        plan = build_monetization_plan(state.portfolio, ips_config)
        assert plan.steps  # the fixture IPS must carry a real schedule
        assert plan.steps[-1].triggered

        panel = design._render_monetization_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            market_env=None,
        )

        text = _collect_text(panel)
        assert "Cumulative value" in text
        for step in plan.steps:
            assert (
                format_money(step.cumulative_sell_value, compact=True) in text
            )

    def test_unknown_gain_basis_shows_no_cumulative_column(
        self,
        tmp_path: Path,
    ) -> None:
        """The degrade-to-message path never reaches the table at all."""
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.add_position(
            strike_price=4500.0,
            maturity_date=days_from_today(180),
            quantity=10,
            option_type=OptionType.PUT,
        )
        ips_config = state.ips_config
        assert ips_config is not None

        panel = design._render_monetization_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            market_env=None,
        )

        assert "Cumulative value" not in _collect_text(panel)


def _make_market_env(**overrides: Any) -> MarketEnvironment:
    """A fully-populated LIVE environment, with per-test overrides.

    Mirrors ``tests/test_analysis/test_decision_matrix.py``'s own builder —
    LIVE by default because that is the only quality the decision matrix
    and the entry-timing tree will produce a verdict on, and both branches
    need exercising here.
    """
    defaults: dict[str, Any] = {
        "vix": 14.0,
        "regime_band_position_pct": 12.0,
        "regime_label": VixBand.BELOW,
        "skew_index": 128.0,
        "skew_percentile": 0.22,
        "term_structure": {"VIX": 14.0, "VIX3M": 17.0, "VIX6M": 18.0},
        "term_shape": TermShape.CONTANGO,
        "forward_vol_front_3m": 18.2,
        "hedge_cost_verdict": HedgeCostVerdict.CHEAP,
        "data_quality": DataQuality.LIVE,
        "as_of": datetime(2026, 8, 7, tzinfo=UTC),
    }
    return MarketEnvironment(**{**defaults, **overrides})


class TestMarketEnvironmentPanel:
    """Part X #6/#7/#8 plus the verdict they produce, on /design.

    The three readings are exactly what ``decision_matrix`` takes, so the
    panel shows them together with the verdict rather than leaving the
    operator to read the numbers on one surface and the conclusion on
    another (which is how the Dash rebuild lost them).
    """

    @staticmethod
    def _panel(tmp_path: Path, market_env: MarketEnvironment) -> Component:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.add_position(
            strike_price=4500.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=180),
            quantity=10,
            option_type=OptionType.PUT,
        )
        ips_config = state.ips_config
        assert ips_config is not None
        return design._render_market_env_panel_logic(
            portfolio=state.portfolio,
            ips_config=ips_config,
            market_env=market_env,
        )

    def test_renders_all_three_readings(self, tmp_path: Path) -> None:
        text = _collect_text(self._panel(tmp_path, _make_market_env()))

        assert "Vol regime" in text
        assert "VIX 14.0" in text
        assert "Skew percentile" in text
        assert "Forward variance" in text
        assert "18.2 vol points" in text

    def test_skew_percentile_is_converted_from_its_fraction(
        self,
        tmp_path: Path,
    ) -> None:
        """MarketEnvironment stores 0-1; the IPS band is stated on 0-100.

        Pinned because rendering the raw fraction would show "0th
        percentile" for a 22nd-percentile reading and band it against
        25/75 as if it were deeply cheap — a wrong verdict, not just a
        wrong label.
        """
        env = _make_market_env(skew_percentile=0.22)

        text = _collect_text(self._panel(tmp_path, env))

        # "22nd", not the pre-8c "22th" (format_ordinal_percentile).
        assert "22nd percentile" in text
        assert "0th percentile" not in text

    def test_skew_percentile_states_its_window(self, tmp_path: Path) -> None:
        """The skew row names the window it was ranked over (#317).

        The handbook permits any rank window only "provided it states the
        window every time it quotes a percentile".
        """
        env = _make_market_env(skew_percentile=0.88, skew_lookback_days=1260)

        text = _collect_text(self._panel(tmp_path, env))

        assert "88th percentile (trailing 5 years of 252 sessions)" in text

    def test_entry_timing_grades_skew_on_the_ips_band_it_displays(
        self,
        tmp_path: Path,
    ) -> None:
        """Step 2 cuts skew where the row says the IPS band is (8c).

        entry_timing_tree used to default its skew cuts to 30/70 and no
        caller passed the IPS values, so an operator band of 30-85 was
        displayed on the skew row while step 2 still deferred at 70.
        """
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.add_position(
            strike_price=4500.0,
            maturity_date=_MATURITY,
            quantity=10,
            option_type=OptionType.PUT,
        )
        assert state.ips_config is not None
        wide_band = replace(
            state.ips_config,
            market_environment=replace(
                state.ips_config.market_environment,
                skew_high_pctile=85.0,
            ),
        )
        env = _make_market_env(skew_percentile=0.80, skew_lookback_days=1260)

        text = _collect_text(
            design._render_market_env_panel_logic(
                portfolio=state.portfolio,
                ips_config=wide_band,
                market_env=env,
            ),
        )

        assert "IPS band 30-85" in text
        assert (
            "2. Skew: 80th percentile "
            "(trailing 5 years of 252 sessions) — Normal" in text
        )
        assert "defer" not in text

    def test_forward_variance_carries_no_band(self, tmp_path: Path) -> None:
        """The handbook states no forward-variance cut, so none is invented.

        N11/#417: the row says so, and says exactly what stands in for
        the band — the term-structure shape — rather than claiming the
        hedge-cost verdict reads forward variance, which it does not.
        """
        panel = self._panel(tmp_path, _make_market_env())
        text = _collect_text(panel)

        assert "No historical band" in text
        assert "term-structure shape (contango)" in text
        assert "feeds the hedge-cost verdict in its place" in text
        assert "read against the hedge-cost verdict" not in text

    def test_forward_variance_row_has_no_band_component(self) -> None:
        """No band_bar is attached: the row is a bare level by design."""
        row = _forward_variance_row(_make_market_env())

        # _env_metric_row appends the bar as a fourth child when given one.
        assert len(row.children) == 3

    def test_renders_the_decision_verdict_and_entry_timing(
        self,
        tmp_path: Path,
    ) -> None:
        text = _collect_text(self._panel(tmp_path, _make_market_env()))

        assert "Market timing:" in text
        assert "Entry timing (how to buy, from the market alone):" in text
        assert "Price of protection now: CHEAP" in text

    def test_static_data_says_so_rather_than_fabricating_a_verdict(
        self,
        tmp_path: Path,
    ) -> None:
        """StaticProvider is the default here and in the smoke suite.

        Both the matrix and the timing tree decline on non-LIVE quality, so
        this is the ordinary path, not an edge case — and the panel has to
        surface why rather than showing a confident-looking verdict built
        on synthetic numbers.
        """
        env = _make_market_env(data_quality=DataQuality.STATIC)

        text = _collect_text(self._panel(tmp_path, env))

        # N5: the reason is stated in operator words, not as the internal
        # token and attribute name it used to render verbatim.
        assert "INSUFFICIENT DATA" in text
        assert "Market readings are STATIC" in text
        assert "INSUFFICIENT_DATA" not in text
        assert "data_quality" not in text

    def test_unavailable_readings_are_stated_not_zeroed(
        self,
        tmp_path: Path,
    ) -> None:
        """A failed fetch must read as absence, never as a zero.

        An omitted row reads as "nothing to report", which is the opposite
        of what a provider failure means.
        """
        env = _make_market_env(
            vix=None,
            regime_label=None,
            regime_band_position_pct=None,
            skew_percentile=None,
            skew_index=None,
            forward_vol_front_3m=None,
            hedge_cost_verdict=None,
            data_quality=DataQuality.UNAVAILABLE,
        )

        text = _collect_text(self._panel(tmp_path, env))

        assert text.count("not measured") >= 3
        assert "Vol regime" in text
        assert "Skew percentile" in text
        assert "Forward variance" in text
        assert "0.0" not in text

    def test_bands_come_from_the_ips_not_a_literal(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        policy = ips_config.market_environment

        text = _collect_text(self._panel(tmp_path, _make_market_env()))

        assert (
            f"IPS band {policy.vol_regime_low * 100:.0f}-"
            f"{policy.vol_regime_high * 100:.0f} VIX points"
        ) in text
        assert (
            f"IPS band {policy.skew_low_pctile:.0f}-"
            f"{policy.skew_high_pctile:.0f}"
        ) in text


class TestCompliancePanel:
    """The IPS compliance strip (#298), now also on /design (Batch 8a.4).

    ``/monitor`` has carried this since #298; ``/design`` never did, and
    nothing documented
    leaving it off deliberately. Both pages now call
    ``app.compliance`` end to end — the check that matters here is not
    just "does it render" but "does it say the same thing /monitor
    says for the same book", since that agreement is the entire point
    of sharing the module rather than writing a second grader.
    """

    @staticmethod
    def _panel(app: ProgramDashApp) -> Component:
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        return design._render_compliance_panel_logic(
            portfolio=app.program_state.portfolio,
            ips_config=ips_config,
            resolution=app.program_state.resolution,
        )

    def test_renders_the_compliance_strip(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        panel = self._panel(app)

        assert _find_component(panel, "compliance-strip") is not None

    def test_carries_its_own_basis_chip_not_the_zone_shared_one(
        self,
        tmp_path: Path,
    ) -> None:
        """Compliance mixes bases (today's carry/vega, IPS-crash convexity).

        Every other PLANNING panel prices the single crash-skew basis and
        shares that zone-level chip; this one legitimately doesn't, so it
        must carry its own rather than silently going unlabelled.
        """
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)
        ips_config = app.program_state.ips_config
        assert ips_config is not None

        layout = compliance_panel.layout(
            portfolio=app.program_state.portfolio,
            ips_config=ips_config,
            resolution=app.program_state.resolution,
            queue=lambda: build_queue(app, ips_config),
        )

        text = _collect_text(layout)
        assert "basis:" in text
        assert "crash-skew" not in text

    def test_agrees_with_monitor_on_the_same_book(
        self,
        tmp_path: Path,
    ) -> None:
        """The referee test: same book, same instant, one verdict.

        Built independently of ``design._render_compliance_panel_logic``
        — straight from ``app.compliance``, the way ``/monitor`` itself
        does — so this fails if the two pages ever diverge, not just if
        the panel forgets to call the shared module.
        """
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)
        ips_config = app.program_state.ips_config
        assert ips_config is not None

        design_text = _collect_text(self._panel(app))

        sections = compliance_sections_at_ips_anchor(
            app.program_state.portfolio,
            ips_config,
        )
        reference = build_ips_compliance(*sections)
        reference_strip = compliance_strip(
            reference,
            stale_mark=None,
            excluded_expired=sections[1].excluded_expired_legs,
        )
        reference_text = _collect_text(reference_strip)

        assert ("PASS" in design_text) == ("PASS" in reference_text)
        assert ("FAIL" in design_text) == ("FAIL" in reference_text)
        # The panel asks its question, and the strip is the whole answer.
        assert design_text.split() == [
            *["Is", "the", "book", "inside", "policy?"],
            *reference_text.split(),
        ]


class TestHedgeTriggersPanel:
    """Part X #11's other half — the book-level rebalance triggers.

    Until M2.7 ``evaluate_hedge_triggers`` had no product consumer at all,
    so the delta, expiry, theta and gamma triggers M1.3/M1.4 did
    correctness work on were live nowhere.
    """

    @staticmethod
    def _panel(app: ProgramDashApp) -> Component:
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        return design._render_hedge_triggers_panel_logic(
            portfolio=app.program_state.portfolio,
            ips_config=ips_config,
            queue=lambda: NO_QUEUE,
        )

    @staticmethod
    def _hedged_app(tmp_path: Path) -> ProgramDashApp:
        """A book with an equity leg, so every metric is measurable.

        ``_app_with_ips`` starts with no underlying quantity, which makes
        three of the four triggers UNAVAILABLE — correct behaviour, and
        tested below, but not what the reading tests are about.
        """
        app = _app_with_ips(tmp_path)
        app.program_state.set_underlying_quantity(1_000.0)
        _add_starter_position(app.program_state)
        return app

    def test_renders_every_trigger_it_owns(self, tmp_path: Path) -> None:
        text = _collect_text(self._panel(self._hedged_app(tmp_path)))

        assert "Net delta vs target" in text
        assert "Theta cost" in text
        assert "Gamma drift" in text
        assert "Rally since entry" in text
        # #583: days to expiry are the roll panels'.
        assert "to the nearest expiry" not in text

    def test_each_trigger_shows_its_reasoning(self, tmp_path: Path) -> None:
        """Same treatment as the roll table: never a bare verdict word."""
        app = self._hedged_app(tmp_path)
        ips_config = app.program_state.ips_config
        assert ips_config is not None

        text = _collect_text(self._panel(app))

        assert (
            f"{format_band_edge(ips_config.triggers.target_delta_ratio_pct)}"
            "% delta-ratio target"
        ) in text
        assert "of the book a year" in text
        # Theta has no band of its own here: one check, one place.
        assert "checked once, against the carry budget" in text
        assert "acceptable under" not in text
        assert "per 1% spot move" in text

    def test_says_it_is_not_the_roll_planner(self, tmp_path: Path) -> None:
        """It sits beside a panel with overlapping vocabulary.

        Roll status judges each tranche; these judge the book. Without the
        distinction stated, two adjacent tables of verdicts read as one.
        """
        text = _collect_text(self._panel(self._hedged_app(tmp_path)))

        assert "distinct from the roll panels" in text

    def test_empty_book_reads_as_unmeasured_not_healthy(
        self,
        tmp_path: Path,
    ) -> None:
        """No underlying means three metrics are unavailable, not OK."""
        app = _app_with_ips(tmp_path)
        app.program_state.set_underlying_quantity(0.0)

        text = _collect_text(self._panel(app))

        assert text.lower().count("not measured") >= 3
        assert "no underlying quantity set" in text

    def test_a_fired_trigger_points_at_its_queue_item(
        self,
        tmp_path: Path,
    ) -> None:
        """#583: the table says no urgency; the queue's item carries it.

        This fixture's book is deliberately under-hedged (1,000 shares
        against one put), so the delta trigger is past its outer line.
        """
        app = self._hedged_app(tmp_path)
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        outcome = build_queue(app, ips_config)
        assert isinstance(outcome, ActionQueue)
        (item,) = [i for i in outcome.items if i.key == "trigger:delta"]

        panel = design._render_hedge_triggers_panel_logic(
            portfolio=app.program_state.portfolio,
            ips_config=ips_config,
            queue=lambda: outcome,
        )
        text = _collect_text(panel)

        assert "Past its outer line" in text
        assert f"{item.level.value}: {item.what}" in text
        for urgency in ("URGENT", "ACTION", "Rebalance delta"):
            assert urgency not in text

    def test_unread_triggers_are_not_called_inside_their_bands(
        self,
        tmp_path: Path,
    ) -> None:
        """An empty book on no equity reads little, and says so."""
        app = _app_with_ips(tmp_path)

        text = _collect_text(self._panel(app))

        assert "Not fully checked" in text
        assert "reading is past an outer line" not in text

    def test_quiet_book_says_so(self) -> None:
        quiet = HedgeTriggerReason("A trigger", TriggerStatus.OK, "inside")
        triggers = HedgeTriggerSet(
            delta=quiet,
            expiry=quiet,
            gamma=quiet,
            rally=quiet,
            theta_unmeasured=None,
            metrics=HedgeTriggerResult(0.0, 365, 0, 0.5, 0.0, 0.0),
        )

        text = _collect_text(
            hedge_triggers_panel._hedge_triggers_panel_view(
                triggers,
                [],
                NO_QUEUE,
            ),
        )

        assert "No delta, gamma or rally reading is past" in text
        assert "Not queued." in text


class TestDeltaDriftPanel:
    """`Part X #13
    <https://qwertytam.github.io/deltadewa-handbook/0.1/part-10/tier-4-tactical-optional-trading-metrics/#13-delta-drift>`_
    — hedge delta today vs. the handbook's own -5% shock.

    Sits beside the hedge triggers panel: same "does the book need
    rebalancing" question, asked by how fast the hedge itself responds
    rather than by a policy threshold.

    Pinned to handbook version 0.1, because these assertions rest on the shock
    being the handbook's own -5% rather than a value chosen here. Drop the
    ``/0.1/`` segment for the current page.
    """

    @staticmethod
    def _panel(app: ProgramDashApp) -> Component:
        return design._render_delta_drift_panel_logic(
            portfolio=app.program_state.portfolio,
        )

    def test_renders_drift_and_per_leg_rows(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        text = _collect_text(self._panel(app))

        assert "Delta now" in text
        assert "SPX -5%" in text
        assert "PUT" in text
        assert "4,500" in text  # starter position's strike, formatted

    def test_empty_book_shows_incomplete_message(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)

        text = _collect_text(self._panel(app)).lower()

        assert "at least one option position" in text

    def test_the_note_names_the_trigger_by_the_triggers_panels_name(
        self,
        tmp_path: Path,
    ) -> None:
        """#673: "Net delta vs target", not a second name for the row."""
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        text = _collect_text(self._panel(app))

        assert f'"{DELTA_TRIGGER_LABEL}"' in text
        assert "Delta ratio deviation" not in text

    def test_drift_is_negative_for_a_protective_put(
        self,
        tmp_path: Path,
    ) -> None:
        """A long put's delta becomes more negative as spot falls -5%.

        Struck near the book's own spot (unlike ``_add_starter_position``'s
        deep-ITM starter, whose delta is already saturated at -1 and so
        shows zero drift) so the shock actually moves the reading.
        """
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.add_position(
            strike_price=state.portfolio.spot_price,
            maturity_date=days_from_today(180),
            quantity=10,
            option_type=OptionType.PUT,
        )

        drift = PortfolioAnalyzer(state.portfolio).calculate_delta_drift()

        assert drift.drift < 0.0
        assert len(drift.legs) == 1


class TestConvexityCliffPanel:
    """Part X "Time to Convexity Cliff" — Jupyter-only until this panel.

    The last of the four Jupyter health gauges with no Dash surface, and the
    only one of them that was a real loss rather than a recorded decision.
    """

    @staticmethod
    def _panel(app: ProgramDashApp) -> Component:
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        return design._render_convexity_cliff_panel_logic(
            portfolio=app.program_state.portfolio,
            ips_config=ips_config,
        )

    @staticmethod
    def _add_put(state: ProgramState, days: int) -> None:
        state.add_position(
            strike_price=4500.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=days),
            quantity=10,
            option_type=OptionType.PUT,
        )

    def test_renders_runway_and_verdict(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        # 400 DTE against a 180-day region start leaves ~220 days of runway,
        # comfortably past the review line. Expected value read back from the
        # engine rather than pinned, so the assertion survives the
        # clock-shift probe (`make test-clockshift`) and any date-truncation
        # difference between valuation_date and the maturity timestamp.
        self._add_put(app.program_state, days=400)
        expected = PortfolioAnalyzer(
            app.program_state.portfolio,
        ).calculate_convexity_cliff_days(
            cliff_threshold_days=ips_config.convexity.cliff_threshold_days,
        )

        text = _collect_text(self._panel(app))

        assert expected > ips_config.convexity.cliff_review_days
        assert f"{expected:,} days of runway" in text
        assert "Nothing needs you" in text

    def test_no_long_puts_reads_unavailable_not_the_sentinel(
        self,
        tmp_path: Path,
    ) -> None:
        """The 999 sentinel must never reach the page as a runway.

        An empty book has no convexity to decay; printing "999 days" would
        read as the safest possible book when it is the opposite.
        """
        app = _app_with_ips(tmp_path)

        text = _collect_text(self._panel(app))

        assert "does not apply" in text
        assert "999" not in text

    def test_urgent_inside_the_urgent_line(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        conv = ips_config.convexity
        # Runway of half the urgent line.
        self._add_put(
            app.program_state,
            days=conv.cliff_threshold_days + conv.cliff_urgent_days // 2,
        )

        text = _collect_text(self._panel(app))

        assert f"inside the line at {conv.cliff_urgent_days} days" in text
        assert "URGENT" not in text

    def test_review_between_the_two_lines(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        conv = ips_config.convexity
        midpoint = (conv.cliff_urgent_days + conv.cliff_review_days) // 2
        self._add_put(
            app.program_state,
            days=conv.cliff_threshold_days + midpoint,
        )

        text = _collect_text(self._panel(app))

        assert "Worth a look" in text
        assert "REVIEW" not in text

    def test_already_inside_the_region_is_not_reported_as_zero_runway(
        self,
        tmp_path: Path,
    ) -> None:
        """The engine floors runway at 0, so "0 days" is ambiguous.

        A put at 120 DTE and one at 30 DTE both compute 0 against a 180-day
        region start; printing "0 days of runway" for both would imply they
        are the same decision.
        """
        app = _app_with_ips(tmp_path)
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        self._add_put(
            app.program_state,
            days=ips_config.convexity.cliff_threshold_days // 2,
        )

        text = _collect_text(self._panel(app))

        assert "already inside" in text
        assert "Worth a look" in text
        assert "URGENT" not in text
        assert "0 days of runway" not in text
        assert "0 days to the cliff" not in text

    def test_states_the_ips_lines_it_graded_against(
        self,
        tmp_path: Path,
    ) -> None:
        """Both lines are policy, so the panel must name them, not hide them."""
        app = _app_with_ips(tmp_path)
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        conv = ips_config.convexity
        self._add_put(app.program_state, days=400)

        text = _collect_text(self._panel(app))

        assert (
            f"IPS lines: {conv.cliff_review_days} days and "
            f"{conv.cliff_urgent_days} days" in text
        )

    def test_region_start_comes_from_policy_not_the_engine_default(
        self,
        tmp_path: Path,
    ) -> None:
        """The reading must move when policy moves.

        ``calculate_convexity_cliff_days`` carries its own 180-day default;
        if the panel let that default stand, editing ips.yaml would silently
        do nothing — the Mo2-class leak this promotion exists to close.
        """
        app = _app_with_ips(tmp_path)
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        self._add_put(app.program_state, days=400)
        analyzer = PortfolioAnalyzer(app.program_state.portfolio)
        shipped_threshold = ips_config.convexity.cliff_threshold_days
        at_policy = analyzer.calculate_convexity_cliff_days(
            cliff_threshold_days=shipped_threshold,
        )
        tightened = replace(ips_config.convexity, cliff_threshold_days=300)

        text = _collect_text(
            design._render_convexity_cliff_panel_logic(
                portfolio=app.program_state.portfolio,
                ips_config=replace(ips_config, convexity=tightened),
            ),
        )

        # A 300-day region start leaves fewer runway days than the shipped
        # threshold by exactly the gap between the two — computed from the
        # shipped value rather than hardcoded, so this doesn't silently pin
        # a stale number the next time the example's cliff_threshold_days
        # changes (as #338 just did, 180 -> 150).
        runway_gap = 300 - shipped_threshold
        assert f"{at_policy - runway_gap:,} days of runway" in text
        assert "300 days to expiry" in text


class TestVegaSufficiency:
    """Part X #4 on /design — the only Tier-1 item the rebuild dropped."""

    @staticmethod
    def _panel(app: ProgramDashApp, rungs: str = "20@0.5") -> Component:
        ips_config = app.program_state.ips_config
        assert ips_config is not None
        return _sized(app.program_state.portfolio, ips_config, rungs)

    def test_renders_beside_the_sized_candidate(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        text = _collect_text(self._panel(app))

        assert "Vega sufficiency" in text
        assert "per +10 vol points" in text

    def test_bands_against_the_ips_not_dashboard_yaml(
        self,
        tmp_path: Path,
    ) -> None:
        """The band is a mandate question, so it must come from ips.yaml.

        dashboard.yaml used to carry a vega_sufficiency gauge for the
        Jupyter surface (both retired in #279); reading policy from a
        presentation file would recreate the Mo2 leak M1.4 closed.
        """
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)
        ips_config = app.program_state.ips_config
        assert ips_config is not None

        text = _collect_text(self._panel(app))

        assert (
            f"{ips_config.vega.sufficiency_min_pct:.1f}-"
            f"{ips_config.vega.sufficiency_max_pct:.1f}%"
        ) in text

    def test_names_its_denominator(self, tmp_path: Path) -> None:
        """The metric divides by options *plus* underlying, not the book.

        On a tail hedge the equity leg dominates that denominator, so a
        reader assuming the option book alone would be out by orders of
        magnitude.
        """
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        text = _collect_text(self._panel(app))

        assert "options plus underlying" in text

    def test_says_it_describes_the_book_not_the_ladder(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        text = _collect_text(self._panel(app))

        assert "not the ladder above" in text

    def test_survives_an_unfinished_entry(self, tmp_path: Path) -> None:
        """No rungs typed must not take #4 off the page.

        The reading depends on no rung, so losing it with the ladder would
        re-open the regression this restores.
        """
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        text = _collect_text(self._panel(app, ""))

        assert "No rungs yet." in text
        assert "Vega sufficiency" in text

    def test_survives_a_book_with_no_underlying(
        self,
        tmp_path: Path,
    ) -> None:
        """Sizing raises without an underlying; this reading doesn't."""
        app = _app_with_ips(tmp_path)
        app.program_state.set_underlying_quantity(0.0)
        _add_starter_position(app.program_state)

        text = _collect_text(self._panel(app))

        assert "Vega sufficiency" in text


class TestNetDeltaReadout:
    """Part X #10's scalar, restored beside the underlying quantity."""

    def test_renders_with_the_underlying_quantity(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        readout = design._net_delta_readout(
            portfolio=app.program_state.portfolio
        )
        text = _collect_text(readout)

        assert "Net delta" in text
        assert (
            f"{app.program_state.portfolio.underlying_quantity:,.0f} shares"
            in text
        )

    def test_moves_when_the_book_changes(self, tmp_path: Path) -> None:
        """It has to track edits, or it silently goes stale after an add."""
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)
        before = _collect_text(
            design._net_delta_readout(portfolio=app.program_state.portfolio),
        )

        app.program_state.add_position(
            strike_price=4000.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=365),
            quantity=40,
            option_type=OptionType.PUT,
        )
        after = _collect_text(
            design._net_delta_readout(portfolio=app.program_state.portfolio),
        )

        assert after != before


class TestTotalUnderlyingValueReadout:
    """#324: BOOK zone surfaces total_underlying_value(), not a page copy."""

    def test_reconciles_with_the_domain_method(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        app.program_state.set_underlying_quantity(1_234.0)
        app.program_state.set_market(spot_price=4_567.0)
        portfolio = app.program_state.portfolio

        readout = design._total_underlying_value_readout(portfolio)
        text = _collect_text(readout)

        assert format_money(portfolio.total_underlying_value()) in text
        # Pinned against the domain method, not against quantity * spot
        # multiplied out again here — a page-side recomputation could
        # drift from total_underlying_value() and this test would never
        # notice.
        assert portfolio.total_underlying_value() == pytest.approx(
            1_234.0 * 4_567.0,
        )

    def test_moves_when_spot_changes(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        app.program_state.set_underlying_quantity(1_000.0)
        before = _collect_text(
            design._total_underlying_value_readout(app.program_state.portfolio),
        )

        app.program_state.set_market(spot_price=9_999.0)
        after = _collect_text(
            design._total_underlying_value_readout(app.program_state.portfolio),
        )

        assert after != before


def _add_starter_position(state: ProgramState) -> None:
    """Add the same one-leg book every EXPLORATION test builds against."""
    state.add_position(
        strike_price=4500.0,
        maturity_date=datetime.now(tz=UTC) + timedelta(days=180),
        quantity=10,
        option_type=OptionType.PUT,
    )


class TestVolatilityProfilePanel:
    """#260 — the book's volatility profile the EXPLORATION grids scale.

    Structural, like the vega term exposure panel, but (unlike it) there
    is no meaningful all-zero reading for an empty book, so it gates the
    same way spot/vol, time/price, and MC do.
    """

    @staticmethod
    def _panel(app: ProgramDashApp) -> Component:
        return design._render_volatility_profile_panel_logic(
            portfolio=app.program_state.portfolio,
        )

    def test_empty_book_shows_incomplete_message(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)

        assert "add a position" in _collect_text(self._panel(app)).lower()

    def test_renders_average_range_and_per_leg_skew(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        state.add_position(
            strike_price=4500.0,
            maturity_date=days_from_today(180),
            quantity=10,
            option_type=OptionType.PUT,
            volatility=0.30,
        )
        state.add_position(
            strike_price=4700.0,
            maturity_date=days_from_today(180),
            quantity=5,
            option_type=OptionType.CALL,
        )

        text = _collect_text(self._panel(app))

        assert "Vega-weighted average" in text
        assert "% of average" in text
        assert "30.00%" in text
        assert "PUT 4,500" in text
        assert "CALL 4,700" in text

    def test_recomputes_after_book_edit(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        app.program_state.portfolio.add_position(
            strike_price=4500.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=180),
            quantity=10,
            option_type=OptionType.PUT,
            volatility=0.30,
        )

        before = _collect_text(self._panel(app))

        app.program_state.portfolio.add_position(
            strike_price=4700.0,
            maturity_date=datetime.now(tz=UTC) + timedelta(days=180),
            quantity=5,
            option_type=OptionType.CALL,
            volatility=0.18,
        )

        after = _collect_text(self._panel(app))

        assert before != after
        assert "CALL 4,700" in after


class TestSpotVolPanel:
    """The spot x vol heatmap panel: proportional-vol basis, reactive."""

    def test_empty_book_shows_incomplete_message(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)

        panel = design._render_spot_vol_panel_logic(
            portfolio=app.program_state.portfolio,
            cache=app.scenario_cache,
            spot_pct=50.0,
            vol_pct=50.0,
            resolution=11,
            days_forward=0,
            metric="pnl",
        )

        assert "add a position" in _collect_text(panel).lower()

    def test_blank_dial_shows_incomplete_not_zeros(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        panel = design._render_spot_vol_panel_logic(
            portfolio=app.program_state.portfolio,
            cache=app.scenario_cache,
            spot_pct=None,
            vol_pct=50.0,
            resolution=11,
            days_forward=0,
            metric="pnl",
        )

        text = _collect_text(panel).lower()
        assert "required" in text

    def test_out_of_range_percent_renders_message_not_traceback(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        panel = design._render_spot_vol_panel_logic(
            portfolio=app.program_state.portfolio,
            cache=app.scenario_cache,
            spot_pct=250.0,  # -> 2.5 as a fraction, rejected by B0's guard
            vol_pct=50.0,
            resolution=11,
            days_forward=0,
            metric="pnl",
        )

        text = _collect_text(panel)
        assert "Traceback" not in text
        assert "fraction" in text.lower()

    def test_recomputes_on_metric_change(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        def _panel(metric: str) -> Component:
            return design._render_spot_vol_panel_logic(
                portfolio=app.program_state.portfolio,
                cache=app.scenario_cache,
                spot_pct=50.0,
                vol_pct=50.0,
                resolution=11,
                days_forward=0,
                metric=metric,
            )

        pnl_panel = _panel("pnl")
        vega_panel = _panel("vega")

        assert isinstance(vega_panel, dcc.Graph)
        assert (
            _unwrap_graph(pnl_panel).figure
            != _unwrap_graph(
                vega_panel,
            ).figure
        )

    def test_baseline_note_shown_for_pnl_not_for_greeks(
        self,
        tmp_path: Path,
    ) -> None:
        """#329: only "pnl" is baseline-relative -- "value" is absolute."""
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        def _panel(metric: str) -> Component:
            return design._render_spot_vol_panel_logic(
                portfolio=app.program_state.portfolio,
                cache=app.scenario_cache,
                spot_pct=50.0,
                vol_pct=50.0,
                resolution=11,
                days_forward=0,
                metric=metric,
            )

        pnl_text = _collect_text(_panel("pnl"))
        value_text = _collect_text(_panel("value"))
        vega_text = _collect_text(_panel("vega"))

        assert "today's spot" in pnl_text
        assert "today's spot" not in value_text
        assert "today's spot" not in vega_text


class TestTimePricePanel:
    """The time x price heatmap panel: cell annotations, reactive."""

    def test_empty_book_shows_incomplete_message(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)

        panel = design._render_time_price_panel_logic(
            portfolio=app.program_state.portfolio,
            cache=app.scenario_cache,
            spot_pct=50.0,
            num_time_steps=10,
            num_price_steps=13,
            metric="pnl",
        )

        assert "add a position" in _collect_text(panel).lower()

    def test_malformed_dial_shows_incomplete_not_zeros(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        panel = design._render_time_price_panel_logic(
            portfolio=app.program_state.portfolio,
            cache=app.scenario_cache,
            spot_pct=50.0,
            num_time_steps=None,
            num_price_steps=13,
            metric="pnl",
        )

        assert "required" in _collect_text(panel).lower()

    def test_recomputes_on_step_count_change(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        def _panel(num_price_steps: int) -> Component:
            return design._render_time_price_panel_logic(
                portfolio=app.program_state.portfolio,
                cache=app.scenario_cache,
                spot_pct=50.0,
                num_time_steps=10,
                num_price_steps=num_price_steps,
                metric="pnl",
            )

        narrow = _panel(5)
        wide = _panel(13)

        assert _unwrap_graph(narrow).figure != _unwrap_graph(wide).figure

    def test_baseline_note_shown_for_pnl_not_for_greeks(
        self,
        tmp_path: Path,
    ) -> None:
        """#329: same guard as the spot/vol panel's, on this panel too."""
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        def _panel(metric: str) -> Component:
            return design._render_time_price_panel_logic(
                portfolio=app.program_state.portfolio,
                cache=app.scenario_cache,
                spot_pct=50.0,
                num_time_steps=10,
                num_price_steps=13,
                metric=metric,
            )

        pnl_text = _collect_text(_panel("pnl"))
        vega_text = _collect_text(_panel("vega"))

        assert "today's spot" in pnl_text
        assert "today's spot" not in vega_text


class TestExplorationDialStacking:
    """#328: both heatmap panels' dials need /monitor's .dial-row fix.

    Structural equivalence to the known-working `/monitor` pattern
    (monitor.py:985) — no pixel diffing needed, since the CSS this
    depends on (deltadewa.css:141) is unchanged and already proven there.
    """

    def test_spot_vol_and_time_price_dials_share_one_dial_row(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)

        layout = design.render(app)

        rows = _find_all_by_class(layout, "dial-row")
        # One per panel with paired sliders: spot x vol, then time x price
        # (page.py's EXPLORATION zone order).
        assert len(rows) == 2
        spot_vol_row, time_price_row = rows

        assert (
            _find_component(spot_vol_row, "explore-spotvol-resolution")
            is not None
        )
        assert (
            _find_component(spot_vol_row, "explore-spotvol-days-forward")
            is not None
        )
        assert _find_component(time_price_row, "explore-time-steps") is not None
        assert (
            _find_component(time_price_row, "explore-price-steps") is not None
        )


class TestMcPanel:
    """The Monte Carlo distribution panel: scenario-local (B0 F6)."""

    def test_empty_book_shows_incomplete_message(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)

        panel = design._render_mc_panel_logic(
            portfolio=app.program_state.portfolio,
            num_paths=1_000,
            horizon_days=None,
            expected_return_pct=None,
            seed=42,
        )

        assert "add a position" in _collect_text(panel).lower()

    def test_renders_graph_and_stats(self, tmp_path: Path) -> None:
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        panel = design._render_mc_panel_logic(
            portfolio=app.program_state.portfolio,
            num_paths=2_000,
            horizon_days=None,
            expected_return_pct=None,
            seed=42,
        )

        text = _collect_text(panel).lower()
        assert "simulations" in text
        assert "probability of profit" in text
        assert "risk-neutral" in text


class TestVegaTermPanel:
    """Part X §14 — vega bucketed by maturity, a structural EXPLORATION view.

    Unlike the other EXPLORATION panels it prices nothing — it reads
    today's book Greeks — so an empty book is a real all-zero reading, not
    an incomplete-inputs message.
    """

    @staticmethod
    def _panel(app: ProgramDashApp) -> Component:
        assert app.ips_config is not None
        return design._render_vega_term_panel_logic(
            portfolio=app.program_state.portfolio,
            ips_config=app.ips_config,
        )

    def test_renders_bucketed_vega_for_multi_maturity_book(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        for days in (5, 200):
            state.add_position(
                strike_price=state.portfolio.spot_price,
                maturity_date=days_from_today(days),
                quantity=1,
                option_type=OptionType.PUT,
            )

        text = _collect_text(self._panel(app))

        assert "Total vega" in text
        assert "0-30 days" in text
        assert "181-365 days" in text

    def test_empty_book_renders_zeros_not_a_raise(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)

        text = _collect_text(self._panel(app))

        assert "Total vega $0 per vol point" in text
        assert "traceback" not in text.lower()


class TestMonteCarloContainment:
    """The MC panel never dirties state or autosaves (B0 F6)."""

    def test_exercising_dials_leaves_state_untouched(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        state = app.program_state
        _add_starter_position(state)
        portfolio = state.portfolio

        before_dirty = state.dirty
        before_files = set(tmp_path.iterdir())

        for paths, horizon, expected_return, seed in (
            (1_000, None, None, 42),
            (2_000, 30, None, 7),
            (1_500, 60, 8.0, None),
        ):
            design._render_mc_panel_logic(
                portfolio=portfolio,
                num_paths=paths,
                horizon_days=horizon,
                expected_return_pct=expected_return,
                seed=seed,
            )

        assert state.dirty == before_dirty
        assert set(tmp_path.iterdir()) == before_files


class TestScenarioCacheReuse:
    """The shared ScenarioGridCache hits on repeat dials, misses on resize.

    Pins the M2.1 cache-key fix directly: a spot/vol grid keys on
    resolution (via the array contents), so a "resize" must miss.
    """

    def test_hits_on_unchanged_dials_misses_after_resize(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)
        portfolio = app.program_state.portfolio

        call_count = {"n": 0}
        original = PortfolioAnalyzer.scenario_grid_spot_vol

        def _counting_scenario_grid_spot_vol(
            self: PortfolioAnalyzer,
            *args: object,
            **kwargs: object,
        ) -> object:
            call_count["n"] += 1
            return original(self, *args, **kwargs)

        monkeypatch.setattr(
            PortfolioAnalyzer,
            "scenario_grid_spot_vol",
            _counting_scenario_grid_spot_vol,
        )

        def _render(resolution: int) -> None:
            design._render_spot_vol_panel_logic(
                portfolio=portfolio,
                cache=app.scenario_cache,
                spot_pct=50.0,
                vol_pct=50.0,
                resolution=resolution,
                days_forward=0,
                metric="pnl",
            )

        _render(11)
        assert call_count["n"] == 1

        _render(11)  # unchanged book, unchanged dials -> cache hit
        assert call_count["n"] == 1

        _render(13)  # a resize -> cache miss
        assert call_count["n"] == 2


class TestExplorationBasisLabelling:
    """The zone header, boundary sentence, and /monitor link are present."""

    def test_zone_states_its_basis_and_links_to_monitor(
        self,
        tmp_path: Path,
    ) -> None:
        app = _app_with_ips(tmp_path)
        _add_starter_position(app.program_state)

        layout = design.render(app)
        exploration = _find_component(layout, "explore-spotvol-panel")
        assert exploration is not None

        text = _collect_text(layout)
        assert "basis: proportional vol" in text.lower()
        assert "different questions" in text.lower()
        assert "see the policy crash number on /monitor" in text.lower()


@dataclass
class DesignAppHandle:
    """Everything a design-page test needs: URL, state, and app handles."""

    url: str
    state: ProgramState
    app: ProgramDashApp
    export_dir: Path


@pytest.fixture
def design_app(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[DesignAppHandle]:
    """Boot a real /design app (real IPS, one starter position).

    Function-scoped, unlike ``test_monitor.py``'s module-scoped
    ``monitor_app`` — `/design`'s callbacks mutate the shared book, so a
    server shared across every test in this module would leak state
    between them.
    """
    export_dir = tmp_path_factory.mktemp("design_app")
    state = FlatFeedState.load(
        export_dir,
        ips_path=_EXAMPLE_IPS_YAML,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )
    state.add_position(
        strike_price=4500.0,
        maturity_date=datetime.now(tz=UTC) + timedelta(days=180),
        quantity=10,
        option_type=OptionType.PUT,
    )
    market_data = StaticProvider(spot_prices={"SPX": 5000.0}, vix=18.0)
    app = create_app(
        state=state,
        market_data=market_data,
        ips_config=state.ips_config,
    )

    server = make_server("127.0.0.1", 0, app.server)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield DesignAppHandle(
            url=f"http://127.0.0.1:{server.server_port}",
            state=state,
            app=app,
            export_dir=export_dir,
        )
    finally:
        server.shutdown()
        thread.join()


class TestRemoveConfirmDialog:
    """The one assertion that genuinely needs a browser.

    ``submit_n_clicks`` only increments once the browser's native
    confirm dialog is accepted — a direct Python call can't observe a
    dismissed dialog, so this is what "remove without confirm changes
    nothing" actually tests.
    """

    def test_dismissing_dialog_leaves_book_unchanged(
        self,
        page: Page,
        design_app: DesignAppHandle,
    ) -> None:
        page.on("dialog", lambda dialog: dialog.dismiss())

        page.goto(f"{design_app.url}/design", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector(
            ".position-table",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        before_count = len(design_app.state.portfolio.positions)
        page.click(".btn-remove")
        page.wait_for_timeout(500)

        assert len(design_app.state.portfolio.positions) == before_count
        assert page.locator(".position-table tbody tr").count() == before_count


def _fill_add_form(
    page: Page,
    *,
    strike: str,
    quantity: str,
    maturity: str,
) -> None:
    """Fill the add-position form's required fields.

    The premium and the fees are required since #446 (the form records the
    trade as an opening fill); ``0`` is a legal fee, so it is typed, not
    skipped. It waits for the form to be usable first (#513).
    """
    wait_until_usable(
        page,
        page.locator("#add-strike"),
        page.locator("#add-maturity"),
    )
    page.fill("#add-strike", strike)
    page.fill("#add-quantity", quantity)
    page.fill("#add-entry-premium", "50")
    page.fill("#add-fees", "0")
    page.fill("#add-maturity", maturity)
    page.keyboard.press(
        "Enter"
    )  # commits the typed date (dcc.DatePickerSingle)


class TestAddingTheSameValuesTwice:
    """The add form takes identical entries in a row (found in #446).

    The form used to blank its inputs by setting each ``value`` to ``None``
    from the server. A ``dcc.Input`` cleared that way keeps the last value
    the operator typed and ignores the next entry if it is the same, so a
    second lot with the same quantity read as "quantity is required". Now
    that fees are required and ``0`` is the usual answer, every second add
    would have failed. The form rebuilds its fields instead, and a rebuilt
    input has no memory.
    """

    def test_three_identical_adds_in_a_row_all_land(
        self,
        page: Page,
        design_app: DesignAppHandle,
    ) -> None:
        page.goto(f"{design_app.url}/design", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector("#add-strike", timeout=_PAGE_LOAD_TIMEOUT_MS)
        before_count = len(design_app.state.portfolio.positions)

        for added, strike in enumerate(("4500", "4600", "4700"), start=1):
            _fill_add_form(
                page,
                strike=strike,
                quantity="7",
                maturity=_MATURITY_STR,
            )
            page.click("#add-submit")
            # Wait for the outcome, not for the transient lock: a fast
            # server round trip can finish inside one poll of "disabled",
            # which made the old wait here flaky under load.
            deadline = time.monotonic() + 10
            while len(design_app.state.portfolio.positions) < (
                before_count + added
            ):
                assert time.monotonic() < deadline, page.inner_text(
                    "#mutation-status",
                )
                page.wait_for_timeout(50)
            # The strike was typed, so an empty one means the form was
            # rebuilt; the fieldset is open again for the next entry.
            page.wait_for_function(
                "document.getElementById('add-form-fieldset').disabled "
                "=== false && "
                "document.getElementById('add-strike').value === ''",
                timeout=5_000,
            )

        positions = design_app.state.portfolio.positions
        assert len(positions) == before_count + 3, page.inner_text(
            "#mutation-status",
        )
        assert {p.option.strike_price for p in positions[-3:]} == {
            4500.0,
            4600.0,
            4700.0,
        }


class TestAddPositionRace:
    """#387: typing during an in-flight submission must not be wiped.

    Needs a real browser — the race is a client-side DOM/timing question
    (what's in the fields when a deferred response's Outputs land), not
    something a direct ``_add_position_logic`` call can observe.
    """

    def test_typing_during_in_flight_submission_is_blocked_not_wiped(
        self,
        page: Page,
        design_app: DesignAppHandle,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        original_open_position = design_app.state.open_position

        def _slow_open_position(*args: object, **kwargs: object) -> object:
            time.sleep(1.0)
            return original_open_position(*args, **kwargs)

        monkeypatch.setattr(
            design_app.state,
            "open_position",
            _slow_open_position,
        )

        page.goto(f"{design_app.url}/design", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector("#add-strike", timeout=_PAGE_LOAD_TIMEOUT_MS)

        before_count = len(design_app.state.portfolio.positions)
        _fill_add_form(
            page,
            strike="4400",
            quantity="5",
            maturity=_MATURITY_STR,
        )
        page.click("#add-submit")

        # The whole form locks the instant the button is clicked — a
        # clientside callback, no server round trip (see book.py's
        # register()) — so there is no window in which a keystroke could
        # land ahead of the deferred response and then get overwritten by
        # it. Confirmed here rather than assumed: the fill below must be
        # refused while the fieldset is disabled.
        page.wait_for_function(
            "document.getElementById('add-form-fieldset').disabled === true",
            timeout=2_000,
        )
        assert page.locator("#add-strike").is_disabled()
        with pytest.raises(PlaywrightTimeoutError):
            page.fill("#add-strike", "4600", timeout=500)

        # Once the deferred response actually lands and the form re-opens,
        # typing and submitting a second position works normally — no
        # keystroke from the window above was ever at risk of being wiped,
        # because none could register during it.
        page.wait_for_function(
            "document.getElementById('add-form-fieldset').disabled === false",
            timeout=5_000,
        )
        _fill_add_form(
            page,
            strike="4600",
            quantity="7",
            maturity=_MATURITY_STR,
        )
        page.click("#add-submit")
        page.wait_for_function(
            "document.getElementById('add-form-fieldset').disabled === true",
            timeout=2_000,
        )
        page.wait_for_function(
            "document.getElementById('add-form-fieldset').disabled === false",
            timeout=5_000,
        )

        positions = design_app.state.portfolio.positions
        assert len(positions) == before_count + 2, page.inner_text(
            "#mutation-status",
        )
        strikes = {pos.option.strike_price for pos in positions[-2:]}
        assert strikes == {4400.0, 4600.0}

    def test_rapid_double_click_adds_only_one_position(
        self,
        page: Page,
        design_app: DesignAppHandle,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The issue's "incidentally fixes double-click" claim."""
        original_open_position = design_app.state.open_position

        def _slow_open_position(*args: object, **kwargs: object) -> object:
            time.sleep(1.0)
            return original_open_position(*args, **kwargs)

        monkeypatch.setattr(
            design_app.state,
            "open_position",
            _slow_open_position,
        )

        page.goto(f"{design_app.url}/design", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector("#add-strike", timeout=_PAGE_LOAD_TIMEOUT_MS)

        before_count = len(design_app.state.portfolio.positions)
        _fill_add_form(
            page,
            strike="4700",
            quantity="3",
            maturity=_MATURITY_STR,
        )
        page.click("#add-submit")
        # A rapid second click may land just before the clientside
        # callback's disable takes effect, or just after — either timing
        # is fine to tolerate here (Playwright's own actionability check
        # refuses it when it lands after; the outcome, not this timing,
        # is what the issue's acceptance criterion cares about).
        with contextlib.suppress(PlaywrightTimeoutError):
            page.click("#add-submit", timeout=300)

        page.wait_for_function(
            "document.getElementById('add-form-fieldset').disabled === false",
            timeout=5_000,
        )
        assert len(design_app.state.portfolio.positions) == before_count + 1


class TestImportUploadFromBrowser:
    """#325: the operator's-own-machine path — genuinely needs a browser.

    ``dcc.Upload``'s ``contents``/``filename`` are populated by the
    browser reading a real file the user picked; a direct
    ``_import_logic`` call (``TestImportSourcesAndExportFormat`` above)
    covers the decode/import logic once those strings exist, but not the
    browser-side plumbing that produces them in the first place.
    """

    def test_uploading_a_file_and_clicking_import_replaces_the_book(
        self,
        page: Page,
        design_app: DesignAppHandle,
        tmp_path: Path,
    ) -> None:
        upload_path = tmp_path / "upload_me.yaml"
        upload_path.write_text(
            "book:\n"
            "  contract_size: 100\n"
            "  symbol: UPLOADED\n"
            "  dividend_yield:\n"
            "    value: 0.015\n"
            "positions:\n"
            "  - option_type: PUT\n"
            "    strike_price: 4000.0\n"
            f'    maturity_date: "{_MATURITY.isoformat()}"\n'
            "    quantity: 2\n"
            "    exercise_style: EUROPEAN\n",
        )

        page.goto(f"{design_app.url}/design", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector("#import-upload", timeout=_PAGE_LOAD_TIMEOUT_MS)

        page.set_input_files(
            "#import-upload input[type=file]",
            str(upload_path),
        )
        page.wait_for_function(
            "document.getElementById('import-upload')"
            ".querySelector('input').files.length === 1",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        page.click("#import-submit")
        page.wait_for_function(
            "document.body.innerText.includes('Imported')",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        assert design_app.state.portfolio.symbol == "UPLOADED"
        assert len(design_app.state.portfolio.positions) == 1
        assert design_app.state.portfolio.positions[
            0
        ].option.strike_price == pytest.approx(4000.0)


class TestPlanningZoneRendersClientSide:
    """The PLANNING zone must render with no console error or traceback.

    Mirrors ``test_monitor.py``'s ``TestMonitorRenders.test_renders_cleanly``
    — a green code gate doesn't imply the live page renders.
    """

    def test_planning_zone_renders_cleanly(
        self,
        page: Page,
        design_app: DesignAppHandle,
    ) -> None:
        js_errors: list[str] = []
        page.on("pageerror", lambda exc: js_errors.append(str(exc)))

        page.goto(f"{design_app.url}/design", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector(".zone-planning", timeout=_PAGE_LOAD_TIMEOUT_MS)

        assert js_errors == []
        assert "Traceback" not in page.content()
        # 15 PLANNING panels + 5 EXPLORATION panels share the .panel class
        # (9c.3 replaced Pricing inputs, Pricing input provenance and the
        # Liquidity check with the one Market data panel). A count, not a
        # list, so a panel disappearing fails loudly; update it when a
        # panel is deliberately added or removed.
        assert page.locator(".panel").count() == 19
        assert page.locator("#plan-market-data-panel").count() == 1
        assert page.locator("#plan-book-changes-panel").count() == 1
        # Named explicitly because the count alone can't tell a lost panel
        # from a renamed one, and this panel closed a real regression.
        assert page.locator("#plan-convexity-cliff-panel").count() == 1
        # #258 split the roll plan (the decision) from the roll status
        # table (the evidence). Both must be present and distinct — the
        # count alone would be satisfied by either one twice.
        assert page.locator("#plan-roll-plan-panel").count() == 1
        assert page.locator("#plan-roll-panel").count() == 1
        assert page.locator("#plan-skew-beta-panel").count() == 1
        assert page.locator("#plan-ladder-composer-panel").count() == 1


class TestLadderComposerClientSide:
    """#410 (8d): the composer's callbacks work in a real browser.

    Dash wiring is where a pattern-matching Add button, a text input two
    callbacks care about, and a re-rendering table can fail silently: the
    unit tests call the render logic directly and cannot see any of it.
    """

    @staticmethod
    def _open(page: Page, design_app: DesignAppHandle) -> list[str]:
        design_app.state.set_underlying_quantity(1_000.0)
        js_errors: list[str] = []
        page.on("pageerror", lambda exc: js_errors.append(str(exc)))
        page.goto(f"{design_app.url}/design", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector(
            "#plan-ladder-composer-panel table",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        return js_errors

    def test_seeds_from_the_ips_and_shows_the_scorecard(
        self,
        page: Page,
        design_app: DesignAppHandle,
    ) -> None:
        js_errors = self._open(page, design_app)

        assert js_errors == []
        # config/ips.example.yaml states the handbook's 35/40/25 ladder.
        rungs = page.locator("#ladder-composer-rungs").input_value()
        assert [part.split("@")[0] for part in rungs.split(", ")] == [
            "20",
            "30",
            "40",
        ]
        panel = page.locator("#plan-ladder-composer-panel").inner_text()
        for expected in ("Current book", "This ladder", "Hedge efficiency"):
            assert expected in panel
        assert "Traceback" not in page.content()

    def test_add_button_appends_a_rung_and_rescores(
        self,
        page: Page,
        design_app: DesignAppHandle,
    ) -> None:
        js_errors = self._open(page, design_app)
        before = page.locator("#ladder-composer-rungs").input_value()
        assert before.count(",") == 2

        page.locator(".ladder-add-rung").first.click()

        page.wait_for_function(
            "document.getElementById('ladder-composer-rungs')"
            ".value.split(',').length === 4",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        # Four rung rows plus the ladder total row, re-scored.
        page.wait_for_function(
            "document.querySelectorAll('#plan-ladder-composer-panel "
            "table:first-of-type tbody tr').length === 5",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        assert js_errors == []

    def test_load_current_book_replaces_the_rungs(
        self,
        page: Page,
        design_app: DesignAppHandle,
    ) -> None:
        js_errors = self._open(page, design_app)

        page.get_by_role("button", name="Load current book").click()

        # The fixture's one starter position: 10 long puts, so one rung
        # weighted by its 10 contracts.
        page.wait_for_function(
            "document.getElementById('ladder-composer-rungs')"
            ".value.split(',').length === 1",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        assert (
            page.locator("#ladder-composer-rungs")
            .input_value()
            .endswith(
                ":10",
            )
        )
        assert js_errors == []


class TestExplorationZoneRendersClientSide:
    """The EXPLORATION zone must render with no console error or traceback.

    Mirrors ``TestPlanningZoneRendersClientSide`` above — a green code
    gate doesn't imply the live page (and its 3 Plotly graphs) renders.
    """

    def test_exploration_zone_renders_cleanly(
        self,
        page: Page,
        design_app: DesignAppHandle,
    ) -> None:
        js_errors: list[str] = []
        page.on("pageerror", lambda exc: js_errors.append(str(exc)))

        page.goto(f"{design_app.url}/design", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector(
            ".zone-exploration",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        page.wait_for_selector(
            "#explore-mc-panel .js-plotly-plot",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        assert js_errors == []
        assert "Traceback" not in page.content()
        assert page.locator(".zone-exploration .js-plotly-plot").count() == 3

    def test_dial_rows_establish_the_stacking_context(
        self,
        page: Page,
        design_app: DesignAppHandle,
    ) -> None:
        """#328: the CSS that closes the stacking-context gap actually applies.

        Structural coverage (``TestExplorationDialStacking``) confirms the
        markup matches `/monitor`'s known-working shape; this confirms the
        browser actually resolves ``.dial-row``'s ``position: relative`` +
        non-auto ``z-index`` on the live page, not just in the stylesheet.
        """
        page.goto(f"{design_app.url}/design", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector(
            ".zone-exploration .dial-row",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        computed = page.eval_on_selector_all(
            ".zone-exploration .dial-row",
            "els => els.map(el => {"
            "const s = getComputedStyle(el);"
            "return [s.position, s.zIndex];"
            "})",
        )

        assert len(computed) == 2
        for position, z_index in computed:
            assert position == "relative"
            assert z_index != "auto"


class TestPageFooter:
    """#359, applied here to match: the version stamp is the page's own
    last element.

    Previously nested inside the EXPLORATION zone, after the vega term
    exposure panel, styled identically to the surrounding financial
    prose. Now the true last child of the page, after every zone, in
    the same ``.page-footer`` style /monitor uses.
    """

    def test_footer_is_the_last_top_level_child(
        self,
        design_app: DesignAppHandle,
    ) -> None:
        layout = design.render(design_app.app)

        last_child = layout.children[-1]
        assert getattr(last_child, "className", None) == "page-footer"
        assert f"Running v{__version__}" in str(last_child)

    def test_footer_visible_on_page_load(
        self,
        page: Page,
        design_app: DesignAppHandle,
    ) -> None:
        page.goto(f"{design_app.url}/design", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector(".page-footer", timeout=_PAGE_LOAD_TIMEOUT_MS)
        assert page.locator(".page-footer").is_visible()


class TestIpsGateRendersClientSide:
    """With no IPS loaded, /design must show the no-policy state only."""

    def test_no_ips_shows_gate_and_no_editor(
        self,
        page: Page,
        live_app_url: str,
    ) -> None:
        page.goto(f"{live_app_url}/design", timeout=_PAGE_LOAD_TIMEOUT_MS)
        page.wait_for_selector(
            "#react-entry-point",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        content = page.content()
        assert "no ips policy" in content.lower()
        assert page.locator("#add-submit").count() == 0
        assert page.locator("#position-table").count() == 0


class TestTheLastChosenImportSourceWins:
    """#501, #502: one source is pending, it is named, and it is what's read."""

    def test_an_upload_empties_the_server_picker_and_is_named(self) -> None:
        picked, contents, filename, label = design.book._choose_logic(
            chose_upload=True,
            picked="/srv/exports/old.json",
            filename="mine.yaml",
        )

        assert picked is None
        assert contents is no_update
        assert filename is no_update
        assert label == "Selected: mine.yaml (uploaded)"

    def test_a_server_file_empties_the_upload_and_names_no_path(self) -> None:
        picked, contents, filename, label = design.book._choose_logic(
            chose_upload=False,
            picked="/srv/exports/other.json",
            filename="mine.yaml",
        )

        assert picked is no_update
        assert (contents, filename) == (None, None)
        assert label == "Selected: other.json (on the server)"

    def test_an_unsupported_upload_is_refused_when_chosen(self) -> None:
        picked, contents, filename, label = design.book._choose_logic(
            chose_upload=True,
            picked="/srv/exports/other.json",
            filename="book.csv",
        )

        # Nothing is left pending: an earlier choice must not stand in.
        assert (picked, contents, filename) == (None, None, None)
        assert "book.csv cannot be imported" in label.children

    def test_emptying_both_clears_the_label(self) -> None:
        *_, label = design.book._choose_logic(
            chose_upload=False,
            picked=None,
            filename=None,
        )

        assert label == ""

    def test_a_server_file_chosen_after_an_upload_is_the_one_imported(
        self,
        tmp_path: Path,
    ) -> None:
        state = _app_with_ips(tmp_path).program_state
        other = _write_other_export(tmp_path)
        _, contents, filename, _ = design.book._choose_logic(
            chose_upload=False,
            picked=str(other),
            filename="stale_upload.json",
        )

        _, status, *_ = design._import_logic(
            confirm=False,
            source_path=str(other),
            upload_contents=contents,
            upload_filename=filename,
            pending_source=None,
            version=0,
            state=state,
        )

        assert state.portfolio.symbol == "OTHER"
        assert status.children == "Imported import_me.json: 1 lot."

    def test_in_the_browser_the_second_choice_is_imported(
        self,
        page: Page,
        design_app: DesignAppHandle,
        tmp_path: Path,
    ) -> None:
        upload = tmp_path / "upload_me.yaml"
        upload.write_text(
            "book:\n"
            "  contract_size: 100\n"
            "  symbol: UPLOADED\n"
            "  dividend_yield:\n"
            "    value: 0.015\n"
            "positions:\n"
            "  - option_type: PUT\n"
            "    strike_price: 4000.0\n"
            f'    maturity_date: "{_MATURITY.isoformat()}"\n'
            "    quantity: 2\n"
            "    exercise_style: EUROPEAN\n",
        )
        record = BookRecord(symbol="OTHER", legs=())
        PortfolioSerializer(
            export_dir=design_app.export_dir,
        ).export_to_json(record, filename="server_side.json")

        page.goto(f"{design_app.url}/design", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector("#import-upload", timeout=_PAGE_LOAD_TIMEOUT_MS)
        shows = (
            "(text) => document.getElementById('import-selected')"
            ".innerText.includes(text)"
        )

        # Through the file dialog, as a person does: the same file twice
        # must register the second time too.
        with page.expect_file_chooser() as chooser:
            page.click("#import-upload button")
        chooser.value.set_files(str(upload))
        page.wait_for_function(
            shows,
            arg="upload_me.yaml",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        page.click("#import-submit")
        page.wait_for_function(
            "document.body.innerText.includes('Imported upload_me.yaml')",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        # The label stops naming a file that is no longer pending.
        page.wait_for_function(
            "document.getElementById('import-selected').innerText === ''",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        assert design_app.state.portfolio.symbol == "UPLOADED"

        # Through the file dialog, as a person does: the same file twice
        # must register the second time too.
        with page.expect_file_chooser() as chooser:
            page.click("#import-upload button")
        chooser.value.set_files(str(upload))
        page.wait_for_function(
            shows,
            arg="upload_me.yaml",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        page.click("#import-source-picker")
        page.get_by_text("server_side.json").first.click()
        page.wait_for_function(
            shows,
            arg="server_side.json",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        page.click("#import-submit")
        page.wait_for_function(
            "document.body.innerText.includes('Imported server_side.json')",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )

        assert design_app.state.portfolio.symbol == "OTHER"

    def test_in_the_browser_import_waits_for_the_choice_to_register(
        self,
        page: Page,
        design_app: DesignAppHandle,
        tmp_path: Path,
    ) -> None:
        """A quick click must not import the file chosen before (#501).

        Dash holds a callback back for a pending input, not a pending state,
        so until the earlier upload is cleared both choices are still held.
        """
        upload = tmp_path / "upload_me.yaml"
        upload.write_text(
            "book:\n"
            "  contract_size: 100\n"
            "  symbol: UPLOADED\n"
            "  dividend_yield:\n"
            "    value: 0.015\n"
            "positions:\n"
            "  - option_type: PUT\n"
            "    strike_price: 4000.0\n"
            f'    maturity_date: "{_MATURITY.isoformat()}"\n'
            "    quantity: 2\n"
            "    exercise_style: EUROPEAN\n",
        )
        PortfolioSerializer(
            export_dir=design_app.export_dir,
        ).export_to_json(
            BookRecord(symbol="OTHER", legs=()),
            filename="server_side.json",
        )
        page.goto(f"{design_app.url}/design", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector("#import-upload", timeout=_PAGE_LOAD_TIMEOUT_MS)
        with page.expect_file_chooser() as chooser:
            page.click("#import-upload button")
        chooser.value.set_files(str(upload))
        page.wait_for_function(
            "document.getElementById('import-selected')"
            ".innerText.includes('upload_me.yaml')",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        page.wait_for_load_state("networkidle")
        before = design_app.state.portfolio.symbol

        held: list[Route] = []

        def _hold_the_choice(route: Route) -> None:
            body = route.request.post_data_json
            if body["changedPropIds"] == ["import-source-picker.value"]:
                held.append(route)
            else:
                route.continue_()

        page.route("**/_dash-update-component*", _hold_the_choice)
        page.click("#import-source-picker")
        page.get_by_text("server_side.json").first.click()
        page.wait_for_timeout(500)
        assert held, "the choice was not intercepted"

        # A person's click, while the choice is still in flight.
        page.evaluate("document.getElementById('import-submit').click()")
        page.wait_for_timeout(1500)
        assert design_app.state.portfolio.symbol == before
        assert page.is_disabled("#import-submit")
        assert page.is_disabled("#import-confirm-submit")

        for route in held:
            route.continue_()
        page.wait_for_function(
            "!document.getElementById('import-submit').disabled",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        page.click("#import-submit")
        page.wait_for_function(
            "document.body.innerText.includes('Imported server_side.json')",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        assert design_app.state.portfolio.symbol == "OTHER"

    def test_in_the_browser_an_unsupported_file_stays_refused(
        self,
        page: Page,
        design_app: DesignAppHandle,
        tmp_path: Path,
    ) -> None:
        """Clearing the upload must not wipe the refusal it just wrote."""
        upload = tmp_path / "book.csv"
        upload.write_text("not,a,book\n")
        page.goto(f"{design_app.url}/design", timeout=_PAGE_LOAD_TIMEOUT_MS)
        open_sections(page)
        page.wait_for_selector("#import-upload", timeout=_PAGE_LOAD_TIMEOUT_MS)

        with page.expect_file_chooser() as chooser:
            page.click("#import-upload button")
        chooser.value.set_files(str(upload))
        page.wait_for_function(
            "document.getElementById('import-selected')"
            ".innerText.includes('book.csv cannot be imported')",
            timeout=_PAGE_LOAD_TIMEOUT_MS,
        )
        # Long enough for a second run of the callback to have landed.
        page.wait_for_timeout(1_500)

        refusal = page.inner_text("#import-selected")
        assert "book.csv cannot be imported" in refusal
