"""``python -m deltadewa.upgrade_to_3``: the one-time 2.x converter (9c.3).

The files here are written in the shapes 2.x wrote them, with invented
figures chosen so the output can be checked never to print one.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from deltadewa.constants import ExerciseStyle
from deltadewa.history_store import HistoryStore
from deltadewa.persistence import PortfolioSerializer
from deltadewa.reporting.weekly_snapshot import WeeklySnapshot
from deltadewa.upgrade_to_3 import (
    BACKUP_DIR_NAME,
    convert_book,
    convert_history_record,
    convert_snapshot,
    main,
)

#: Figures no output line may ever contain.
_SECRET_SPOT = 5432.1
_SECRET_VOL = 0.2718

_STAMP = "2026-11-02T10:00:00-05:00"
_TERMS = {
    "option_type": "PUT",
    "strike": 4000.0,
    "expiry": "2027-12-17",
    "contract_size": 100,
    "exercise_style": "EUROPEAN",
}


def _book(**market: object) -> dict[str, Any]:
    parameters: dict[str, Any] = {
        "spot_price": _SECRET_SPOT,
        "volatility": 0.19,
        "risk_free_rate": 0.04,
        "dividend_yield": 0.013,
        "underlying_quantity": 1000.0,
        "symbol": "SPX",
        "contract_size": 100,
        "spot_as_of": _STAMP,
        "risk_free_rate_as_of": _STAMP,
        "dividend_yield_as_of": "2026-10-01T09:00:00",
        "spot_override": False,
    }
    parameters.update(market)
    return {
        "metadata": {
            "exported_at": "2026-11-20T12:00:00+00:00",
            "version": "1.0",
            "written_by": "app",
        },
        "market_parameters": parameters,
        "positions": [
            _position("a", volatility_override=True),
            _position("b", volatility_override=False),
        ],
        "risk_metrics": {"total_value": 1.0},
        "session_changelog": [],
    }


def _position(position_id: str, **changes: object) -> dict[str, Any]:
    position: dict[str, Any] = {
        "position_id": position_id,
        "option_type": "PUT",
        "strike_price": 4000.0,
        "maturity_date": "2027-12-17T00:00:00+00:00",
        "quantity": 10,
        "contract_size": 100,
        "exercise_style": "EUROPEAN",
        "volatility": _SECRET_VOL,
        "custom_volatility": True,
        "volatility_override": False,
        "volatility_as_of": _STAMP,
        "liquidity": None,
        "greeks": {"delta": -0.1},
        "price": 12.0,
        "position_value": 12_000.0,
        "entry_spot": None,
        "entry_date": None,
        "entry_premium": None,
        "structure_id": None,
    }
    position.update(changes)
    return position


def _leg_mark(position_id: str, origin: str | None) -> dict[str, Any]:
    leg = {
        "position_id": position_id,
        "terms": _TERMS,
        "quantity": 10,
        "volatility": 0.2,
        "volatility_as_of": _STAMP,
        "price_per_share": 12.0,
        "value": 12_000.0,
        "expired_unsettled": False,
    }
    if origin is not None:
        leg["volatility_origin"] = origin
    return leg


def _mark(*origins: str | None) -> dict[str, Any]:
    return {
        "schema": 1,
        "record": "mark",
        "mark_date": "2026-11-13",
        "marked_at": "2026-11-13T22:00:00+00:00",
        "written_by": "weekly_report",
        "basis": "MODEL",
        "spot": 5000.0,
        "spot_as_of": _STAMP,
        "risk_free_rate": 0.04,
        "dividend_yield": 0.013,
        "underlying_quantity": 1000.0,
        "legs": [
            _leg_mark(f"lot-{index}", origin)
            for index, origin in enumerate(origins)
        ],
        "is_opening": True,
    }


def _fill() -> dict[str, Any]:
    return {
        "schema": 1,
        "record": "fill",
        "event_id": "e1",
        "kind": "OPEN",
        "trade_date": "2026-11-16",
        "recorded_at": "2026-11-16T12:00:00+00:00",
        "written_by": "app",
        "position_id": "lot-0",
        "terms": _TERMS,
        "quantity": 10,
        "price_per_share": 12.0,
        "fees": 6.5,
        "reason": None,
        "roll_id": None,
        "supersedes": None,
        "note": None,
    }


def _snapshot() -> dict[str, Any]:
    """A 2.x weekly snapshot: the 3.0.0 keys, renamed back to 2.x's."""
    return {
        "as_of": "2026-11-16",
        "first_as_of": "2026-11-02",
        "data_quality": "STALE",
        "data_quality_alarm": False,
        "carry_pct_of_notional": 0.9,
        "within_budget": True,
        "convexity_pct": 12.0,
        "payoff_vs_premium": 8.0,
        "meets_target": True,
        "vix": 18.0,
        "skew_percentile": 50.0,
        "regime_label": "NORMAL",
        "hedge_cost_verdict": "FAIR",
        "decision_verdict": "MAINTAIN",
        "worst_roll_verdict": "HOLD",
        "worst_roll_leg": None,
        "worst_roll_reason": None,
        "expired_leg_count": 0,
        "rally_status": "OK",
        "worst_rally_pct": None,
        "ips_compliance_all_pass": True,
        "ips_compliance_rows": [["Annual carry cost", True]],
        "premium_paid_point_in_time": 100.0,
        "cumulative_carry_cost": 10.0,
        "skew_lookback_days": 1260,
        "worst_roll_action": None,
        "roll_now_legs": [],
    }


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _lines(*records: dict[str, Any]) -> str:
    return "".join(json.dumps(record) + "\n" for record in records)


