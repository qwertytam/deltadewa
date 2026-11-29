"""The one-off 2.0.0 conversion of a 1.x host's saved files (#527).

Every file here is invented. Each kind of snapshot file a 1.x host can hold is
built by deleting, from a file the current writer produced, the keys that
kind's writer did not write yet. Each must convert to a file the strict reader
loads, and that reads back as 1.x's reader read the original (recorded below,
from that reader, before it was removed).
"""

from __future__ import annotations

import dataclasses
import json
from datetime import date
from typing import TYPE_CHECKING, Any

import pytest

from deltadewa.reporting.weekly_snapshot import WeeklySnapshot
from deltadewa.upgrade_to_2 import (
    BACKUP_DIR_NAME,
    SnapshotKind,
    convert_book,
    convert_snapshot,
    main,
    snapshot_kind,
)

if TYPE_CHECKING:
    from pathlib import Path

#: A snapshot as the current writer saves it, for an invented book.
CURRENT = WeeklySnapshot(
    as_of=date(2026, 9, 6),
    first_as_of=date(2026, 8, 9),
    data_quality="STALE",
    data_quality_alarm=False,
    carry_pct_of_notional=1.2,
    within_budget=True,
    convexity_pct=14.0,
    payoff_vs_premium=7.5,
    meets_target=True,
    vix=21.0,
    skew_percentile=0.6,
    regime_label="NORMAL",
    hedge_cost_verdict="FAIR",
    decision_verdict="HOLD",
    worst_roll_verdict="REVIEW",
    worst_roll_leg="PUT 4,100",
    worst_roll_reason="inside the review window",
    expired_leg_count=1,
    rally_status="MONITOR",
    worst_rally_pct=6.0,
    ips_compliance_all_pass=False,
    ips_compliance_rows=(("Annual carry cost", True), ("Vega", None)),
    premium_paid_point_in_time=250_000.0,
    cumulative_carry_cost=12_000.0,
    skew_lookback_days=1260,
    worst_roll_action="ROLL NOW",
    roll_now_legs=("PUT 4,100", "PUT 3,900"),
)

#: The keys each older writer had not yet written.
_ADDED_IN_0_10 = ("roll_now_legs",)
_ADDED_BEFORE_0_10 = (*_ADDED_IN_0_10, "worst_roll_action")
_ADDED_BY_389 = (
    "worst_roll_leg",
    "worst_roll_reason",
    "expired_leg_count",
    "rally_status",
    "worst_rally_pct",
)


def _as_1x(snapshot: WeeklySnapshot = CURRENT) -> dict[str, Any]:
    """Return *snapshot* as a 1.x writer saved it: under ``payoff_ratio``."""
    data = snapshot.to_json_dict()
    data["payoff_ratio"] = data.pop("payoff_vs_premium")
    return data


def _without(data: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: value for key, value in data.items() if key not in keys}


#: Each kind of file, and what 1.x's reader read from it.
_KINDS: dict[str, tuple[dict[str, Any], SnapshotKind, WeeklySnapshot]] = {
    "1.x": (_as_1x(), SnapshotKind.V1, CURRENT),
    "0.10.0, worst leg at ROLL NOW": (
        _without(_as_1x(), _ADDED_IN_0_10),
        SnapshotKind.V0_10,
        dataclasses.replace(CURRENT, roll_now_legs=("PUT 4,100",)),
    ),
    "0.10.0, another action": (
        _without(
            _as_1x(dataclasses.replace(CURRENT, worst_roll_action="ROLL BY")),
            _ADDED_IN_0_10,
        ),
        SnapshotKind.V0_10,
        dataclasses.replace(
            CURRENT,
            worst_roll_action="ROLL BY",
            roll_now_legs=(),
        ),
    ),
    "before 0.10.0": (
        _without(_as_1x(), _ADDED_BEFORE_0_10),
        SnapshotKind.OLDER,
        dataclasses.replace(
            CURRENT,
            worst_roll_action=None,
            roll_now_legs=None,
        ),
    ),
    "before #389": (
        _without(_as_1x(), (*_ADDED_BEFORE_0_10, *_ADDED_BY_389)),
        SnapshotKind.OLDER,
        dataclasses.replace(
            CURRENT,
            worst_roll_leg=None,
            worst_roll_reason=None,
            expired_leg_count=0,
            rally_status="UNAVAILABLE",
            worst_rally_pct=None,
            worst_roll_action=None,
            roll_now_legs=None,
        ),
    ),
    "before 8c": (
        _without(
            _as_1x(),
            (*_ADDED_BEFORE_0_10, *_ADDED_BY_389, "skew_lookback_days"),
        ),
        SnapshotKind.OLDER,
        dataclasses.replace(
            CURRENT,
            worst_roll_leg=None,
            worst_roll_reason=None,
            expired_leg_count=0,
            rally_status="UNAVAILABLE",
            worst_rally_pct=None,
            worst_roll_action=None,
            roll_now_legs=None,
            skew_lookback_days=252,
        ),
    ),
    "before #398": (
        _without(
            _as_1x(),
            (
                *_ADDED_BEFORE_0_10,
                *_ADDED_BY_389,
                "skew_lookback_days",
                "data_quality_alarm",
            ),
        ),
        SnapshotKind.OLDER,
        dataclasses.replace(
            CURRENT,
            data_quality_alarm=True,
            worst_roll_leg=None,
            worst_roll_reason=None,
            expired_leg_count=0,
            rally_status="UNAVAILABLE",
            worst_rally_pct=None,
            worst_roll_action=None,
            roll_now_legs=None,
            skew_lookback_days=252,
        ),
    ),
}


