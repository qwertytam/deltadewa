"""Tests for ``python -m deltadewa.history_cli`` and ``take_mark`` (#313).

The history starts once, at the opening mark; at most one mark per program
date; a mark is never stamped with a date other than the one it was priced
on.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from deltadewa.constants import ExerciseStyle, OptionType
from deltadewa.formatters.values import format_date
from deltadewa.history_cli import main, take_mark
from deltadewa.state import ProgramState
from tests.clock_helpers import days_from_today
from tests.history_builders import mark
from tests.state_helpers import FlatFeedState, patch_flat_state

_IPS = "missing-ips.yaml"
_EXAMPLE = str(
    Path(__file__).parent.parent / "config" / "ips.example.yaml",
)


def _load(export_dir: Path) -> ProgramState:
    return FlatFeedState.load(
        export_dir,
        ips_path=export_dir / _IPS,
        default_exercise_style=ExerciseStyle.EUROPEAN,
        examples_dir=export_dir / "no-examples",
    )


@pytest.fixture
def state(tmp_path: Path) -> ProgramState:
    """A state holding one long put."""
    loaded = _load(tmp_path)
    loaded.add_position(
        strike_price=4150.0,
        maturity_date=days_from_today(365),
        quantity=10,
        option_type=OptionType.PUT,
    )
    return loaded


@pytest.fixture(autouse=True)
def _cli_on_flat_figures(monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI loads its own state: price it with no feed."""
    patch_flat_state(monkeypatch, "deltadewa.history_cli", spot=5000.0)


def _cli(export_dir: Path, command: str) -> int:
    return main(
        [
            command,
            "--export-dir",
            str(export_dir),
            "--ips-path",
            str(export_dir / _IPS),
        ],
    )


class TestTakeMark:
    """One mark per program date; only an opening mark starts the history."""

    def test_first_mark_opens_the_history(self, state: ProgramState) -> None:
        """Nothing recorded yet: this mark is where the history starts."""
        outcome = take_mark(state, written_by="test", opening=True)
        assert outcome.written
        assert outcome.mark is not None
        assert outcome.mark.is_opening
        assert outcome.mark.written_by == "test"
        assert "starts here" in outcome.message
        assert state.history is not None
        assert state.history.history_start == outcome.mark.mark_date

    def test_same_day_keeps_the_first(self, state: ProgramState) -> None:
        """A boundary is computed once and reused, not recomputed."""
        first = take_mark(state, written_by="test", opening=True)
        state.set_market(spot_price=4000.0)
        second = take_mark(state, written_by="test", opening=False)
        assert not second.written
        assert second.mark == first.mark
        assert "kept the" in second.message

    def test_other_report_date_takes_no_mark(
        self,
        state: ProgramState,
    ) -> None:
        """The book is priced today; it cannot be marked as of last week."""
        book_date = state.portfolio.valuation_date.date()
        outcome = take_mark(
            state,
            written_by="test",
            opening=True,
            as_of=book_date - timedelta(days=7),
        )
        assert outcome.mark is None
        assert not outcome.written
        assert f"priced on {format_date(book_date)}" in outcome.message
        assert state.history is not None
        assert not state.history.exists() or not state.history.load().marks

    def test_no_store_is_an_error(self, state: ProgramState) -> None:
        """A state built without a store cannot be marked silently."""
        state._history = None  # simulate a directly-built state
        with pytest.raises(RuntimeError, match="no history store"):
            take_mark(state, written_by="test", opening=True)

    def test_a_routine_mark_never_starts_the_history(
        self,
        state: ProgramState,
    ) -> None:
        """9d.3 (#445): a lost marks file must not restart the history."""
        outcome = take_mark(state, written_by="test", opening=False)

        assert outcome.mark is None
        assert not outcome.written
        assert "has no marks" in outcome.message
        assert "history_cli init" in outcome.message
        assert "do not run init" in outcome.message
        assert state.history is not None
        assert not state.history.load().marks

    def test_an_opening_mark_is_refused_once_started(
        self,
        state: ProgramState,
    ) -> None:
        """A second opening mark is refused, said, and writes nothing."""
        first = take_mark(state, written_by="test", opening=True)
        assert first.mark is not None

        again = take_mark(state, written_by="test", opening=True)

        assert again.mark is None
        assert not again.written
        assert (
            f"already started on {format_date(first.mark.mark_date)}"
            in again.message
        )