@pytest.fixture
def exports(tmp_path: Path) -> Path:
    """A 2.x exports directory."""
    root = tmp_path / "exports"
    _write(
        root / "program_state.json",
        json.dumps(_book(spot_override=True)),
    )
    _write(root / "designexport.json", json.dumps(_book()))
    _write(root / ".backup-heartbeat-status.json", '{"failed_at": "x"}')
    _write(root / "history" / "events.jsonl", _lines(_fill()))
    _write(
        root / "history" / "marks.jsonl",
        _lines(_mark("ENTERED", "FALLBACK", None, "FETCHED", "OVERRIDE")),
    )
    _write(
        root / "reports" / "weekly" / "snapshot-2026-11-16.json",
        json.dumps(_snapshot()),
    )
    return root


def _contents(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


class TestADryRun:
    def test_it_changes_nothing_and_says_what_it_would(
        self,
        exports: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        before = _contents(exports)

        assert main(["--export-dir", str(exports)]) == 0

        out = capsys.readouterr().out
        assert _contents(exports) == before
        assert "would convert: 5 file(s)" in out
        assert "history/marks.jsonl" in out
        assert "Dry run: nothing was written" in out

    def test_a_yaml_export_is_named_as_not_converted(
        self,
        exports: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The picker lists YAML books too; none is converted or judged."""
        _write(exports / "designexport.yaml", "positions: []\n")

        assert main(["--export-dir", str(exports), "--write"]) == 0

        out = capsys.readouterr().out
        assert "not converted: 1 YAML file(s)" in out
        assert "  designexport.yaml" in out
        assert (exports / "designexport.yaml").read_text() == "positions: []\n"

    def test_with_no_yaml_nothing_is_said_of_it(
        self,
        exports: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        main(["--export-dir", str(exports)])

        assert "YAML" not in capsys.readouterr().out

    def test_it_lists_the_policy_keys_to_change(
        self,
        exports: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        main(["--export-dir", str(exports)])

        out = capsys.readouterr().out
        assert "ips.yaml is not edited" in out
        assert "pricing_feed.adopt" in out
        assert "review.dividend_yield_max_age_days" in out

    def test_it_never_prints_a_figure(
        self,
        exports: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        main(["--export-dir", str(exports), "--write"])

        out = capsys.readouterr().out
        assert str(_SECRET_SPOT) not in out
        assert str(_SECRET_VOL) not in out


class TestWrite:
    def test_every_file_loads_with_the_new_readers(
        self,
        exports: Path,
    ) -> None:
        assert main(["--export-dir", str(exports), "--write"]) == 0

        serializer = PortfolioSerializer(exports)
        record = serializer.import_from_json(
            exports / "program_state.json",
            default_exercise_style=ExerciseStyle.EUROPEAN,
        )["record"]
        assert record.dividend_yield.value == pytest.approx(0.013)
        assert record.spot_override is not None
        assert record.spot_override.value == pytest.approx(_SECRET_SPOT)
        assert record.legs[0].volatility_override is not None
        assert record.legs[1].volatility_override is None
        history = HistoryStore(exports / "history").load()
        assert len(history.fills) == 1
        assert history.marks[0].priced_session is None
        WeeklySnapshot.from_json_dict(
            json.loads(
                (
                    exports / "reports" / "weekly" / "snapshot-2026-11-16.json"
                ).read_text(encoding="utf-8"),
            ),
        )

    def test_a_persons_number_in_a_mark_reads_typed(
        self,
        exports: Path,
    ) -> None:
        main(["--export-dir", str(exports), "--write"])

        (mark,) = HistoryStore(exports / "history").load().marks
        assert [leg.volatility_origin for leg in mark.legs] == [
            "TYPED",
            "TYPED",
            "TYPED",
            "FETCHED",
            "OVERRIDE",
        ]
        assert mark.hedge_value == pytest.approx(60_000.0)

    def test_the_old_snapshot_grades_read_unknown(
        self,
        exports: Path,
    ) -> None:
        main(["--export-dir", str(exports), "--write"])

        data = json.loads(
            (
                exports / "reports" / "weekly" / "snapshot-2026-11-16.json"
            ).read_text(encoding="utf-8"),
        )
        assert data["feed_alarm"] is None
        # 2.x priced every lot, so it left none out.
        assert data["unpriced_lots"] == 0
        assert data["market_readings_quality"] is None
        assert "data_quality" not in data

    def test_the_originals_are_backed_up(self, exports: Path) -> None:
        before = _contents(exports)

        main(["--export-dir", str(exports), "--write"])

        backup = exports / BACKUP_DIR_NAME
        saved = _contents(backup)
        assert set(saved) == {
            "program_state.json",
            "designexport.json",
            "history/events.jsonl",
            "history/marks.jsonl",
            "reports/weekly/snapshot-2026-11-16.json",
        }
        assert all(saved[name] == before[name] for name in saved)

    def test_a_second_run_changes_nothing(
        self,
        exports: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        main(["--export-dir", str(exports), "--write"])
        converted = _contents(exports)
        capsys.readouterr()

        assert main(["--export-dir", str(exports), "--write"]) == 0

        assert _contents(exports) == converted
        assert "converted: 0 file(s)" in capsys.readouterr().out


class TestItRefusesRatherThanGuess:
    @pytest.mark.parametrize(
        ("name", "text"),
        [
            ("history/marks.jsonl", '{"schema": 1, "record": "mar'),
            ("history/events.jsonl", '{"schema": 7}\n'),
            (
                "reports/weekly/snapshot-2026-11-16.json",
                '{"as_of": "2026-11-16"}',
            ),
            (
                "program_state.json",
                '{"market_parameters": {}, "positions": [], "metadata": {}}',
            ),
        ],
        ids=["torn history", "unknown schema", "bad snapshot", "1.x book"],
    )
    def test_one_unreadable_file_means_nothing_is_written(
        self,
        exports: Path,
        capsys: pytest.CaptureFixture[str],
        name: str,
        text: str,
    ) -> None:
        _write(exports / name, text)
        before = _contents(exports)

        assert main(["--export-dir", str(exports), "--write"]) == 1

        out = capsys.readouterr().out
        assert _contents(exports) == before
        assert f"PROBLEM: {name}" in out
        assert "Nothing was written" in out

    def test_a_missing_exports_directory_is_a_problem(
        self,
        tmp_path: Path,
    ) -> None:
        assert main(["--export-dir", str(tmp_path / "none")]) == 1


class TestTheConverters:
    def test_a_naive_stamp_is_read_as_utc(self) -> None:
        converted = convert_book(_book())

        assert converted["book"]["dividend_yield"]["confirmed_at"] == (
            "2026-10-01T09:00:00+00:00"
        )

    def test_a_pin_with_no_stamp_takes_the_export_time(self) -> None:
        converted = convert_book(
            _book(spot_override=True, spot_as_of=None),
        )

        assert converted["book"]["spot_override"] == {
            "value": _SECRET_SPOT,
            "set_at": "2026-11-20T12:00:00+00:00",
            "reviewed_at": None,
        }

    def test_a_converted_book_is_left_alone(self) -> None:
        once = convert_book(_book())

        assert convert_book(once) == once

    def test_a_schema_two_record_is_left_alone(self) -> None:
        once = convert_history_record(_mark("ENTERED"))

        assert convert_history_record(once) == once


class TestTheRollKeysReplaceTheLabels:
    """9c.4: ``roll_now_legs`` named a type and a strike; keys name a lot."""

    @staticmethod
    def _old(legs: list[str] | None) -> dict[str, Any]:
        data = _snapshot()
        data["roll_now_legs"] = legs
        return data

    def test_a_week_with_none_at_roll_now_stays_none(self) -> None:
        """That was recorded, and it ends every run."""
        converted = convert_snapshot(self._old([]))

        assert converted["roll_now_keys"] == []
        assert "roll_now_legs" not in converted

    def test_a_week_with_a_leg_at_roll_now_becomes_not_recorded(self) -> None:
        """A label cannot be turned into the lot it meant."""
        converted = convert_snapshot(self._old(["PUT 4150"]))

        assert converted["roll_now_keys"] is None

    def test_not_recorded_stays_not_recorded(self) -> None:
        assert convert_snapshot(self._old(None))["roll_now_keys"] is None

    def test_no_earlier_week_gets_a_breach_reading(self) -> None:
        converted = convert_snapshot(self._old([]))

        assert converted["breach_readings"] == []

    def test_a_converted_snapshot_is_left_alone(self) -> None:
        once = convert_snapshot(self._old(["PUT 4150"]))

        assert convert_snapshot(once) == once

    def test_the_converted_file_loads_as_a_snapshot(self) -> None:
        snapshot = WeeklySnapshot.from_json_dict(
            convert_snapshot(self._old([])),
        )

        assert snapshot.roll_now_keys == ()