class TestEachKindOfFile:
    """Every kind a 1.x host can hold converts and reads as it did."""

    @pytest.mark.parametrize("name", list(_KINDS))
    def test_it_is_recognised(self, name: str) -> None:
        old, kind, _ = _KINDS[name]

        assert snapshot_kind(old) is kind

    @pytest.mark.parametrize("name", list(_KINDS))
    def test_it_reads_back_as_1x_read_it(self, name: str) -> None:
        old, _, read_by_1x = _KINDS[name]

        converted = convert_snapshot(old)

        assert WeeklySnapshot.from_json_dict(converted) == read_by_1x

    @pytest.mark.parametrize("name", list(_KINDS))
    def test_a_converted_file_is_left_as_it_is(self, name: str) -> None:
        converted = convert_snapshot(_KINDS[name][0])

        assert snapshot_kind(converted) is SnapshotKind.CURRENT
        assert convert_snapshot(converted) == converted

    def test_the_original_is_not_changed(self) -> None:
        old = _without(_as_1x(), _ADDED_BEFORE_0_10)
        before = json.dumps(old, sort_keys=True)

        convert_snapshot(old)

        assert json.dumps(old, sort_keys=True) == before

    def test_a_file_the_current_writer_saved_is_already_converted(
        self,
    ) -> None:
        data = CURRENT.to_json_dict()

        assert snapshot_kind(data) is SnapshotKind.CURRENT
        assert convert_snapshot(data) == data


def _export_dir(tmp_path: Path, files: dict[str, dict[str, Any]]) -> Path:
    weekly = tmp_path / "exports" / "reports" / "weekly"
    weekly.mkdir(parents=True)
    for name, data in files.items():
        (weekly / name).write_text(json.dumps(data), encoding="utf-8")
    return tmp_path / "exports"


def _files(export_dir: Path) -> dict[str, str]:
    return {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted((export_dir / "reports" / "weekly").iterdir())
    }


