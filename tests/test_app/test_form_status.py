"""Where `/design`'s forms report, and what Import says (#499, #503).

Every file, name and figure here is invented.
"""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING, Any

import pytest
from dash import no_update

from deltadewa import history_store
from deltadewa.app.pages.design import book, trades

from ..test_state_history import _order
from .test_design_trades import _app

if TYPE_CHECKING:
    from pathlib import Path


def _shown(text: str) -> dict[str, Any]:
    """Return a status line as the browser sends it back."""
    return {"props": {"children": text}, "type": "Div"}


class TestAStatusAfterAnEdit:
    @pytest.mark.parametrize(
        "text",
        ["Fees is required.", "Review the trade below, then confirm it."],
    )
    def test_a_refusal_or_a_prompt_is_cleared(self, text: str) -> None:
        assert trades.status_after_edit(_shown(text)) is None

    def test_what_was_recorded_stays(self) -> None:
        """Confirming rebuilds the fields, which counts as an edit."""
        shown = _shown("Recorded: Close 4 of 10 contracts.")
        assert trades.status_after_edit(shown) is no_update

    def test_an_empty_line_is_left_empty(self) -> None:
        assert trades.status_after_edit(None) is None


def _import(
    tmp_path: Path,
    *,
    upload: tuple[str, bytes] | None = None,
    path: str | None = None,
) -> str:
    state = _app(tmp_path).program_state
    contents = None
    if upload is not None:
        encoded = base64.b64encode(upload[1]).decode("ascii")
        contents = f"data:text/plain;base64,{encoded}"
    version, status, _pending, _hidden = book._import_logic(
        confirm=False,
        source_path=path,
        upload_contents=contents,
        upload_filename=None if upload is None else upload[0],
        pending_source=None,
        version=3,
        state=state,
    )
    assert version is no_update
    said = str(status.children)
    assert str(tmp_path) not in said
    return said


class TestImportSaysTheFileNameAndNeverAServerPath:
    def test_malformed_yaml_names_the_line_once(self, tmp_path: Path) -> None:
        said = _import(tmp_path, upload=("mine.yaml", b"book:\n  - [\n"))

        assert said.startswith("mine.yaml is not valid YAML: ")
        assert "at line " in said
        assert said.count("mine.yaml") == 1

    def test_malformed_json_names_the_line(self, tmp_path: Path) -> None:
        said = _import(tmp_path, upload=("mine.json", b'{"book": ,}'))

        assert said.startswith("mine.json is not valid JSON: ")
        assert "at line 1" in said

    def test_a_file_that_is_not_a_book(self, tmp_path: Path) -> None:
        said = _import(tmp_path, upload=("notes.yaml", b"a: 1\n"))

        assert said.startswith("Not a portfolio file: notes.yaml ")

    def test_an_unsupported_format(self, tmp_path: Path) -> None:
        said = _import(tmp_path, upload=("notes.txt", b"hello"))

        assert said == "Unsupported file format: notes.txt"

    def test_a_server_file_that_cannot_be_read(self, tmp_path: Path) -> None:
        said = _import(tmp_path, path=str(tmp_path / "gone.yaml"))

        assert said == "gone.yaml could not be read."

    def _importable(self, tmp_path: Path) -> tuple[Any, Path]:
        """Return a saved state and a file it can import."""
        state = _app(tmp_path).program_state
        state.open_position(_order(2))
        source = state.export_snapshot("mine.yaml", fmt="yaml")
        return state, source

    def _run(self, state: Any, source: Path) -> tuple[Any, str]:
        version, status, _pending, _hidden = book._import_logic(
            confirm=False,
            source_path=str(source),
            upload_contents=None,
            upload_filename=None,
            pending_source=None,
            version=3,
            state=state,
        )
        said = str(status.children)
        assert str(source.parent) not in said
        return version, said

    def test_a_save_that_fails_says_the_book_did_change(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state, source = self._importable(tmp_path)

        def _disk_full() -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(state, "_mutate_and_save", _disk_full)
        version, said = self._run(state, source)

        assert version == 4
        assert said.startswith("mine.yaml was imported but could not be saved")

    def test_a_history_write_that_fails_is_not_called_a_read_failure(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state, source = self._importable(tmp_path)
        before = state.record

        def _disk_full(*_args: object, **_kwargs: object) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(history_store, "_append_lines", _disk_full)
        version, said = self._run(state, source)

        assert state.record is before
        assert version is no_update
        assert said == "mine.yaml was not imported: No space left on device."
