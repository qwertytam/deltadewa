"""``python -m deltadewa.upgrade_to_4``: the one-time 3.x converter."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.persistence import PortfolioSerializer
from deltadewa.portfolio.book_record import (
    BookRecord,
    DividendYield,
    LegRecord,
    Override,
)
from deltadewa.reporting.weekly_snapshot import WeeklySnapshot
from deltadewa.upgrade_to_4 import (
    BACKUP_DIR_NAME,
    NOT_RECORDED,
    convert_book,
    convert_snapshot,
    main,
)
from tests.test_reporting.test_weekly_snapshot import _snapshot

if TYPE_CHECKING:
    from pathlib import Path

_STAMP = datetime(2026, 11, 2, 15, tzinfo=UTC)
_PINNED_SPOT = 5123.0
_PINNED_IV = 0.2345
_FIRST = date(2026, 11, 9)
_WEEK = timedelta(days=7)


def _record() -> BookRecord:
    return BookRecord(
        legs=(
            LegRecord(
                position_id="long",
                option_type=OptionType.PUT,
                strike_price=4150.0,
                maturity_date=datetime(2027, 6, 18, tzinfo=UTC),
                quantity=10,
                contract_size=100,
                exercise_style=ExerciseStyle.EUROPEAN,
                volatility_override=Override(_PINNED_IV, _STAMP, reason="x"),
            ),
        ),
        dividend_yield=DividendYield(0.013, _STAMP),
        spot_override=Override(_PINNED_SPOT, _STAMP, reason="x"),
    )


def _book_3x(export_dir: Path, record: BookRecord | None = None) -> Path:
    """Save a book as 3.x wrote it: no override states a reason."""
    path = PortfolioSerializer(export_dir).export_to_json(
        record if record is not None else _record(),
        "program_state.json",
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    data["metadata"]["version"] = "3.0"
    for pin in (
        data["book"]["spot_override"],
        *(lot["volatility_override"] for lot in data["positions"]),
    ):
        if pin is not None:
            del pin["reason"]
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


def _snapshot_3x(export_dir: Path, as_of: date, first: date) -> Path:
    """Write the fields the converter reads, as 3.x named them."""
    weekly = export_dir / "reports" / "weekly"
    weekly.mkdir(parents=True, exist_ok=True)
    path = weekly / f"snapshot-{as_of.isoformat()}.json"
    path.write_text(
        json.dumps(
            {"as_of": as_of.isoformat(), "first_as_of": first.isoformat()},
        ),
        encoding="utf-8",
    )
    return path


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def no_snapshot_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip loading the stub snapshots; the full loader is tested below."""
    monkeypatch.setattr(
        "deltadewa.upgrade_to_4.WeeklySnapshot.from_json_dict",
        lambda _data: None,
    )


class TestBooks:
    def test_every_override_gets_a_reason(self, tmp_path: Path) -> None:
        data = _read(_book_3x(tmp_path))

        converted = convert_book(data)

        assert converted["book"]["spot_override"]["reason"] == NOT_RECORDED
        (lot,) = converted["positions"]
        assert lot["volatility_override"]["reason"] == NOT_RECORDED
        assert converted["metadata"]["version"] == "4.0"
        assert "reason" not in data["book"]["spot_override"]

    def test_a_book_with_no_override_is_left_alone(
        self,
        tmp_path: Path,
    ) -> None:
        record = BookRecord(dividend_yield=DividendYield(0.013, _STAMP))
        data = _read(_book_3x(tmp_path, record))

        assert convert_book(data) == data

    def test_the_converted_book_loads(self, tmp_path: Path) -> None:
        path = _book_3x(tmp_path)

        assert main(["--export-dir", str(tmp_path), "--write"]) == 0

        loaded = PortfolioSerializer(tmp_path).import_from_json(path)
        assert loaded["record"].spot_override.reason == NOT_RECORDED
        assert loaded["record"].spot_override.value == pytest.approx(
            _PINNED_SPOT,
        )