class TestTheCommand:
    """A dry run writes nothing; --write backs up, converts and checks."""

    def _old_host(self, tmp_path: Path) -> Path:
        return _export_dir(
            tmp_path,
            {
                "snapshot-2026-08-09.json": _KINDS["before #398"][0],
                "snapshot-2026-08-16.json": _KINDS["0.10.0, another action"][0],
                "snapshot-2026-08-23.json": _KINDS["1.x"][0],
            },
        )

    def test_a_dry_run_writes_nothing(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        export_dir = self._old_host(tmp_path)
        before = _files(export_dir)

        code = main(["--export-dir", str(export_dir)])

        assert code == 0
        assert _files(export_dir) == before
        assert not (export_dir / BACKUP_DIR_NAME).exists()
        out = capsys.readouterr().out
        assert "snapshots: 3 file(s)" in out
        assert "would convert: 3 file(s)" in out

    def test_write_converts_backs_up_and_checks(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        export_dir = self._old_host(tmp_path)
        before = _files(export_dir)

        code = main(["--export-dir", str(export_dir), "--write"])

        assert code == 0
        backup = export_dir / BACKUP_DIR_NAME / "reports" / "weekly"
        assert {
            path.name: path.read_text(encoding="utf-8")
            for path in sorted(backup.iterdir())
        } == before
        for text in _files(export_dir).values():
            WeeklySnapshot.from_json_dict(json.loads(text))
        assert "converted: 3 file(s)" in capsys.readouterr().out

    def test_a_second_run_changes_nothing_and_keeps_the_backup(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        export_dir = self._old_host(tmp_path)
        originals = _files(export_dir)
        main(["--export-dir", str(export_dir), "--write"])
        converted = _files(export_dir)
        capsys.readouterr()

        code = main(["--export-dir", str(export_dir), "--write"])

        assert code == 0
        assert _files(export_dir) == converted
        backup = export_dir / BACKUP_DIR_NAME / "reports" / "weekly"
        assert {
            path.name: path.read_text(encoding="utf-8")
            for path in sorted(backup.iterdir())
        } == originals
        assert "converted: 0 file(s)" in capsys.readouterr().out

    def test_a_file_it_cannot_read_stops_every_write(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        export_dir = self._old_host(tmp_path)
        broken = export_dir / "reports" / "weekly" / "snapshot-2026-08-30.json"
        broken.write_text("{not json", encoding="utf-8")
        before = _files(export_dir)

        code = main(["--export-dir", str(export_dir), "--write"])

        assert code == 1
        assert _files(export_dir) == before
        out = capsys.readouterr().out
        assert "PROBLEM: snapshot-2026-08-30.json" in out
        assert "Nothing was written" in out

    def test_the_output_names_no_value(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        export_dir = self._old_host(tmp_path)

        main(["--export-dir", str(export_dir), "--write"])

        out = capsys.readouterr().out
        for value in ("4,100", "250000", "12000", "21.0", "STALE"):
            assert value not in out


def _book_1x(**position: Any) -> dict[str, Any]:
    """An invented book in the oldest shape a 1.x reader accepted."""
    return {
        "market_parameters": {
            "spot_price": 100.0,
            "volatility": 0.25,
            "risk_free_rate": 0.04,
            "dividend_yield": 0.01,
            "underlying_quantity": 50.0,
            "contract_size": 100,
        },
        "positions": [
            {
                "option_type": "put",
                "strike": 90.0,
                "maturity": "2030-06-21T00:00:00+00:00",
                "qty": 3,
                "exercise_style": "european",
                **position,
            },
        ],
        "risk_metrics": {"underlying_quantity": 60.0},
    }


#: What 1.x's reader read from :func:`_book_1x`, field by field.
_BOOK_READ_BY_1X: dict[str, Any] = {
    "underlying_quantity": 60.0,
    "symbol": "UNKNOWN",
    "spot_override": False,
    "stamps": (None, None, None),
    "strike": 90.0,
    "maturity": "2030-06-21",
    "quantity": 3,
    "option_type": "PUT",
    "volatility": 0.25,
    "volatility_override": False,
    "entry": (None, None, None),
    "structure_id": None,
    "volatility_as_of": None,
    "liquidity": None,
}


def _read(path: Path) -> dict[str, Any]:
    from deltadewa.constants import ExerciseStyle
    from deltadewa.persistence import PortfolioSerializer

    book = PortfolioSerializer(path.parent).import_from_json(
        path,
        default_exercise_style=ExerciseStyle.EUROPEAN,
    )["portfolio"]
    (leg,) = book.positions
    return {
        "underlying_quantity": book.underlying_quantity,
        "symbol": book.get_symbol(),
        "spot_override": book.spot_override,
        "stamps": (
            book.stamps.spot_as_of,
            book.stamps.risk_free_rate_as_of,
            book.stamps.dividend_yield_as_of,
        ),
        "strike": leg.option.strike_price,
        "maturity": leg.option.maturity_date.date().isoformat(),
        "quantity": leg.quantity,
        "option_type": leg.option.option_type.value,
        "volatility": leg.option.volatility,
        "volatility_override": leg.volatility_override,
        "entry": (leg.entry_spot, leg.entry_date, leg.entry_premium),
        "structure_id": leg.structure_id,
        "volatility_as_of": leg.volatility_as_of,
        "liquidity": leg.liquidity,
    }


class TestBooks:
    """A book a 1.x reader accepted converts and reads as it did."""

    def test_the_oldest_shape_reads_back_as_1x_read_it(
        self,
        tmp_path: Path,
    ) -> None:
        path = tmp_path / "program_state.json"
        path.write_text(json.dumps(convert_book(_book_1x())))

        assert _read(path) == _BOOK_READ_BY_1X

    def test_a_converted_book_is_left_as_it_is(self) -> None:
        converted = convert_book(_book_1x())

        assert convert_book(converted) == converted

    def test_the_current_name_wins_over_the_old_one(self) -> None:
        converted = convert_book(_book_1x(strike_price=95.0))

        (position,) = converted["positions"]
        assert position["strike_price"] == pytest.approx(95.0)
        assert "strike" not in position

    def test_a_book_this_version_saved_is_unchanged(
        self,
        tmp_path: Path,
    ) -> None:
        path = tmp_path / "program_state.json"
        path.write_text(json.dumps(convert_book(_book_1x())))
        from deltadewa.constants import ExerciseStyle
        from deltadewa.persistence import PortfolioSerializer
        from deltadewa.reporting.audit import PortfolioLogger

        serializer = PortfolioSerializer(tmp_path)
        book = serializer.import_from_json(
            path,
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )["portfolio"]
        saved = serializer.export_to_json(
            book,
            PortfolioLogger(name="t"),
            filename="saved.json",
        )
        data = json.loads(saved.read_text())

        assert convert_book(data) == data

    def test_the_command_converts_books_and_leaves_other_json(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        export_dir = _export_dir(tmp_path, {})
        (export_dir / "program_state.json").write_text(json.dumps(_book_1x()))
        other = export_dir / ".backup-heartbeat-status.json"
        other.write_text(json.dumps({"failed": False}))

        code = main(["--export-dir", str(export_dir), "--write"])

        assert code == 0
        assert _read(export_dir / "program_state.json") == _BOOK_READ_BY_1X
        assert json.loads(other.read_text()) == {"failed": False}
        backup = export_dir / BACKUP_DIR_NAME / "program_state.json"
        assert json.loads(backup.read_text()) == _book_1x()
        assert "books: 1 file(s), 1 not yet in the 2.0.0 format" in (
            capsys.readouterr().out
        )