class TestCli:
    """``init``, ``mark`` and ``status``."""

    def test_status_before_start(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Before init, status says how to start rather than inventing data."""
        assert _cli(tmp_path, "status") == 0
        assert "has not started. Run" in capsys.readouterr().out

    def test_status_with_trades_and_no_mark_says_what_check_says(
        self,
        state: ProgramState,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """#608: ``check`` calls this NO MARK, so ``status`` does too."""
        assert state.history is not None

        assert _cli(tmp_path, "status") == 20

        out = capsys.readouterr().out
        assert "NO MARK in marks.jsonl" in out
        assert "never started with history_cli init" in out

    def test_init_once(
        self,
        state: ProgramState,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Init writes the opening mark; a second init is refused."""
        assert state.history is not None
        assert _cli(tmp_path, "init") == 0
        assert "starts here" in capsys.readouterr().out
        assert _cli(tmp_path, "init") == 1
        assert "already started" in capsys.readouterr().err
        assert len(state.history.load().marks) == 1

    def test_status_after_init(
        self,
        state: ProgramState,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """One mark: a start date, and no carry figure yet."""
        assert state.history is not None
        _cli(tmp_path, "init")
        _write_snapshot(tmp_path, marks=1)
        capsys.readouterr()
        assert _cli(tmp_path, "status") == 0
        out = capsys.readouterr().out
        start = state.history.history_start
        assert f"No position history before {format_date(start)}." in out
        assert "not yet measurable (one mark)" in out
        assert "Lots reconcile with the history." in out

    def test_mark_is_idempotent_per_day(
        self,
        state: ProgramState,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """``mark`` twice on one day keeps one mark."""
        assert state.history is not None
        assert _cli(tmp_path, "init") == 0
        capsys.readouterr()
        assert _cli(tmp_path, "mark") == 0
        assert _cli(tmp_path, "mark") == 0
        assert "kept the" in capsys.readouterr().out
        assert len(state.history.load().marks) == 1

    def test_mark_before_init_is_refused(
        self,
        state: ProgramState,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """``mark`` never starts the history; it says to run ``init``."""
        assert state.history is not None
        assert _cli(tmp_path, "mark") == 1
        assert "history_cli init" in capsys.readouterr().out
        assert not state.history.load().marks

    def test_status_names_a_torn_line_and_does_not_trace_back(
        self,
        state: ProgramState,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """#598: a half-written last line is named, and the exit is non-zero."""
        assert _cli(tmp_path, "init") == 0
        assert state.history is not None
        with state.history.marks_path.open("a", encoding="utf-8") as handle:
            handle.write('{"schema": 2, "record": "ma')
        capsys.readouterr()

        assert _cli(tmp_path, "status") == 20

        out = capsys.readouterr().out
        assert f"{state.history.marks_path}:2:" in out
        assert "restore it from the offsite backup (RUNBOOK §7)" in out


class TestStatusListsEveryReasonSinceInception:
    """The digest names five and says ``status`` lists them all (#446)."""

    def test_a_reason_outside_the_latest_period_is_listed(self) -> None:
        from datetime import date
        from types import SimpleNamespace

        from deltadewa.history_cli import _status_lines
        from deltadewa.portfolio.history import FillKind, PositionHistory
        from tests.history_builders import fill, leg, mark

        d0, d1, d2 = date(2026, 11, 7), date(2026, 11, 14), date(2026, 11, 21)
        history = PositionHistory(
            recorded_fills=(
                fill(FillKind.OPEN, "b", 5, 4.0, day=d1, fees=None),
            ),
            marks=(
                mark(d0, is_opening=True),
                mark(d1, (leg("b", 5, 4.0),)),
                mark(d2, (leg("b", 5, 3.0),)),
            ),
        )
        state = SimpleNamespace(
            history=SimpleNamespace(load=lambda: history),
            record=SimpleNamespace(legs=()),
        )

        lines = _status_lines(state)  # type: ignore[arg-type]

        text = "\n".join(lines)
        assert "Latest period 14 Nov 2026 to 21 Nov 2026" in text
        assert "NOT reconcilable" in text  # the since-inception line
        assert "Since 7 Nov 2026: NOT reconcilable (1 reason)" in text
        assert "Period 7 Nov 2026 to 14 Nov 2026: NOT reconcilable:" in text
        assert text.count("fees not captured") == 1

    def test_every_broken_period_is_listed_under_its_dates(self) -> None:
        """#603: not only the latest one's."""
        from datetime import date, timedelta
        from types import SimpleNamespace

        from deltadewa.history_cli import _status_lines
        from deltadewa.portfolio.history import FillKind, PositionHistory
        from tests.history_builders import fill, leg, mark

        days = [date(2026, 11, 7) + timedelta(weeks=n) for n in range(4)]
        history = PositionHistory(
            recorded_fills=tuple(
                fill(FillKind.OPEN, name, 1, 4.0, day=day, fees=None)
                for name, day in (("b", days[1]), ("c", days[2]))
            ),
            marks=(
                mark(days[0], is_opening=True),
                mark(days[1], (leg("b", 1, 4.0),)),
                mark(days[2], (leg("b", 1, 4.0), leg("c", 1, 4.0))),
                mark(days[3], (leg("b", 1, 3.0), leg("c", 1, 3.0))),
            ),
        )
        state = SimpleNamespace(
            history=SimpleNamespace(load=lambda: history),
            record=SimpleNamespace(legs=()),
        )

        text = "\n".join(_status_lines(state))  # type: ignore[arg-type]

        d = [format_date(day) for day in days]
        assert f"Period {d[0]} to {d[1]}: NOT reconcilable:" in text
        assert f"Period {d[1]} to {d[2]}: NOT reconcilable:" in text
        assert f"Latest period {d[2]} to {d[3]}:" in text
        assert f"Since {d[0]}: NOT reconcilable (2 reasons)." in text


class TestStatusSaysWhatTheSurfacesSay:
    """9d.4: ``status`` withholds what the headline withholds, and lists the
    re-pricings the figure includes."""

    @staticmethod
    def _text(history: object) -> str:
        from types import SimpleNamespace

        from deltadewa.history_cli import _status_lines

        state = SimpleNamespace(
            history=SimpleNamespace(load=lambda: history),
            record=SimpleNamespace(legs=()),
        )
        return "\n".join(_status_lines(state))  # type: ignore[arg-type]

    def test_a_mark_that_left_a_lot_out_prints_no_amount(self) -> None:
        import dataclasses
        from datetime import date

        from deltadewa.portfolio.history import PositionHistory
        from tests.history_builders import leg, mark

        unpriced = dataclasses.replace(
            leg("b", 5, 4.0),
            volatility=None,
            price_per_share=None,
            value=None,
        )
        history = PositionHistory(
            marks=(
                mark(date(2026, 11, 7), (leg("b", 5, 4.0),), is_opening=True),
                mark(date(2026, 11, 14), (unpriced,)),
            ),
        )

        text = self._text(history)

        assert "not measured (a lot was unpriced at a mark)" in text
        assert "gross" not in text

    def test_the_repricings_in_the_span_are_listed(self) -> None:
        from datetime import date

        from deltadewa.portfolio.history import PositionHistory
        from tests.history_builders import leg, mark

        history = PositionHistory(
            marks=(
                mark(
                    date(2026, 11, 7),
                    (leg("a", 10, 10.0, origin="FILL"),),
                    is_opening=True,
                ),
                mark(
                    date(2026, 11, 14),
                    (leg("a", 10, 9.0, origin="FETCHED"),),
                ),
                mark(
                    date(2026, 11, 21),
                    (leg("a", 10, 8.0, origin="FETCHED"),),
                ),
            ),
        )

        text = self._text(history)

        assert "Re-pricings in the span since inception" in text
        assert "its IV changed source from its fill price to the feed" in text


class TestCheck:
    """``check`` (9d.3, #445): the backup reads its exit code."""

    def test_a_whole_history_exits_zero(
        self,
        state: ProgramState,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert _cli(tmp_path, "init") == 0
        _write_snapshot(tmp_path, marks=1)
        capsys.readouterr()

        assert _cli(tmp_path, "check") == 0
        out = capsys.readouterr().out
        assert "whole and up to date" in out
        assert "no policy loaded" in out

    def test_with_no_snapshot_it_never_says_whole(
        self,
        state: ProgramState,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """#602: exit 0 (nothing degrades), but the gap is said."""
        assert _cli(tmp_path, "init") == 0
        capsys.readouterr()

        assert _cli(tmp_path, "check") == 0
        out = capsys.readouterr().out
        assert (
            "LOSS UNCHECKED: cannot check for lost records: no readable "
            "snapshot"
        ) in out
        assert "whole" not in out

    def test_an_unreadable_file_is_damage(
        self,
        state: ProgramState,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert _cli(tmp_path, "init") == 0
        assert state.history is not None
        with state.history.marks_path.open("a", encoding="utf-8") as handle:
            handle.write('{"kind": "MARK", "mark_d')
        capsys.readouterr()

        assert _cli(tmp_path, "check") == 20
        out = capsys.readouterr().out
        assert "UNREADABLE in marks.jsonl" in out
        assert "restore it from the offsite backup" in out

    def test_a_snapshot_that_could_not_be_read_is_said_and_exits_zero(
        self,
        state: ProgramState,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert _cli(tmp_path, "init") == 0
        weekly = tmp_path / "reports" / "weekly"
        weekly.mkdir(parents=True)
        (weekly / "snapshot-torn.json").write_text("{")
        capsys.readouterr()

        assert _cli(tmp_path, "check") == 0
        assert "SNAPSHOT SKIPPED in snapshot-torn.json" in (
            capsys.readouterr().out
        )

    def test_a_late_mark_degrades_but_is_no_damage(
        self,
        state: ProgramState,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The backup still runs: the files are whole."""
        assert state.history is not None
        state.history.append_mark(
            mark(days_from_today(-30).date(), is_opening=True),
        )

        code = main(
            ["check", "--export-dir", str(tmp_path), "--ips-path", _EXAMPLE],
        )

        assert code == 10
        assert "MARK LATE" in capsys.readouterr().out


class TestStatusAgreesWithCheck:
    """#608: ``status`` ends with what ``check`` finds."""

    @staticmethod
    def _both(
        export_dir: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> tuple[int, str, int, str]:
        capsys.readouterr()
        status = _cli(export_dir, "status")
        said = capsys.readouterr().out
        check = _cli(export_dir, "check")
        return status, said, check, capsys.readouterr().out

    def test_a_lost_record_is_not_reconciled(
        self,
        state: ProgramState,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert _cli(tmp_path, "init") == 0
        _write_snapshot(tmp_path, marks=2)

        status, said, check, found = self._both(tmp_path, capsys)

        assert status == check == 20
        assert said.endswith(found)
        assert "LOST in marks.jsonl" in said
        assert "Lots reconcile" not in said

    def test_a_duplicated_record_is_not_reconciled(
        self,
        state: ProgramState,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert _cli(tmp_path, "init") == 0
        _write_snapshot(tmp_path, marks=1)
        assert state.history is not None
        events = state.history.events_path
        events.write_text(
            events.read_text(encoding="utf-8") * 2,
            encoding="utf-8",
        )

        status, said, check, found = self._both(tmp_path, capsys)

        assert status == check == 20
        assert said.endswith(found)
        assert "DUPLICATE in events.jsonl" in said
        assert "Lots reconcile" not in said

    def test_a_torn_line_does_not_hide_the_other_findings(
        self,
        state: ProgramState,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert _cli(tmp_path, "init") == 0
        assert state.history is not None
        for path in (state.history.marks_path, state.history.decisions_path):
            with path.open("a", encoding="utf-8") as handle:
                handle.write('{"schema": ')

        status, said, check, found = self._both(tmp_path, capsys)

        assert status == check == 20
        assert said == found
        assert "UNREADABLE in marks.jsonl" in said
        assert "UNREADABLE in decisions.jsonl" in said

    def test_lost_marks_are_not_answered_with_run_init(
        self,
        state: ProgramState,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _write_snapshot(tmp_path, marks=3)

        status, said, check, found = self._both(tmp_path, capsys)

        assert status == check == 20
        assert said.endswith(found)
        assert "history_cli init`." not in said
        assert "has not started. Run" not in said


class TestInitAfterTheMarksWereLost:
    """9d.3 (#445): init must not start a second history."""

    def test_init_is_refused_when_the_last_digest_counted_marks(
        self,
        state: ProgramState,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        weekly = tmp_path / "reports" / "weekly"
        weekly.mkdir(parents=True)
        snap = _written_snapshot(marks=3)
        (weekly / "snapshot-w.json").write_text(json.dumps(snap))

        assert _cli(tmp_path, "init") == 1

        err = capsys.readouterr().err
        assert "counted 3 marks" in err
        assert "Restore it from the offsite backup" in err
        assert state.history is not None
        assert not state.history.load().marks

    def test_init_still_starts_a_history_no_digest_has_counted(
        self,
        state: ProgramState,
        tmp_path: Path,
    ) -> None:
        assert _cli(tmp_path, "init") == 0
        assert state.history is not None
        assert len(state.history.load().marks) == 1

    def test_a_snapshot_that_counted_no_marks_does_not_block_init(
        self,
        state: ProgramState,
        tmp_path: Path,
    ) -> None:
        weekly = tmp_path / "reports" / "weekly"
        weekly.mkdir(parents=True)
        snap = _written_snapshot(marks=0)
        (weekly / "snapshot-w.json").write_text(json.dumps(snap))

        assert _cli(tmp_path, "init") == 0


def _write_snapshot(export_dir: Path, *, marks: int) -> None:
    """Put one weekly snapshot that counted *marks* marks in *export_dir*."""
    weekly = export_dir / "reports" / "weekly"
    weekly.mkdir(parents=True, exist_ok=True)
    (weekly / "snapshot-w.json").write_text(
        json.dumps(_written_snapshot(marks=marks)),
    )


def _written_snapshot(*, marks: int) -> dict[str, object]:
    """A weekly snapshot on disk that counted *marks* marks."""
    from tests.test_reporting.test_weekly_snapshot import _snapshot

    on_disk = _snapshot().to_json_dict()
    on_disk["history_records"] = {
        "marks": marks,
        "events": 0,
        "decisions": 0,
    }
    return on_disk