class TestSnapshots:
    def test_a_converted_file_loads_with_the_new_reader(
        self,
        tmp_path: Path,
    ) -> None:
        data = _snapshot().to_json_dict()
        data["as_of"] = _FIRST.isoformat()
        data.pop("carry_since")
        data["first_as_of"] = _FIRST.isoformat()
        weekly = tmp_path / "reports" / "weekly"
        weekly.mkdir(parents=True)
        path = weekly / f"snapshot-{_FIRST.isoformat()}.json"
        path.write_text(json.dumps(data), encoding="utf-8")

        assert main(["--export-dir", str(tmp_path), "--write"]) == 0

        loaded = WeeklySnapshot.from_json_dict(_read(path))
        assert loaded.carry_since == _FIRST - _WEEK

    def test_the_first_total_starts_a_week_before_the_first_run(self) -> None:
        converted = convert_snapshot(
            {"as_of": "2026-11-16", "first_as_of": _FIRST.isoformat()},
            [_FIRST, _FIRST + _WEEK],
        )

        assert converted["carry_since"] == (_FIRST - _WEEK).isoformat()
        assert "first_as_of" not in converted

    def test_a_restarted_total_starts_at_the_week_before_the_restart(
        self,
    ) -> None:
        before = _FIRST - timedelta(days=21)

        converted = convert_snapshot(
            {"as_of": _FIRST.isoformat(), "first_as_of": _FIRST.isoformat()},
            [before - _WEEK, before, _FIRST],
        )

        assert converted["carry_since"] == before.isoformat()

    def test_a_converted_snapshot_is_left_alone(self) -> None:
        data = {
            "as_of": "2026-11-16",
            "carry_since": "2026-11-02",
            "history_records": {"marks": 3, "events": 1, "decisions": 0},
        }

        assert convert_snapshot(data, []) == data

    def test_a_snapshot_with_no_history_count_gains_none(self) -> None:
        """No 3.x digest counted the history's records (#445)."""
        converted = convert_snapshot(
            {"as_of": "2026-11-16", "first_as_of": _FIRST.isoformat()},
            [_FIRST],
        )

        assert converted["history_records"] is None

    def test_a_file_of_neither_form_is_refused(self) -> None:
        with pytest.raises(KeyError):
            convert_snapshot({"as_of": "2026-11-16"}, [])


@pytest.mark.usefixtures("no_snapshot_check")
class TestTheRun:
    def test_a_dry_run_writes_nothing_and_says_what_it_would(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        book = _book_3x(tmp_path)
        week = _snapshot_3x(tmp_path, _FIRST, _FIRST)
        before = (book.read_text(), week.read_text())

        assert main(["--export-dir", str(tmp_path)]) == 0

        out = capsys.readouterr().out
        assert "overrides with no reason: 2" in out
        assert "would convert: 2 file(s)" in out
        assert "Dry run: nothing was written" in out
        assert (book.read_text(), week.read_text()) == before
        assert not (tmp_path / BACKUP_DIR_NAME).exists()

    def test_it_never_prints_a_figure(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _book_3x(tmp_path)

        main(["--export-dir", str(tmp_path), "--write"])

        out = capsys.readouterr().out
        for figure in ("5123", "5,123", "0.2345", "4150"):
            assert figure not in out

    def test_the_originals_are_backed_up(self, tmp_path: Path) -> None:
        book = _book_3x(tmp_path)
        week = _snapshot_3x(tmp_path, _FIRST, _FIRST)
        originals = (book.read_text(), week.read_text())

        main(["--export-dir", str(tmp_path), "--write"])

        backup = tmp_path / BACKUP_DIR_NAME
        assert (backup / book.name).read_text() == originals[0]
        assert (backup / week.relative_to(tmp_path)).read_text() == originals[1]

    def test_a_second_run_changes_nothing(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _book_3x(tmp_path)
        _snapshot_3x(tmp_path, _FIRST, _FIRST)
        main(["--export-dir", str(tmp_path), "--write"])
        capsys.readouterr()

        assert main(["--export-dir", str(tmp_path), "--write"]) == 0

        assert "converted: 0 file(s)" in capsys.readouterr().out

    def test_one_unreadable_file_means_nothing_is_written(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        book = _book_3x(tmp_path)
        week = _snapshot_3x(tmp_path, _FIRST, _FIRST)
        week.write_text('{"as_of": "2026-11-09"}', encoding="utf-8")
        before = book.read_text()

        assert main(["--export-dir", str(tmp_path), "--write"]) == 1

        out = capsys.readouterr().out
        assert "PROBLEM: reports/weekly/" in out
        assert "Nothing was written" in out
        assert book.read_text() == before

    def test_a_yaml_book_with_an_override_is_named(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        (tmp_path / "held.yaml").write_text(
            "book:\n  spot_override: {value: 5123, set_at: 2026-11-02}\n"
            "positions: []\n",
            encoding="utf-8",
        )
        (tmp_path / "clean.yaml").write_text(
            "book:\n  spot_override: null\npositions: []\n",
            encoding="utf-8",
        )

        main(["--export-dir", str(tmp_path)])

        out = capsys.readouterr().out
        assert "held.yaml" in out
        assert "clean.yaml" not in out

    def test_a_missing_exports_directory_is_a_problem(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert main(["--export-dir", str(tmp_path / "none")]) == 1
        assert "PROBLEM" in capsys.readouterr().out
